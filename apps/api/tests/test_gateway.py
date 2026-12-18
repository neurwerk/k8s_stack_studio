"""Gateway presentation must not turn configuration or admin access into entitlement."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from k8s_stack_studio.config.settings import Settings
from k8s_stack_studio.controllers.gateway import router
from k8s_stack_studio.lib import gateway
from k8s_stack_studio.lib.auth import StudioAdmissionMiddleware, StudioPrincipal
from k8s_stack_studio.lib.dependencies import get_settings
from k8s_stack_studio.lib.gateway_files import GatewayUnavailableError
from k8s_stack_studio.models.gateway import GatewayCatalog, GatewayStatus


def catalog():
    data: dict[str, Any] = {
        "schema_version": 3,
        "catalog_revision": "catalog-1",
        "policy_revision": "policy-1",
        "endpoints": [
            {
                "id": name,
                "url": f"https://{name}.example.test:8443",
                "entry_mode": "forward_proxy",
                "caller_auth_modes": ["proxy_basic"],
                "identity_header": "Proxy-Authorization",
                "provider_credential_source": "override",
            }
            for name in ("visible", "hidden")
        ],
        "destinations": [
            {
                "id": name,
                "kind": "application",
                "display_name": name,
                "endpoint_ids": [name],
                "profile_ids": [name],
                "required_permissions": ["llm:invoke", f"application:{name}:invoke"],
                "credential_modes": [
                    {"source": "override", "required_permissions": []},
                    {"source": "global", "required_permissions": ["provider:example:global-use"]},
                ],
            }
            for name in ("visible", "hidden")
        ],
        "profiles": [
            {
                "id": name,
                "revision": "profile-1",
                "limitations": ["Operation-specific support"],
                "operations": [
                    {
                        "id": "login",
                        "support": "supported",
                        "restoration_scope": "request",
                        "limitations": [],
                    },
                    {
                        "id": "upload",
                        "support": "unknown",
                        "restoration_scope": "none",
                        "limitations": ["Not qualified"],
                    },
                ],
            }
            for name in ("visible", "hidden")
        ],
    }
    routes = data.pop("endpoints")
    destinations = data.pop("destinations")
    data.update(
        {
            "self-hosted-api-providers": [],
            "external-api-providers": [],
            "mcp-servers": [],
            "external-subscription-providers": [
                {
                    "id": route["id"],
                    "display_name": route["id"],
                    "provider_id": None,
                    "routes": [route],
                    "destinations": [destination],
                }
                for route, destination in zip(routes, destinations, strict=True)
            ],
        }
    )
    return data


def status():
    now = datetime.now(UTC)
    return {
        "schema_version": 1,
        "catalog_revision": "catalog-1",
        "applied_policy_revision": "policy-1",
        "observed_at": (now - timedelta(seconds=10)).isoformat(),
        "valid_until": (now + timedelta(minutes=5)).isoformat(),
        "endpoints": [{"id": name, "state": "available"} for name in ("visible", "hidden")],
        "profiles": [
            {"id": name, "revision": "profile-1", "state": "available"}
            for name in ("visible", "hidden")
        ],
    }


@pytest.fixture
def projection(tmp_path):
    (tmp_path / "catalog.json").write_text(json.dumps(catalog()))
    (tmp_path / "status.json").write_text(json.dumps(status()))
    return Settings(
        gateway_catalog_file=str(tmp_path / "catalog.json"),
        gateway_status_file=str(tmp_path / "status.json"),
    )


@pytest.mark.parametrize("source", ["global", "override"])
def test_route_credential_source_does_not_expand_permissions(source):
    data = catalog()
    route = data["external-subscription-providers"][0]["routes"][0]
    route.update(
        entry_mode="api",
        caller_auth_modes=["neurwerk_bearer"],
        provider_credential_source=source,
        identity_header="Authorization-Neurwerk" if source == "override" else "Authorization",
    )
    parsed = GatewayCatalog.model_validate(data)
    filtered = gateway._entitled(parsed, frozenset({"llm:invoke", "application:visible:invoke"}))
    if source == "global":
        assert filtered.external_subscription_providers == []
    else:
        entry = filtered.external_subscription_providers[0]
        assert [mode.source for mode in entry.destinations[0].credential_modes] == ["override"]
        assert entry.routes[0].provider_credential_source == source


@pytest.mark.parametrize("kind", ["application", "mcp"])
def test_route_credential_source_mcp_none(kind):
    data = catalog()
    entry = data["external-subscription-providers"][0]
    entry["destinations"][0]["kind"] = kind
    entry["destinations"][0]["credential_modes"] = [{"source": "none", "required_permissions": []}]
    entry["routes"][0].update(
        entry_mode="api",
        caller_auth_modes=["neurwerk_bearer", "oidc_bearer"],
        identity_header="Authorization",
        provider_credential_source="none",
    )
    GatewayCatalog.model_validate(data)


@pytest.mark.parametrize(
    "header,entry_mode",
    [
        ("Other", "api"),
        ("authorization-neurwerk", "api"),
        (True, "api"),
        ({"header": "Authorization-Neurwerk"}, "api"),
        ("Authorization-Neurwerk", "forward_proxy"),
    ],
)
def test_route_identity_header_rejects_malformed_or_incompatible(header, entry_mode):
    data = catalog()
    entry = data["external-subscription-providers"][0]
    entry["routes"][0].update(entry_mode=entry_mode, identity_header=header)
    if entry_mode == "api":
        entry["routes"][0]["caller_auth_modes"] = ["neurwerk_bearer"]
    with pytest.raises(ValueError):
        GatewayCatalog.model_validate(data)


@pytest.mark.parametrize(
    "mode,source,header,methods",
    [
        ("api", "none", "Authorization", ["github_bearer"]),
        ("api", "global", "Authorization", ["oidc_bearer", "github_bearer"]),
        ("api", "override", "Authorization-Neurwerk", ["github_bearer"]),
        ("api", "none", "Authorization", ["proxy_basic"]),
        ("forward_proxy", "override", "Authorization", ["github_bearer"]),
        ("forward_proxy", "override", "Proxy-Authorization", ["github_bearer"]),
        ("forward_proxy", "override", "Proxy-Authorization", ["neurwerk_bearer"]),
        ("forward_proxy", "override", "Proxy-Authorization", ["proxy_basic", "oidc_bearer"]),
    ],
)
def test_other_routes_reject_incompatible_caller_methods(mode, source, header, methods):
    data = catalog()
    data["external-subscription-providers"][0]["routes"][0].update(
        entry_mode=mode,
        provider_credential_source=source,
        identity_header=header,
        caller_auth_modes=methods,
    )
    with pytest.raises(ValueError):
        GatewayCatalog.model_validate(data)


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"id": "general-forward-proxy"},
        {"entry_mode": "api", "identity_header": "Authorization-Neurwerk"},
        {"caller_auth_modes": ["proxy_basic", "neurwerk_bearer"]},
        {"caller_auth_modes": ["github_bearer"]},
        {"identity_header": "Authorization"},
        {"caller_auth_modes": ["github_bearer", "proxy_basic"], "identity_header": "Authorization"},
        {"caller_auth_modes": ["github_bearer", "oidc_bearer"], "identity_header": "Authorization"},
        {
            "caller_auth_modes": ["github_bearer"],
            "identity_header": "Authorization",
            "provider_credential_source": "global",
        },
        {"provider_credential_source": "global"},
        {"url": "http://proxy.example.test:8080"},
        {"url": "https://proxy.example.test:3128"},
        {"url": "http://other.example.test:3128"},
        {"url": "http://user:password@proxy.example.test:3128"},
        {"url": "http://@proxy.example.test:3128"},
        {"url": "http://proxy.example.test:3128/path"},
        {"url": "http://proxy.example.test:3128?"},
        {"url": "http://proxy.example.test:3128#"},
        {"url": "http://proxy.example.test:3128#fragment"},
    ],
)
def test_http_proxy_requires_explicit_copilot_listener(change):
    data = catalog()
    entry = data["external-subscription-providers"][0]
    route = entry["routes"][0]
    route.update(id="copilot-forward-proxy", url="http://proxy.example.test:3128")
    route.update(change)
    entry["destinations"][0]["endpoint_ids"] = [route["id"]]
    context = {"copilot_proxy_hostname": "proxy.example.test"}
    if change:
        with pytest.raises(ValueError):
            GatewayCatalog.model_validate(data, context=context)
    else:
        assert GatewayCatalog.model_validate(data, context=context).endpoints[0].url == route["url"]
        for group in ("self-hosted-api-providers", "external-api-providers", "mcp-servers"):
            misplaced = {**data, "external-subscription-providers": [], group: [entry]}
            with pytest.raises(ValueError):
                GatewayCatalog.model_validate(misplaced, context=context)


@pytest.mark.parametrize(
    "hostname",
    [
        "localhost",
        "connector.localhost",
        "127.0.0.1",
        "[::1]",
        "8.8.8.8",
        "300.1.1.1",
        "127.1",
        "0x7f.0x1",
        "connector..example.test",
    ],
)
def test_connector_setting_rejects_non_dns_or_localhost(hostname, monkeypatch):
    monkeypatch.setenv("STUDIO_COPILOT_PROXY_HOSTNAME", hostname)
    with pytest.raises(ValueError, match="fully qualified connector hostname"):
        Settings()


@pytest.mark.parametrize(
    "method,header", [("proxy_basic", "Proxy-Authorization"), ("github_bearer", "Authorization")]
)
def test_copilot_projection_uses_only_configured_hostname(projection, monkeypatch, method, header):
    data = catalog()
    entry = data["external-subscription-providers"][0]
    route = entry["routes"][0]
    route.update(
        id="copilot-forward-proxy",
        url="http://proxy.example.test:3128/",
        caller_auth_modes=[method],
        identity_header=header,
    )
    entry["destinations"][0]["endpoint_ids"] = [route["id"]]
    Path(projection.gateway_catalog_file).write_text(json.dumps(data))
    permissions = frozenset(entry["destinations"][0]["required_permissions"])
    with pytest.raises(GatewayUnavailableError):
        gateway.gateway_view(projection, permissions)

    monkeypatch.setenv("STUDIO_COPILOT_PROXY_HOSTNAME", "proxy.example.test")
    settings = Settings(gateway_catalog_file=projection.gateway_catalog_file)
    user_view = gateway.gateway_view(settings, permissions)
    assert [endpoint.url for endpoint in user_view.catalog.endpoints] == [route["url"]]
    assert user_view.catalog.endpoints[0].caller_auth_modes == [method]
    assert user_view.catalog.endpoints[0].identity_header == header
    assert gateway.gateway_view(settings, frozenset()).catalog.endpoints == []


@pytest.mark.parametrize("suffix", ["?", "#"])
def test_legacy_endpoint_keeps_empty_query_and_fragment(suffix):
    data = catalog()
    route = data["external-subscription-providers"][0]["routes"][0]
    route["url"] += suffix
    assert GatewayCatalog.model_validate(data).endpoints[0].url == route["url"]


def test_environment_path_contract(monkeypatch):
    monkeypatch.setenv("STUDIO_GATEWAY_CATALOG_FILE", "/public/catalog.json")
    monkeypatch.setenv("STUDIO_GATEWAY_STATUS_FILE", "/public/status.json")
    monkeypatch.setenv("STUDIO_GATEWAY_TRUST_FILE", "/trust/snapshots.json")
    settings = Settings()
    assert settings.gateway_catalog_file == "/public/catalog.json"
    assert settings.gateway_status_file == "/public/status.json"
    assert settings.gateway_trust_file == "/trust/snapshots.json"
    assert Settings.model_validate(settings.model_dump()) == settings


async def test_gateway_authorization_and_entitlement(projection):
    published = catalog()
    self_hosted = published["self-hosted-api-providers"]
    aggregate = {
        "id": "api-self-hosted",
        "url": "https://gateway.example.test/self-hosted/api/v1",
        "entry_mode": "api",
        "caller_auth_modes": ["neurwerk_bearer"],
        "identity_header": "Authorization",
        "provider_credential_source": "none",
    }
    for binding, model_id, profile in (
        ("local", "local/example-chat", "openai-chat-completions-v1"),
        ("whisper", "self-hosted/stt-general", "openai-audio-transcriptions-v1"),
    ):
        self_hosted.append(
            {
                "id": binding,
                "display_name": binding,
                "provider_id": None,
                "routes": [
                    {
                        **aggregate,
                        "id": f"api-{binding}",
                        "url": f"https://gateway.example.test/{binding}/api/v1",
                    }
                ],
                "destinations": [
                    {
                        "id": model_id,
                        "kind": "model",
                        "display_name": binding,
                        "endpoint_ids": [f"api-{binding}"],
                        "profile_ids": [profile],
                        "required_permissions": ["llm:invoke", f"model:{model_id}:invoke"],
                        "credential_modes": [{"source": "none", "required_permissions": []}],
                    }
                ],
            }
        )
        published["profiles"].append(
            {"id": profile, "revision": "1", "operations": [], "limitations": []}
        )
    self_hosted.append(
        {
            "id": "self-hosted",
            "display_name": "Self-hosted",
            "provider_id": None,
            "routes": [
                {
                    **aggregate,
                    "projection_destination_ids": ["local/example-chat", "self-hosted/stt-general"],
                }
            ],
            "destinations": [],
        }
    )
    Path(projection.gateway_catalog_file).write_text(json.dumps(published))
    aggregate_route = self_hosted[-1]["routes"][0]
    aggregate_route["projection_destination_ids"] = None
    with pytest.raises(ValueError, match="projection_destination_ids"):
        GatewayCatalog.model_validate_json(json.dumps(published))
    aggregate_route["projection_destination_ids"] = []
    empty_projection = GatewayCatalog.model_validate_json(json.dumps(published))
    local, _, aggregate_entry = empty_projection.self_hosted_api_providers
    assert "projection_destination_ids" not in local.routes[0].model_dump()
    assert aggregate_entry.routes[0].model_dump()["projection_destination_ids"] == []

    state = {"principal": None}
    app = FastAPI()
    app.include_router(router)
    app.add_middleware(StudioAdmissionMiddleware)
    app.dependency_overrides[get_settings] = lambda: projection

    @app.middleware("http")
    async def identity(request, call_next):
        request.scope["user"] = state["principal"]
        return await call_next(request)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test"
    ) as client:
        for path in ("/api/gateway", "/api/admin/gateway"):
            denied = await client.get(path)
            assert denied.status_code == 401
            assert denied.headers["cache-control"] == "no-store"
        state["principal"] = StudioPrincipal("self", frozenset({"gateway-admin"}), frozenset(), {})
        denied = await client.get("/api/admin/gateway")
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "no-store"
        state["principal"] = StudioPrincipal(
            "self",
            frozenset({"studio-user", "keycloak-admin", "langfuse-admin"}),
            frozenset({"llm:invoke", "application:visible:invoke"}),
            {},
        )
        assert (await client.get("/api/admin/gateway")).status_code == 403
        response = await client.get("/api/gateway?permissions=provider:example:global-use")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert "hidden" not in response.text
        data = response.json()
        assert data["catalog"]["external-subscription-providers"][0]["destinations"][0][
            "credential_modes"
        ] == [{"source": "override", "required_permissions": []}]
        assert data["status"]["endpoints"] == [{"id": "visible", "state": "available"}]
        assert data["catalog"]["profiles"][0]["operations"][1]["support"] == "unknown"
        state["principal"] = StudioPrincipal(
            "admin",
            frozenset({"studio-user", "gateway-admin"}),
            frozenset(),
            {},
        )
        response = await client.get("/api/admin/gateway")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        entries = response.json()["catalog"]["external-subscription-providers"]
        assert len(entries) == 2
        assert len(entries[0]["destinations"][0]["credential_modes"]) == 2
        personal = (await client.get("/api/gateway")).json()
        for key in (
            "self-hosted-api-providers",
            "external-api-providers",
            "external-subscription-providers",
            "mcp-servers",
            "profiles",
        ):
            assert personal["catalog"][key] == []
        assert personal["status"]["endpoints"] == personal["status"]["profiles"] == []

        state["principal"] = StudioPrincipal(
            "self",
            frozenset({"studio-user"}),
            frozenset({"llm:invoke", "model:local/example-chat:invoke"}),
            {},
        )
        response = await client.get("/api/gateway")
        assert response.status_code == 200
        data = response.json()["catalog"]
        entries = data["self-hosted-api-providers"]
        assert [entry["id"] for entry in entries] == ["local", "self-hosted"]
        assert entries[1]["routes"] == [
            {**aggregate, "projection_destination_ids": ["local/example-chat"]}
        ]
        assert entries[1]["destinations"] == []
        assert [item["id"] for entry in entries for item in entry["destinations"]] == [
            "local/example-chat"
        ]
        assert [profile["id"] for profile in data["profiles"]] == ["openai-chat-completions-v1"]


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"catalog_revision": "old"}, "mismatch"),
        ({"applied_policy_revision": "old"}, "mismatch"),
        ({"observed_at": "2020-01-01T00:00:00Z", "valid_until": "2020-01-02T00:00:00Z"}, "stale"),
        ({"observed_at": "2100-01-01T00:00:00Z", "valid_until": "2100-01-02T00:00:00Z"}, "stale"),
        ({"raw_diagnostic": "private-body"}, "invalid"),
        ({"schema_version": 3}, "invalid"),
    ],
)
def test_untrusted_observations_remain_unknown(projection, tmp_path, change, reason):
    (tmp_path / "status.json").write_text(json.dumps({**status(), **change}))
    view = gateway.gateway_view(projection, frozenset(), administrator=True)
    assert view.status.reason == reason
    assert {item.state for item in view.status.endpoints + view.status.profiles} == {"unknown"}
    assert "private-body" not in view.model_dump_json()
    if reason == "mismatch":
        assert "old" in view.status.model_dump_json()


def test_missing_and_partial_profile_evidence(projection, tmp_path):
    observed = status()
    observed["endpoints"] = []
    observed["profiles"][0]["revision"] = "old-profile"
    (tmp_path / "status.json").write_text(json.dumps(observed))
    view = gateway.gateway_view(projection, frozenset(), administrator=True)
    assert view.status.profiles[0].state == "unknown"
    assert view.status.profiles[0].revision == "old-profile"
    assert view.status.profiles[1].state == "available"
    assert all(item.state == "unknown" for item in view.status.endpoints)
    (tmp_path / "status.json").unlink()
    view = gateway.gateway_view(projection, frozenset(), administrator=True)
    assert view.status.reason == "missing"
    assert all(item.state == "unknown" for item in view.status.profiles)


def test_unknown_revision_preserves_fresh_admin_signer_evidence(projection, tmp_path):
    observed = status()
    observed["applied_policy_revision"] = None
    observed["signers"] = [
        {
            "pod_uid": "replica-uid",
            "pod_name": "gateway-replica",
            "listener": "inspect-example",
            "state": "verified",
            "observed_at": observed["observed_at"],
            "fingerprint_sha256": "a" * 64,
            "not_after": observed["valid_until"],
        }
    ]
    (tmp_path / "status.json").write_text(json.dumps(observed))
    view = gateway.gateway_view(projection, frozenset(), administrator=True)
    assert view.status.state == "unknown"
    assert view.status.applied_policy_revision is None
    assert view.status.signers[0].state == "verified"
    assert gateway.gateway_view(projection, frozenset()).status.signers == []
    observed["observed_at"] = "2020-01-01T00:00:00Z"
    observed["valid_until"] = "2020-01-02T00:00:00Z"
    observed["signers"][0]["observed_at"] = observed["observed_at"]
    (tmp_path / "status.json").write_text(json.dumps(observed))
    assert (
        gateway.gateway_view(projection, frozenset(), administrator=True).status.signers[0].state
        == "unknown"
    )


def test_catalog_and_status_share_projected_generation(tmp_path, monkeypatch):
    for generation in ("old", "new"):
        directory = tmp_path / generation
        directory.mkdir()
        (directory / "catalog.json").write_text(json.dumps(catalog()))
        observed = status()
        if generation == "new":
            observed["applied_policy_revision"] = "policy-2"
        (directory / "status.json").write_text(json.dumps(observed))
    pointer = tmp_path / "..data"
    pointer.symlink_to(tmp_path / "old")
    original = gateway.read_document

    def rotate_after_catalog(path):
        result = original(path)
        if path.name == "catalog.json":
            pointer.unlink()
            pointer.symlink_to(tmp_path / "new")
        return result

    monkeypatch.setattr(gateway, "read_document", rotate_after_catalog)
    settings = Settings(
        gateway_catalog_file=str(tmp_path / "catalog.json"),
        gateway_status_file=str(tmp_path / "status.json"),
    )
    assert gateway.gateway_view(settings, frozenset(), administrator=True).status.state == "current"
    assert (
        gateway.gateway_view(settings, frozenset(), administrator=True).status.reason == "mismatch"
    )


@pytest.mark.parametrize(
    "invalid",
    [
        {"schema_version": 1},
        {"schema_version": True},
        {"endpoints": []},
        {"diagnostic": "private-body"},
    ],
)
def test_invalid_catalog_fails_closed(projection, tmp_path, invalid):
    (tmp_path / "catalog.json").write_text(json.dumps({**catalog(), **invalid}))
    with pytest.raises(GatewayUnavailableError):
        gateway.gateway_view(projection, frozenset(), administrator=True)


def test_grouped_wire_and_separate_status_versions():
    parsed = GatewayCatalog.model_validate(catalog())
    wire = parsed.model_dump(by_alias=True)
    assert set(wire) == {
        "schema_version",
        "catalog_revision",
        "policy_revision",
        "profiles",
        "self-hosted-api-providers",
        "external-api-providers",
        "external-subscription-providers",
        "mcp-servers",
    }
    assert GatewayStatus.model_validate_json(json.dumps(status())).schema_version == 1
    for version in (1, True, 2.0, "2"):
        with pytest.raises(ValueError):
            GatewayCatalog.model_validate({**wire, "schema_version": version})


@pytest.mark.parametrize(
    "mutation", ["entry", "destination", "owner", "endpoint", "profile", "refs", "modes", "auth"]
)
def test_grouped_ambiguity_fails_closed(mutation):
    data = catalog()
    first, second = data["external-subscription-providers"]
    destination = first["destinations"][0]
    if mutation == "entry":
        second["id"] = first["id"]
    elif mutation == "destination":
        second["destinations"][0]["id"] = destination["id"]
    elif mutation == "owner":
        first["provider_id"] = "other"
    elif mutation == "endpoint":
        destination["endpoint_ids"] = ["hidden"]
    elif mutation == "profile":
        destination["profile_ids"] = ["unknown"]
    elif mutation == "refs":
        destination["endpoint_ids"] *= 2
    elif mutation == "modes":
        destination["credential_modes"] *= 2
    else:
        first["routes"][0]["caller_auth_modes"] *= 2
    with pytest.raises(ValueError):
        GatewayCatalog.model_validate(data)


def test_shared_proxy_is_observed_once_and_must_be_identical(projection, tmp_path):
    data = catalog()
    first, second = data["external-subscription-providers"]
    second["routes"] = deepcopy(first["routes"])
    second["destinations"][0]["endpoint_ids"] = ["visible"]
    (tmp_path / "catalog.json").write_text(json.dumps(data))
    view = gateway.gateway_view(projection, frozenset(), administrator=True)
    assert len(view.status.endpoints) == 1
    second["routes"][0]["url"] = "https://different.example.test"
    with pytest.raises(ValueError):
        GatewayCatalog.model_validate(data)
    second["routes"] = deepcopy(first["routes"])
    for entry in (first, second):
        entry["routes"][0].update(
            entry_mode="api",
            caller_auth_modes=["neurwerk_bearer"],
            identity_header="Authorization-Neurwerk",
        )
    with pytest.raises(ValueError):
        GatewayCatalog.model_validate(data)


def test_physical_endpoint_and_provider_limits_are_aggregate():
    data = catalog()
    prototype = data["external-subscription-providers"][0]
    entries = []
    for index in range(256):
        entry = deepcopy(prototype)
        identity = f"entry-{index}"
        entry["id"] = identity
        entry["provider_id"] = "shared-provider-namespace"
        entry["routes"][0]["id"] = identity
        destination = entry["destinations"][0]
        destination.update(id=identity, provider_id=entry["provider_id"], endpoint_ids=[identity])
        entries.append(entry)
    data["external-subscription-providers"] = entries[:128]
    data["external-api-providers"] = entries[128:]
    assert len(GatewayCatalog.model_validate(data).endpoints) == 256
    extra = deepcopy(entries[-1])
    extra["id"] = "extra"
    extra["routes"][0]["id"] = "extra"
    extra["destinations"][0].update(id="extra", endpoint_ids=["extra"])
    data["mcp-servers"] = [extra]
    with pytest.raises(ValueError):
        GatewayCatalog.model_validate(data)
    data["mcp-servers"] = []
    extra["routes"] = []
    extra["destinations"] = []
    data["self-hosted-api-providers"] = [extra]
    with pytest.raises(ValueError):
        GatewayCatalog.model_validate(data)


@pytest.mark.parametrize(
    "modes,grants,expected",
    [
        (["override"], [], ["override"]),
        (["global"], [], []),
        (["global"], ["provider:example:company-use"], []),
        (["global"], ["provider:example:global-use"], ["global"]),
        ([], ["provider:example:global-use"], []),
    ],
)
def test_credential_modes_require_provision_and_global_permission(modes, grants, expected):
    data = catalog()
    entry = data["external-subscription-providers"][0]
    entry["provider_id"] = "example"
    if modes == ["global"]:
        entry["routes"][0].update(
            entry_mode="api",
            caller_auth_modes=["neurwerk_bearer"],
            identity_header="Authorization",
            provider_credential_source="global",
        )
        entry["global_credential_status"] = "configured"
    destination = entry["destinations"][0]
    destination["provider_id"] = "example"
    destination["credential_modes"] = [
        {"source": source, "required_permissions": []} for source in modes
    ]
    permissions = frozenset(destination["required_permissions"] + grants)
    filtered = gateway._entitled(GatewayCatalog.model_validate(data), permissions)
    assert [
        mode.source for item in filtered.destinations for mode in item.credential_modes
    ] == expected


@pytest.mark.parametrize("source", ["company", "caller_supplied"])
def test_catalog_rejects_legacy_modes(source):
    data = catalog()
    data["external-subscription-providers"][0]["destinations"][0]["credential_modes"].append(
        {"source": source, "required_permissions": []}
    )
    with pytest.raises(ValueError):
        GatewayCatalog.model_validate(data)


def test_catalog_rejects_previous_version():
    data = catalog()
    data["schema_version"] = 2
    with pytest.raises(ValueError):
        GatewayCatalog.model_validate(data)


@pytest.fixture
def simulator(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(root / "dev"))
    preview = import_module("gateway_preview")
    data = json.loads((root / "dev/gateway-catalog.json").read_text())
    path = tmp_path / "simulator.json"
    path.write_text(json.dumps(data))
    settings = Settings(gateway_catalog_file=str(path))
    permissions = frozenset(
        permission
        for destination in gateway.gateway_catalog(settings).destinations
        for permission in destination.required_permissions
    )
    app = FastAPI()
    app.state.simulator_permissions = permissions
    app.dependency_overrides[get_settings] = lambda: settings

    @app.middleware("http")
    async def verified_fixture(request, call_next):
        # Only the adapted platform header may reach the identity verifier.
        if request.headers.get("authorization") == "Bearer synthetic-session":
            request.scope["user"] = StudioPrincipal(
                "sample", frozenset({"studio-user"}), app.state.simulator_permissions, {}
            )
        return await call_next(request)

    preview.install(app)
    return app, data, path


async def test_simulator_discovery_needs_eligible_mode_not_provider_credentials(simulator):
    app, data, catalog_path = simulator
    entry = next(item for item in data["external-api-providers"] if item["id"] == "openrouter")
    destination = entry["destinations"][0]
    headers = {"Authorization-Neurwerk": "Bearer synthetic-session"}
    base = "/override/openrouter/api/v1"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://localhost:4010"
    ) as client:
        for path in (f"{base}/models", f"{base}/models/{destination['model']}"):
            assert (await client.get(path, headers=headers)).status_code == 200
            for provider in (
                "Bearer dummy-provider",
                "Bearer studio-demo-provider-key",
                "Basic dummy-provider",
                "",
            ):
                response = await client.get(path, headers={**headers, "Authorization": provider})
                assert response.status_code == 200
                assert response.headers["cache-control"] == "no-store"
        body = {"model": destination["model"], "messages": [{"role": "user", "content": "Hello"}]}
        assert (
            await client.post(f"{base}/chat/completions", headers=headers, json=body)
        ).status_code == 401
        response = await client.post(
            f"{base}/chat/completions",
            headers={**headers, "Authorization": "Bearer studio-demo-provider-key"},
            json=body,
        )
        assert response.status_code == 200
        global_mode, override_mode = destination["credential_modes"]
        destination["credential_modes"] = [override_mode]
        catalog_path.write_text(json.dumps(data))
        assert (await client.get(f"{base}/models", headers=headers)).status_code == 200
        destination["required_permissions"] = ["llm:invoke", "model:not-granted:invoke"]
        catalog_path.write_text(json.dumps(data))
        assert (await client.get(f"{base}/models", headers=headers)).status_code == 403
        destination["required_permissions"] = ["llm:invoke", f"model:{destination['id']}:invoke"]
        for modes in ([global_mode], []):
            destination["credential_modes"] = modes
            catalog_path.write_text(json.dumps(data))
            assert (await client.get(f"{base}/models", headers=headers)).status_code == 403


async def test_simulator_override_credentials_never_fall_back_to_global(simulator):
    app, data, _ = simulator
    app.state.simulator_permissions |= {"provider:openrouter:global-use"}
    entry = next(item for item in data["external-api-providers"] if item["id"] == "openrouter")
    headers = {"Authorization-Neurwerk": "Bearer synthetic-session"}
    chat = {
        "model": entry["destinations"][0]["model"],
        "messages": [{"role": "user", "content": "Hi"}],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://localhost:4010"
    ) as client:
        path = "/override/openrouter/api/v1/chat/completions"
        assert (await client.post(path, headers=headers, json=chat)).status_code == 401
        assert (
            await client.post(
                "/openrouter/api/v1/chat/completions",
                headers={
                    "Authorization": "Bearer synthetic-session",
                    "Authorization-Neurwerk": "ignored",
                    "X-Neurwerk-Credential-Mode": "override",
                },
                json=chat,
            )
        ).status_code == 200
        for credential in (
            "Bearer not-a-key",
            "Bearer studio-demo-codex-session",
            "Basic invalid",
            "",
        ):
            response = await client.post(
                path, headers={**headers, "Authorization": credential}, json=chat
            )
            assert response.status_code == 401
            if credential:
                assert credential not in response.text
            assert response.headers["cache-control"] == "no-store"
        response = await client.post(
            path, headers={**headers, "Authorization": "Bearer studio-demo-provider-key"}, json=chat
        )
        assert response.status_code == 200
        for credential, expected in (
            ("studio-demo-provider-key", 401),
            ("not-a-session", 401),
            ("studio-demo-codex-session", 200),
        ):
            response = await client.post(
                "/openai/codex/v1/responses",
                headers={**headers, "Authorization": f"Bearer {credential}"},
                json={"model": "demo-codex", "input": "Hi", "store": False},
            )
            assert response.status_code == expected


async def test_simulator_mcp_schema_envelope_arguments_and_local_cors(simulator, monkeypatch):
    app, _, _ = simulator
    preview = import_module("mcp_preview")
    state = preview.PreviewState()
    state.connected.add("sample")
    monkeypatch.setattr(preview, "state", state)
    headers = {"Authorization": "Bearer synthetic-session"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://localhost:4010"
    ) as client:
        for integration in ("brave", "context7", "github"):
            response = await client.post(
                f"/mcp/{integration}",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            assert response.status_code == 200
            for tool in response.json()["result"]["tools"]:
                schema = tool["inputSchema"]
                assert schema["type"] == "object"
                assert set(schema["required"]) <= schema["properties"].keys()
                assert schema["additionalProperties"] is False
        envelope = {"jsonrpc": "2.0", "id": 2, "method": "tools/call"}
        for change in (
            {"jsonrpc": None},
            {"jsonrpc": 2},
            {"id": True},
            {"method": None},
            {"params": []},
        ):
            response = await client.post("/mcp/brave", headers=headers, json={**envelope, **change})
            assert response.status_code == 400
        for arguments in (
            None,
            {},
            {"query": 1},
            {"query": " "},
            {"query": "Hello", "count": True},
            {"query": "Hello", "unknown": "value"},
        ):
            response = await client.post(
                "/mcp/brave",
                headers=headers,
                json={**envelope, "params": {"name": "brave_web_search", "arguments": arguments}},
            )
            assert response.status_code == 400
        response = await client.post(
            "/mcp/brave",
            headers=headers,
            json={
                **envelope,
                "params": {
                    "name": "brave_web_search",
                    "arguments": {"query": "do-not-echo", "count": 1},
                },
            },
        )
        assert response.status_code == 200
        assert response.json()["result"]["isError"] is False
        assert "do-not-echo" not in response.text
        assert "mcp-session-id" not in response.headers
        for origin, expected in (
            ("http://localhost:3001", 200),
            ("https://external.example.test", 400),
        ):
            response = await client.options(
                "/mcp/brave",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "Content-Type,Authorization",
                },
            )
            assert response.status_code == expected
            if expected == 200:
                assert response.headers["access-control-allow-origin"] == origin
            else:
                assert "access-control-allow-origin" not in response.headers


async def test_simulator_requires_nonempty_user_text_and_codex_input(simulator):
    app, _, _ = simulator
    headers = {"Authorization": "Bearer synthetic-session"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://localhost:4010"
    ) as client:
        invalid_messages = (
            None,
            [],
            [{}],
            [{"role": "assistant", "content": "Hello"}],
            [{"role": "user", "content": "  "}],
            [{"role": "user", "content": []}],
        )
        for messages in invalid_messages:
            response = await client.post(
                "/local/api/v1/chat/completions",
                headers=headers,
                json={"model": "demo-model", "messages": messages},
            )
            assert response.status_code == 400
        response = await client.post(
            "/local/api/v1/chat/completions",
            headers=headers,
            json={"model": "demo-model", "messages": [{"role": "user", "content": "do-not-echo"}]},
        )
        assert response.status_code == 200
        assert "do-not-echo" not in response.text
        headers["Authorization-Neurwerk"] = headers["Authorization"]
        headers["Authorization"] = "Bearer studio-demo-codex-session"
        for prompt in (
            None,
            "",
            "  ",
            {},
            [],
            [{}],
            [{"role": "assistant", "content": [{"type": "input_text", "text": "Hello"}]}],
            [{"role": "user", "content": []}],
            [{"role": "user", "content": "Hello"}],
            [{"role": "user", "content": [{"type": "input_text", "text": "  "}]}],
            [{"role": "user", "content": [{"type": "output_text", "text": "Hello"}]}],
            [{"role": "user", "content": [{"type": "input_text", "text": None}]}],
        ):
            response = await client.post(
                "/openai/codex/v1/responses",
                headers=headers,
                json={"model": "demo-codex", "input": prompt},
            )
            assert response.status_code == 400
        response = await client.post(
            "/openai/codex/v1/responses",
            headers=headers,
            json={"model": "demo-codex", "input": "do-not-echo", "stream": True, "store": False},
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert "response.completed" in response.text
        assert "do-not-echo" not in response.text
        for stream in (False, True):
            response = await client.post(
                "/openai/codex/v1/responses",
                headers=headers,
                json={
                    "model": "demo-codex",
                    "input": [
                        {"role": "user", "content": [{"type": "input_text", "text": "do-not-echo"}]}
                    ],
                    "instructions": "also-do-not-echo",
                    "stream": stream,
                    "store": False,
                },
            )
            assert response.status_code == 200
            assert "do-not-echo" not in response.text
            if stream:
                assert "response.completed" in response.text
            else:
                result = response.json()
                assert result["status"] == "completed"
                assert result["output"][0]["content"][0]["type"] == "output_text"


@pytest.mark.parametrize("published", [None, "disabled", "missing", "configured"])
def test_global_configuration_is_optional_and_not_health(projection, tmp_path, published):
    data = catalog()
    entry = data["external-subscription-providers"][0]
    if published is not None:
        entry["global_credential_status"] = published
    (tmp_path / "catalog.json").write_text(json.dumps(data))
    (tmp_path / "status.json").unlink()
    view = gateway.gateway_view(projection, frozenset(), administrator=True)
    assert view.catalog.external_subscription_providers[0].global_credential_status == published
    serialized = view.catalog.model_dump(mode="json", by_alias=True)
    assert serialized["external-subscription-providers"][0]["global_credential_status"] == published
    assert "company_credential_status" not in json.dumps(serialized)
    assert view.status.reason == "missing"
    assert all(item.state == "unknown" for item in view.status.endpoints)
    assert gateway.gateway_view(projection, frozenset()).catalog.destinations == []


@pytest.mark.parametrize("invalid", [True, 1, [], {}, "unknown", "available", "CONFIGURED"])
def test_invalid_global_configuration_fails_closed(projection, tmp_path, invalid):
    data = catalog()
    data["external-subscription-providers"][0]["global_credential_status"] = invalid
    (tmp_path / "catalog.json").write_text(json.dumps(data))
    with pytest.raises(GatewayUnavailableError):
        gateway.gateway_view(projection, frozenset(), administrator=True)


@pytest.mark.parametrize("published", ["disabled", "missing", "configured"])
@pytest.mark.parametrize("destination_access", [False, True])
@pytest.mark.parametrize("global_access", [False, True])
def test_global_configuration_requires_both_grants(published, destination_access, global_access):
    data = catalog()
    entry = data["external-subscription-providers"][0]
    entry.update(provider_id="example", global_credential_status=published)
    destination = entry["destinations"][0]
    destination["provider_id"] = "example"
    permissions = set(destination["required_permissions"]) if destination_access else set()
    if global_access:
        permissions.add("provider:example:global-use")
    filtered = gateway._entitled(GatewayCatalog.model_validate(data), frozenset(permissions))
    if not destination_access:
        assert filtered.destinations == []
        assert filtered.external_subscription_providers == []
    else:
        assert filtered.external_subscription_providers[0].global_credential_status == (
            published if global_access else None
        )
        assert {mode.source for mode in filtered.destinations[0].credential_modes} == (
            {"override", "global"} if global_access else {"override"}
        )
