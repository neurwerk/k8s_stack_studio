"""The project-wide Langfuse key must never expose another principal's content."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI

from k8s_stack_studio.config.settings import Settings
from k8s_stack_studio.controllers.llm_logs import router
from k8s_stack_studio.lib.auth import StudioAdmissionMiddleware, StudioPrincipal
from k8s_stack_studio.lib.dependencies import get_settings


def observation(
    identifier: str, *, owner: str = "self", when: str = "2026-10-01T12:00:00Z"
) -> dict[str, object]:
    return {
        "id": identifier,
        "userId": owner,
        "type": "GENERATION",
        "startTime": when,
        "endTime": "2026-10-01T12:00:00.275Z",
        "name": "llm",
        "model": "test-model",
        "input": '{"messages":[{"role":"user","content":"a full request"}]}',
        "output": '{"role":"assistant","content":"a full response"}',
        "metadata": {
            "attributes.http.method": "POST",
            "attributes.http.path": "/v1/chat/completions?token=hidden",
            "attributes.http.status": 200,
            "url.full": "https://service.test/?token=hidden",
            "connection_string": "postgresql://user:pass@db.example/studio",
        },
    }


def sample_response(request: httpx.Request) -> httpx.Response:
    """Return the bounded generations expected by the existing activity boundary test."""
    if request.url.params.get("filter"):
        filters = json.loads(request.url.params["filter"])
        if len(filters) == 4:
            return httpx.Response(200, json={"data": [observation("one")]})
        column = filters[-1]["column"]
        if column == "input":
            return httpx.Response(
                200,
                json={
                    "data": [observation("one"), observation("two")],
                    "meta": {"cursor": "input-next"},
                },
            )
        if column == "output":
            return httpx.Response(
                200,
                json={
                    "data": [observation("two"), observation("three")],
                    "meta": {"cursor": "output-next"},
                },
            )
        return httpx.Response(200, json={"data": []})
    return httpx.Response(200, json={"data": [observation("one")]})


@pytest.fixture
async def activity_api():
    calls: list[httpx.Request] = []
    state: dict[str, object] = {
        "enabled": True,
        "principal": StudioPrincipal("self", frozenset({"studio-user"}), frozenset(), {}),
        "result": None,
    }

    async def upstream(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.method == "GET"
        assert request.url.path == "/api/public/v2/observations"
        assert request.headers["authorization"].startswith("Basic ")
        result = state["result"]
        if isinstance(result, httpx.Response):
            return result
        return sample_response(request)

    app = FastAPI()
    app.include_router(router)
    app.add_middleware(StudioAdmissionMiddleware)

    @app.middleware("http")
    async def identity(request, call_next):
        if state["principal"] is not None:
            request.scope["user"] = state["principal"]
        return await call_next(request)

    def settings() -> Settings:
        return Settings(
            llm_logs_enabled=bool(state["enabled"]),
            langfuse_url="http://langfuse-test:3000",
            langfuse_public_key="test-public",
            langfuse_secret_key="test-secret",
        )

    app.dependency_overrides[get_settings] = settings
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_client:
        app.state.langfuse_client = upstream_client
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            yield client, calls, state


async def test_personal_activity_boundary(activity_api):
    client, calls, state = activity_api
    state["principal"] = StudioPrincipal(
        "self", frozenset({"studio-user", "langfuse-admin", "keycloak-admin"}), frozenset(), {}
    )
    result = await client.post("/api/me/llm-activity", json={})
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    assert result.json()["items"][0]["input"].endswith('"a full request"}]}')
    assert result.json()["items"][0]["metadata"] == {
        "attributes.http.method": "POST",
        "attributes.http.status": 200,
    }
    assert "hidden" not in result.text
    assert "postgresql://" not in result.text
    assert json.loads(calls[0].url.params["filter"])[0]["value"] == "self"
    assert json.loads(calls[0].url.params["filter"])[1]["value"] == ["GENERATION", "TOOL"]
    assert calls[0].url.params["limit"] == "10"

    calls.clear()
    result = await client.post(
        "/api/me/llm-activity",
        json={
            "q": "private phrase",
            "start": "2026-09-01T00:00:00Z",
            "end": "2026-10-02T00:00:00Z",
            "type": "llm",
        },
    )
    assert [item["id"] for item in result.json()["items"]] == ["one", "two", "three"]
    assert result.json()["cursor"] is None
    for request, column in zip(calls, ("input", "output"), strict=True):
        filters = json.loads(request.url.params["filter"])
        assert {(part["column"], part["operator"]) for part in filters} == {
            ("userId", "="),
            ("type", "any of"),
            ("startTime", ">="),
            ("startTime", "<"),
            (column, "matches"),
        }
        assert filters[0]["value"] == "self"
        assert filters[1]["value"] == ["GENERATION"]

    state["result"] = httpx.Response(200, json={"data": [observation("private", owner="other")]})
    result = await client.post("/api/me/llm-activity", json={})
    assert result.status_code == 502
    assert "private" not in result.text
    calls.clear()
    for field, value in (("userId", "other"), ("filter", "[]"), ("limit", 1000)):
        assert (await client.post("/api/me/llm-activity", json={field: value})).status_code == 422
    state["enabled"] = False
    assert (await client.post("/api/me/llm-activity", json={})).status_code == 404
    assert calls == []


@pytest.mark.parametrize("classification", [False, True])
async def test_native_browsing_continuation_keeps_owner_window_and_filters(
    activity_api, classification
):
    client, calls, state = activity_api
    filters = {"entry_mode": "api"} if classification else {"type": "llm"}
    rows = [observation(str(index)) for index in range(10)]
    if classification:
        rows[0]["type"] = "TOOL"
        for row in rows:
            row["metadata"] = {"neurwerk.entry_mode": "api"}
    state["result"] = httpx.Response(200, json={"data": rows, "meta": {"cursor": "native-next"}})
    first = await client.post("/api/me/llm-activity", json=filters)
    assert first.status_code == 200
    page = first.json()
    initial_params = dict(calls[-1].url.params)
    last = observation("last")  # Same timestamp as every first-page record.
    if classification:
        last["metadata"] = {"neurwerk.entry_mode": "api"}
    state["result"] = httpx.Response(200, json={"data": [last], "meta": {"cursor": None}})
    second = await client.post(
        "/api/me/llm-activity",
        json={**filters, **{key: page[key] for key in ("start", "end", "cursor")}},
    )
    assert second.status_code == 200
    assert second.json()["cursor"] is None
    assert [row["id"] for row in page["items"] + second.json()["items"]] == [
        *map(str, range(10)),
        "last",
    ]
    assert second.json()["start"] == page["start"]
    assert second.json()["end"] == page["end"]
    assert dict(calls[-1].url.params) == {**initial_params, "cursor": "native-next"}
    if classification:
        upstream_filters = json.loads(initial_params["filter"])
        assert upstream_filters[0]["value"] == "self"
        assert upstream_filters[1]["value"] == ["GENERATION", "TOOL"]
        assert upstream_filters[-1]["key"] == "neurwerk.entry_mode"
    else:
        assert initial_params["userId"] == "self"
        assert initial_params["type"] == "GENERATION"


@pytest.mark.parametrize(
    "change",
    ["cursor", "owner", "type", "classification", "start", "end", "missing-dates", "query"],
)
async def test_invalid_continuation_never_reaches_langfuse(activity_api, change):
    client, calls, state = activity_api
    state["result"] = httpx.Response(200, json={"data": [], "meta": {"cursor": "native-next"}})
    first = await client.post(
        "/api/me/llm-activity",
        json={"start": "2026-10-01T00:00:00Z", "end": "2026-10-02T00:00:00Z"},
    )
    assert first.status_code == 200
    body = {key: first.json()[key] for key in ("start", "end", "cursor")}
    if change == "owner":
        state["principal"] = StudioPrincipal("other", frozenset({"studio-user"}), frozenset(), {})
    elif change == "missing-dates":
        del body["start"]
        del body["end"]
    else:
        updates = {
            "cursor": {"cursor": f"altered-{body['cursor']}"},
            "type": {"type": "mcp"},
            "classification": {"entry_mode": "api"},
            "start": {"start": "2026-10-01T00:00:01Z"},
            "end": {"end": "2026-10-02T00:00:01Z"},
            "query": {"q": "search"},
        }
        body.update(updates[change])
    calls.clear()
    response = await client.post("/api/me/llm-activity", json=body)
    assert response.status_code == 422
    assert calls == []


@pytest.mark.parametrize("failure", ["other-owner", "oversized-page", "repeated-cursor"])
async def test_continuation_rejects_unsafe_or_nonprogressing_upstream_page(activity_api, failure):
    client, calls, state = activity_api
    state["result"] = httpx.Response(
        200, json={"data": [observation("one")], "meta": {"cursor": "native-next"}}
    )
    first = await client.post("/api/me/llm-activity", json={})
    assert first.status_code == 200
    page = first.json()
    if failure == "other-owner":
        payload = {"data": [observation("private", owner="other")]}
    elif failure == "oversized-page":
        payload = {"data": [observation(str(index)) for index in range(11)]}
    else:
        payload = {"data": [observation("two")], "meta": {"cursor": "native-next"}}
    state["result"] = httpx.Response(200, json=payload)
    calls.clear()
    response = await client.post(
        "/api/me/llm-activity",
        json={key: page[key] for key in ("start", "end", "cursor")},
    )
    assert response.status_code == 502
    assert "private" not in response.text
    assert len(calls) == 1


@pytest.mark.parametrize(
    "source,billing", [("company", "company_api"), ("caller_supplied", "personal_api")]
)
async def test_historical_credential_metadata_remains_readable(activity_api, source, billing):
    client, calls, state = activity_api
    row = observation("historical")
    row["metadata"] = {
        "neurwerk.provider_credential_source": source,
        "neurwerk.target_credential_mode": source,
        "neurwerk.billing_classification": billing,
        "neurwerk.cost_known": False,
    }
    state["result"] = httpx.Response(200, json={"data": [row]})
    result = await client.post("/api/me/llm-activity", json={})
    assert result.status_code == 200
    metadata = result.json()["items"][0]["gateway"]
    assert metadata["provider_credential_source"] is None
    assert metadata["target_credential_mode"] == "unknown"
    assert metadata["billing_classification"] == "unknown"
    assert metadata["cost_known"] is False
    calls.clear()
    for field, value in [
        ("provider_credential_source", source),
        ("billing_classification", billing),
    ]:
        assert (await client.post("/api/me/llm-activity", json={field: value})).status_code == 422
    assert calls == []


async def test_linked_activity_cannot_claim_platform_authentication_or_a_key(activity_api):
    client, _, state = activity_api
    linked = {
        "neurwerk.identity_source": "github-account",
        "neurwerk.identity_mode": "linked",
        "neurwerk.identity_assurance": "provider-attributed",
    }
    data = [
        {**observation("linked"), "metadata": linked},
        {
            **observation("raised"),
            "metadata": {**linked, "neurwerk.identity_assurance": "authenticated"},
        },
        {**observation("key"), "metadata": {**linked, "neurwerk.credential_id": "unexpected"}},
    ]
    state["result"] = httpx.Response(200, json={"data": data})
    result = await client.post("/api/me/llm-activity", json={})
    assert result.status_code == 200
    assert "a full request" not in result.text and "a full response" not in result.text
    by_id = {item["id"]: item["gateway"] for item in result.json()["items"]}
    assert by_id["linked"]["identity_assurance"] == "provider-attributed"
    for invalid in ("raised", "key"):
        assert by_id[invalid]["identity_assurance"] is None
        assert by_id[invalid]["credential_id"] is None


@pytest.mark.parametrize(
    "evidence",
    [
        {
            "neurwerk.identity_source": "github-account",
            "neurwerk.identity_mode": "linked",
            "neurwerk.identity_assurance": "provider-attributed",
        },
        {"neurwerk.identity_assurance": "authenticated"},
        {"neurwerk.identity_mode": "linked"},
        {"neurwerk.credential_kind": "personal"},
        {"neurwerk.credential_id": "unverified-key", "neurwerk.credential_kind": "managed"},
        {
            "neurwerk.identity_source": "neurwerk-api-key",
            "neurwerk.identity_assurance": "authenticated",
            "neurwerk.credential_id": "unverified-key",
        },
        {
            "neurwerk.identity_source": "keycloak-jwt",
            "neurwerk.identity_assurance": "authenticated",
            "neurwerk.credential_kind": "malformed",
        },
        {
            "neurwerk.identity_source": "keycloak-jwt",
            "neurwerk.identity_assurance": "authenticated",
            "attributes.neurwerk.identity_source": "github-account",
        },
    ],
)
async def test_attribution_cannot_expose_content_or_search_matches(activity_api, evidence):
    client, _, state = activity_api
    row = observation("summary")
    row.update(
        name="private-name",
        model="private-model",
        sessionId="private-session",
        level="private-level",
        statusMessage="private-status",
        totalUsage=12,
        metadata={
            **evidence,
            "neurwerk.token_usage_known": True,
            "neurwerk.requested_model": "private-model",
            "attributes.gen_ai.response.model": "private-response",
            "attributes.langfuse.observation.input.query": "private-query",
            "attributes.langfuse.observation.output.content": "private-content",
            "mcp.tool": "private-tool",
            "mcp.server": "private-server",
        },
    )
    tool = {**row, "id": "tool", "type": "TOOL"}
    flattened = {**tool, "id": "flattened", "input": None, "output": None}
    state["result"] = httpx.Response(200, json={"data": [row, tool, flattened]})
    result = await client.post("/api/me/llm-activity", json={})
    assert result.status_code == 200
    assert "private-" not in result.text and "unverified-key" not in result.text
    generation, direct, fallback = result.json()["items"]
    assert generation["input"] is None and generation["output"] is None
    for item in (direct, fallback):
        assert item["parameters"] is None and item["result"] is None
    for item in (generation, direct, fallback):
        assert item["metadata"] == {}
        assert item["accounting"]["tokens"]["complete_total"] == 12
        assert item["gateway"]["identity_assurance"] != "authenticated"
    state["result"] = httpx.Response(200, json={"data": [row]})
    search = await client.post("/api/me/llm-activity", json={"type": "llm", "q": "full request"})
    assert search.status_code == 200 and search.json()["items"] == []


async def test_consistent_authenticated_activity_keeps_owner_content(activity_api):
    client, _, state = activity_api
    jwt = {
        "neurwerk.identity_source": "keycloak-jwt",
        "neurwerk.identity_assurance": "authenticated",
    }
    key = {
        "neurwerk.identity_source": "neurwerk-api-key",
        "neurwerk.identity_assurance": "authenticated",
        "neurwerk.credential_id": "x" * 256,
        "neurwerk.credential_kind": "personal",
    }
    rows = [{**observation("jwt"), "metadata": jwt}, {**observation("key"), "metadata": key}]
    state["result"] = httpx.Response(200, json={"data": rows})
    result = await client.post("/api/me/llm-activity", json={})
    assert result.status_code == 200
    items = result.json()["items"]
    assert [item["input"] for item in items] == [row["input"] for row in rows]
    assert items[1]["gateway"]["credential_id"] == "x" * 256


@pytest.mark.parametrize(
    "inspection,source,target",
    [
        ("scanned", "override", "override"),
        ("cached_decision", "global", "none"),
        ("disabled", "global", "global"),
        ("not_scanned", "none", "none"),
    ],
)
async def test_classified_activity_stays_self_only_and_allowlisted(
    activity_api, inspection, source, target
):
    client, calls, state = activity_api
    state["principal"] = StudioPrincipal(
        "self", frozenset({"studio-user", "langfuse-admin", "gateway-admin"}), frozenset(), {}
    )
    row = observation("normalized")
    metadata = {
        "neurwerk.entry_mode": "forward_proxy",
        "neurwerk.destination_kind": "model",
        "neurwerk.destination_id": "example",
        "neurwerk.provider_credential_source": source,
        "neurwerk.target_credential_mode": target,
        "neurwerk.request_text_inspection": inspection,
        "neurwerk.dispatch_binding_id": "selected-binding",
        "neurwerk.dispatch_destination_id": "selected-model",
        "neurwerk.dispatch_attempted": True,
        "neurwerk.request_outcome": "http_error",
        "neurwerk.request_id": "request-1",
        "neurwerk.token_usage_known": True,
        "neurwerk.cost_known": False,
        "neurwerk.provider_id": {"authorization": "must-not-escape"},
        "neurwerk.cookies": "must-not-escape",
        "response.body": "restored-must-not-escape",
        "attributes.http.method": {"unexpected": "must-not-escape"},
    }
    row.update(metadata=metadata, totalUsage=0, totalCost=0)
    state["result"] = httpx.Response(200, json={"data": [row]})
    result = await client.post(
        "/api/me/llm-activity",
        json={
            "type": "llm",
            "q": "example",
            "provider_credential_source": source,
            "entry_mode": "forward_proxy",
        },
    )
    assert result.status_code == 200
    assert len(result.json()["items"]) == 1  # Search branches deduplicate the same observation.
    item = result.json()["items"][0]
    assert item["gateway"]["billing_classification"] == "unknown"
    assert item["gateway"]["provider_credential_source"] == source
    assert item["gateway"]["target_credential_mode"] == target
    assert item["gateway"]["request_text_inspection"] == inspection
    assert item["gateway"]["dispatch_binding_id"] == "selected-binding"
    assert item["gateway"]["dispatch_destination_id"] == "selected-model"
    assert item["gateway"]["dispatch_attempted"] is True
    assert item["gateway"]["request_outcome"] == "http_error"
    assert item["gateway"]["provider_id"] is None
    assert item["accounting"]["tokens"]["complete_total"] == 0
    assert item["accounting"]["cost_usd"]["complete_total"] is None
    assert "must-not-escape" not in result.text
    for call in calls:
        conditions = json.loads(call.url.params["filter"])
        assert conditions[0] == {
            "type": "string",
            "column": "userId",
            "operator": "=",
            "value": "self",
        }
        assert {part["key"] for part in conditions if part["column"] == "metadata"} == {
            "neurwerk.entry_mode",
            "neurwerk.provider_credential_source",
        }
    row["userId"] = "other"
    state["result"] = httpx.Response(200, json={"data": [row]})
    assert (
        await client.post("/api/me/llm-activity", json={"entry_mode": "forward_proxy"})
    ).status_code == 502
    row["userId"] = "self"
    state["result"] = httpx.Response(200, json={"data": [row]})
    assert (
        await client.post("/api/me/llm-activity", json={"entry_mode": "api"})
    ).status_code == 502
    calls.clear()
    for extra in (
        {"user_id": "other"},
        {"metadata": {"userId": "other"}},
        {"provider_id": "x" * 257},
        {"type": "application"},
    ):
        assert (await client.post("/api/me/llm-activity", json=extra)).status_code == 422
    assert calls == []


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {
            "attributes.neurwerk.request_text_inspection": "scanned",
            "attributes.neurwerk.dispatch_attempted": True,
            "headers": {"neurwerk.request_outcome": "http_error"},
            "neurwerk.request_context": {"target_credential_mode": "global"},
        },
        {
            "neurwerk.request_text_inspection": "enabled",
            "neurwerk.target_credential_mode": "subscription",
            "neurwerk.request_outcome": "success",
            "neurwerk.dispatch_attempted": "true",
            "neurwerk.dispatch_binding_id": {"id": "untrusted"},
            "neurwerk.dispatch_destination_id": "untrusted\nmodel",
        },
    ],
)
async def test_historical_activity_does_not_turn_reported_zero_into_free(activity_api, metadata):
    client, _, state = activity_api
    row = observation("historical")
    original = row["metadata"]
    assert isinstance(original, dict)
    original.update(metadata)
    row.update(totalUsage=0, totalCost=0)
    state["result"] = httpx.Response(200, json={"data": [row]})
    response = await client.post("/api/me/llm-activity", json={})
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["tokens"] == item["costUsd"] == 0
    assert item["accounting"]["tokens"]["state"] == "unknown"
    assert item["accounting"]["cost_usd"]["complete_total"] is None
    assert item["gateway"]["request_text_inspection"] == "unknown"
    assert item["gateway"]["target_credential_mode"] == "unknown"
    assert item["gateway"]["request_outcome"] == "unknown"  # Even with recorded HTTP 200.
    assert item["gateway"]["dispatch_attempted"] is None
    assert item["gateway"]["dispatch_binding_id"] is None
    assert item["gateway"]["dispatch_destination_id"] is None


@pytest.mark.parametrize(
    "flag, expected",
    [(True, "Error"), (False, "Completed"), ("true", "Error"), ("false", "Completed")],
)
async def test_mcp_recorded_error_flag_takes_precedence(activity_api, flag, expected):
    client, _, state = activity_api
    row = observation("tool-result")
    row.update(
        type="TOOL",
        level="DEFAULT",
        statusMessage="Completed" if expected == "Error" else "Error",
        metadata={"attributes.langfuse.observation.output.isError": flag},
    )
    state["result"] = httpx.Response(200, json={"data": [row]})
    response = await client.post("/api/me/llm-activity", json={"type": "mcp"})
    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == expected


async def test_mcp_unrecognized_error_flag_preserves_message(activity_api):
    client, _, state = activity_api
    row = observation("tool-result")
    row.update(
        type="TOOL",
        level="DEFAULT",
        statusMessage="Connection refused",
        metadata={"attributes.langfuse.observation.output.isError": "unknown"},
    )
    state["result"] = httpx.Response(200, json={"data": [row]})
    response = await client.post("/api/me/llm-activity", json={"type": "mcp"})
    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == "Connection refused"


async def test_mcp_status_redacts_credentials_without_losing_error_context(activity_api):
    client, _, state = activity_api
    row = observation("tool-error")
    row.update(
        type="TOOL",
        level="ERROR",
        statusMessage=(
            "Connection refused using Bearer synthetic-bearer "
            "at https://synthetic-user:synthetic-password@tool.example/"
            "?api_key=synthetic-query; retry after reconnecting"
        ),
    )
    state["result"] = httpx.Response(200, json={"data": [row]})
    response = await client.post("/api/me/llm-activity", json={"type": "mcp"})
    assert response.status_code == 200
    status = response.json()["items"][0]["status"]
    assert "Connection refused" in status
    assert "retry after reconnecting" in status
    assert "tool.example" in status
    for credential in (
        "synthetic-bearer",
        "synthetic-user",
        "synthetic-password",
        "synthetic-query",
    ):
        assert credential not in status
        assert credential not in response.text


@pytest.mark.parametrize("level, expected", [("ERROR", "ERROR"), ("DEFAULT", None), (None, None)])
async def test_mcp_status_without_message_preserves_level_fallback(activity_api, level, expected):
    client, _, state = activity_api
    row = observation("tool-status")
    row.update(type="TOOL", level=level)
    state["result"] = httpx.Response(200, json={"data": [row]})
    response = await client.post("/api/me/llm-activity", json={"type": "mcp"})
    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == expected
