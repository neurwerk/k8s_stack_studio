"""Tests for OpenSearchClient."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI

from k8s_stack_studio.config.settings import Settings
from k8s_stack_studio.controllers.logs import router
from k8s_stack_studio.lib.auth import StudioAdmissionMiddleware, StudioPrincipal
from k8s_stack_studio.lib.dependencies import get_opensearch
from k8s_stack_studio.lib.opensearch import OpenSearchClient


@pytest.fixture
def os_settings() -> Settings:
    """Minimal settings for OpenSearch tests."""
    return Settings(
        opensearch_url="https://os:9200",
        opensearch_user="user",
        opensearch_password="pass",
        opensearch_ca_cert="",
        keycloak_server_url="http://kc:80",
        keycloak_realm="r",
        keycloak_client_id="c",
    )


@pytest.mark.asyncio
async def test_search_logs_with_shared_client(os_settings: Settings) -> None:
    """search_logs uses the shared client when injected."""
    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "hits": {
            "total": {"value": 1},
            "hits": [
                {
                    "_index": "fluent-bit-2026.08",
                    "_source": {
                        "@timestamp": "2026-08-01T00:00:00Z",
                        "log": "hello",
                        "kubernetes": {
                            "namespace_name": "ns",
                            "pod_name": "pod",
                            "container_name": "ctr",
                        },
                    },
                }
            ],
        },
    }

    mock_client = MagicMock(spec=httpx.AsyncClient)
    mock_client.post = AsyncMock(return_value=mock_resp)

    client = OpenSearchClient(settings=os_settings, client=mock_client)
    result = await client.search_logs(q="hello")

    assert result["total"] == 1
    assert result["hits"][0]["log"] == "hello"
    assert result["hits"][0]["namespace"] == "ns"
    mock_client.post.assert_called_once()


async def test_grant_audit_requires_both_roles_and_survives_refresh(os_settings: Settings) -> None:
    """Only trusted, complete grant denials accompany log results for authorized readers."""
    audit = {
        "request_id": "request-1",
        "principal_id": "employee-1",
        "credential_id": "key-id",
        "credential_kind": "personal",
        "entry_mode": "forward_proxy",
        "provider_id": "github-copilot",
        "binding_id": "copilot",
        "protocol_profile": "github-copilot-responses-v1",
        "operation_id": "create",
        "destination_kind": "model",
        "destination_id": "remote/github/copilot/subscription",
        "policy_revision": "a" * 64,
        "transport": "http",
        "decision": "permission_denied",
        "stage": "request_admission",
    }
    namespace = "monitor-agentgateway-extproc"
    source = {
        "namespace_name": namespace,
        "pod_name": f"{namespace}-deployment-abc-123",
        "container_name": "extproc",
    }
    gateway = {
        "namespace_name": "infra-agentgateway",
        "pod_name": "infra-agentgateway-gateway-abc-123",
        "container_name": "agentgateway",
    }
    mcp = audit | {
        "request_id": "018ce61a-45ba-7e53-8e10-f735f327d859",
        "entry_mode": "api",
        "destination_kind": "mcp",
        "destination_id": "search",
        "binding_id": "mcp-search",
        "protocol_profile": "mcp-streamable-http-v1",
        "operation_id": "exchange",
        "stage": "route_authorization",
    }
    del mcp["provider_id"]
    oidc = {k: v for k, v in mcp.items() if k not in {"credential_kind", "credential_id"}}
    processor_mcp = mcp | {"stage": "request_admission"}
    valid = ("tools.example", "a.b-1.z", "a" * 48)
    invalid = (
        "",
        ".a",
        "a.",
        "a..b",
        "-a",
        "a-",
        "a.-b",
        "a-.b",
        "A",
        "a_b",
        "../search",
        "a" * 49,
    )
    routes = {
        name: mcp | {"destination_id": name, "binding_id": f"mcp-{name}"}
        for name in (*valid, *invalid)
    }
    bad_ids = ("018ce61z-45ba-7e53-8e10-f735f327d859", "018ce61-a45ba-7e53-8e10-f735f327d859")
    queries = []

    def search(request: httpx.Request) -> httpx.Response:
        queries.append(request.url.path)
        row = {"log": "grant_denial", "kubernetes": source, "grant_denial": audit}
        rejected = {"kubernetes": gateway, "grant_denial": mcp}
        hits = [
            {"_index": "fluent-bit-2026.08", "_source": row | change}
            for change in (
                {},
                {"grant_denial": processor_mcp},
                rejected,
                rejected | {"grant_denial": oidc},
                *(rejected | {"grant_denial": routes[name]} for name in (*valid, *invalid)),
                *(rejected | {"grant_denial": mcp | {"request_id": value}} for value in bad_ids),
                {"grant_denial": mcp},
                {"kubernetes": gateway},
                rejected | {"grant_denial": processor_mcp},
                rejected | {"studio_mcp": {"id": "conflict"}},
                rejected | {"studio_websocket": {"id": "conflict"}},
                rejected | {"grant_denial": audit | {"stage": "route_authorization"}},
                rejected | {"kubernetes": gateway | {"container_name": "sidecar"}},
                rejected | {"kubernetes": gateway | {"namespace_name": "other"}},
                rejected | {"kubernetes": gateway | {"pod_name": "copilot-forward-proxy-abc"}},
                rejected | {"grant_denial": mcp | {"credential_kind": None}},
                rejected | {"grant_denial": mcp | {"provider_id": "unexpected"}},
                rejected | {"grant_denial": mcp | {"binding_id": "mcp-mismatch"}},
                rejected | {"grant_denial": mcp | {"operation_id": "tools-call"}},
                rejected | {"grant_denial": mcp | {"policy_revision": "stale"}},
                {"kubernetes": source | {"container_name": "other"}},
                {"kubernetes": {}},
                {"log": "unrelated"},
                {"grant_denial": audit | {"permissions": ["forbidden"]}},
                {"grant_denial": audit | {"principal_id": ""}},
                {"grant_denial": audit | {"credential_id": None}},
                {"grant_denial": audit | {"decision": "accepted"}},
            )
        ]
        hits.append({"_index": "other", "_source": row | rejected})
        return httpx.Response(200, json={"hits": {"total": {"value": len(hits)}, "hits": hits}})

    app = FastAPI()
    app.include_router(router)
    app.add_middleware(StudioAdmissionMiddleware)
    roles: set[str] = set()

    @app.middleware("http")
    async def identity(request, call_next):
        if roles:
            request.scope["user"] = StudioPrincipal("reader", frozenset(roles), frozenset(), {})
        return await call_next(request)

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(search)) as upstream,
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test") as client,
    ):
        app.dependency_overrides[get_opensearch] = lambda: OpenSearchClient(os_settings, upstream)
        path = "/api/logs?q=grant_denial"
        assert (await client.get(path)).status_code == 401
        for role in ("studio-user", "opensearch-admin"):
            roles = {role}
            assert (await client.get(path)).status_code == 403
        assert not queries
        roles = {"studio-user", "opensearch-admin"}
        for _ in range(2):
            result = await client.get(path)
            assert result.status_code == 200
            hits = result.json()["hits"]
            expected = [audit, processor_mcp, mcp, oidc, *(routes[name] for name in valid)]
            assert [hit.get("grant_denial") for hit in hits[: len(expected)]] == expected
            assert all(hit["log"] == "grant_denial" for hit in hits[: len(expected)])
            assert all("grant_denial" not in hit for hit in hits[len(expected) :])
            assert "forbidden" not in result.text
        assert len(queries) == 2


@pytest.mark.asyncio
async def test_search_logs_fallback_ignores_proxy_environment(os_settings: Settings) -> None:
    """The ad-hoc fallback preserves the isolated OpenSearch trust boundary."""
    response = MagicMock(spec=httpx.Response)
    response.raise_for_status.return_value = None
    response.json.return_value = {"hits": {"total": {"value": 0}, "hits": []}}
    fallback = MagicMock(spec=httpx.AsyncClient)
    fallback.__aenter__ = AsyncMock(return_value=fallback)
    fallback.__aexit__ = AsyncMock(return_value=None)
    fallback.post = AsyncMock(return_value=response)

    with patch(
        "k8s_stack_studio.lib.opensearch.httpx.AsyncClient", return_value=fallback
    ) as constructor:
        await OpenSearchClient(settings=os_settings).search_logs()

    constructor.assert_called_once_with(
        timeout=httpx.Timeout(15.0),
        verify=True,
        auth=("user", "pass"),
        trust_env=False,
    )
