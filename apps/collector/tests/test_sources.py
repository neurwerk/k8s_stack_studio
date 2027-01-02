from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from studio_collector.models import ATTRIBUTES, SourceError
from studio_collector.sources import LlmSource

START = datetime(2026, 11, 16, 10, tzinfo=UTC)
END = START + timedelta(hours=1)


def group(**updates):
    values = dict.fromkeys([*ATTRIBUTES.values(), "requestModel"])
    values.update(
        {
            "agentgateway.user": "person",
            "neurwerk.app_id": "editor",
            "neurwerk.credential_id": "key",
            "requestModel": "example",
            "neurwerk.token_usage_known": "true",
            "neurwerk.cost_known": "true",
        }
    )
    values.update(updates)
    return {"group": values, "requests": 2, "totalTokens": 10, "cost": 0.03}


async def collect_llm(groups):
    def handler(request):
        import json

        payload = json.loads(request.content)
        assert payload["filters"]["attributes"] == {"agentgateway.user": "person"}
        assert "neurwerk.request_id" not in str(payload["groupBy"])
        return httpx.Response(
            200,
            json={
                "timeRange": payload["timeRange"],
                "groups": groups,
                "filterOptions": {"agentgateway.user": ["unrelated"]},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await LlmSource(client, "http://gateway").collect(
            START, END, {"agentgateway.user": "person"}
        )


async def test_native_dimensions_reported_sums_and_completeness():
    rows = await collect_llm(
        [group(), group(**{"neurwerk.token_usage_known": None, "neurwerk.cost_known": False})]
    )
    assert len(rows) == 1
    row = rows[0]
    assert row.dimensions.principal_id == "person"
    assert row.dimensions.app_id == "editor" and row.dimensions.credential_id == "key"
    assert row.requests == 4 and row.total_tokens == 20
    assert row.cost_usd == Decimal("0.06")
    assert row.cost_known == row.tokens_known == 2


async def test_native_websocket_upgrades_never_add_requests_tokens_or_charges():
    http = group(**{"neurwerk.transport": "http"})
    upgrade = group(**{"neurwerk.transport": "websocket"})
    assert await collect_llm([http, upgrade]) == await collect_llm([http])


def inline_group(**changes):
    return group(
        **{
            "requestModel": "",
            "neurwerk.app_id": None,
            "neurwerk.credential_kind": "personal",
            "neurwerk.entry_mode": "forward_proxy",
            "neurwerk.transport": "sse",
            "neurwerk.destination_kind": "model",
            "neurwerk.destination_id": "remote/github/copilot/gpt-41-copilot",
            "neurwerk.provider_id": "github-copilot",
            "neurwerk.binding_id": "copilot-inline",
            "neurwerk.protocol_profile": "github-copilot-inline-v1",
            "neurwerk.operation_id": "create",
            "neurwerk.provider_credential_source": "override",
            "neurwerk.policy_revision": "a" * 64,
            "neurwerk.requested_model": "gpt-41-copilot",
            "neurwerk.resolved_model": "gpt-41-copilot",
            "neurwerk.billing_classification": "subscription",
            **changes,
        }
    )


@pytest.mark.parametrize("model", ["", None, "gpt-41-copilot"])
async def test_inline_url_engine_survives_native_collection(model):
    ordinary, inline = await collect_llm([group(), inline_group(requestModel=model)])
    assert ordinary.dimensions.model == "example"
    assert inline.dimensions.model == "gpt-41-copilot"
    assert inline.dimensions.app_id is None and inline.dimensions.credential_id == "key"
    assert inline.requests == inline.tokens_known == 2 and inline.total_tokens == 10


@pytest.mark.parametrize("transport", [None, "http"])
async def test_inline_error_before_stream_preserves_unknown_usage(transport):
    failure = inline_group(
        **{
            "neurwerk.transport": transport,
            "neurwerk.token_usage_known": False,
            "neurwerk.cost_known": False,
        }
    )
    failure.update(requests=1, totalTokens=0, errors=1, cost=None)
    (row,) = await collect_llm([failure])
    assert row.dimensions.model == "gpt-41-copilot"
    assert row.dimensions.transport == transport
    assert row.requests == row.errors == 1 and row.tokens_known == row.cost_known == 0


async def test_other_profiles_do_not_infer_a_model():
    (row,) = await collect_llm([group(requestModel=None)])
    assert row.dimensions.model is None
    with pytest.raises(SourceError):
        await collect_llm([group(requestModel="")])


@pytest.mark.parametrize(
    "change",
    [
        {"requestModel": "other"},
        {"neurwerk.requested_model": "other"},
        {"neurwerk.resolved_model": None},
        {
            "neurwerk.requested_model": "copilot-nes-oct",
            "neurwerk.resolved_model": "copilot-nes-oct",
            "neurwerk.destination_id": "remote/github/copilot/copilot-nes-oct",
        },
        {"neurwerk.destination_id": "remote/github/copilot/subscription"},
        {"neurwerk.provider_id": "other"},
        {"neurwerk.protocol_profile": "github-copilot-chat-v1"},
        {"neurwerk.binding_id": None},
        {"neurwerk.policy_revision": None},
        {"neurwerk.operation_id": "other"},
        {"neurwerk.entry_mode": "api"},
        {"neurwerk.destination_kind": "mcp"},
        {"neurwerk.credential_kind": "managed"},
        {"neurwerk.credential_id": None},
        {"neurwerk.provider_credential_source": "global"},
        {"neurwerk.billing_classification": "global_api"},
        {"neurwerk.transport": "websocket"},
        {"neurwerk.transport": None},
        {"neurwerk.transport": "http"},
    ],
)
async def test_inline_engine_requires_consistent_attribution(change):
    with pytest.raises(SourceError):
        await collect_llm([inline_group(**change)])


@pytest.mark.parametrize(
    "groups",
    [
        [group(), group()],
        [group(**{"agentgateway.user": "other"})],
        [group(**{"neurwerk.cost_known": "yes"})],
        [{**group(), "requests": "2"}],
        [{**group(), "cost": -1}],
    ],
)
async def test_native_rejects_partial_or_malformed_data(groups):
    with pytest.raises(SourceError):
        await collect_llm(groups)
