from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from studio_collector.models import ATTRIBUTES, OUTCOME_FIELDS, SourceError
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
            "neurwerk.dispatch_attempted": None,
            "neurwerk.token_usage_known": "true",
            "neurwerk.cost_known": "true",
        }
    )
    values.update(updates)
    return {"group": values, "requests": 2, "totalTokens": 10, "cost": 0.03}


async def collect_llm(groups, **filters):
    def handler(request):
        import json

        payload = json.loads(request.content)
        assert payload["filters"]["attributes"] == {"agentgateway.user": "person", **filters}
        keys = {item.get("key") for item in payload["groupBy"]}
        assert {
            "neurwerk.identity_source",
            "neurwerk.identity_assurance",
            "neurwerk.identity_mode",
            "neurwerk.dispatch_attempted",
        } <= keys
        assert not {f"neurwerk.{field}" for field in OUTCOME_FIELDS} & keys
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
            START, END, {"agentgateway.user": "person", **filters}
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


async def test_absent_identity_retains_both_historical_group_keys():
    rows = await collect_llm([group(), group(**{"neurwerk.transport": "http"})])
    # Keys produced by 0.37.0, including the original null dimensions.
    assert {row.dimensions.transport: row.dimensions.key for row in rows} == {
        None: "e788651e63512d3070741255423cd0262a126bdc27aa842654cefc6da8c12fa9",
        "http": "4e40efbb71fb8704e70d2b9927159a07249164d018216213f51016ff24b338bf",
    }


async def test_linked_jwt_and_unrecorded_evidence_never_collapse_or_widen_a_filter():
    old = group(**{"neurwerk.credential_id": None})
    jwt = group(
        **{
            "neurwerk.credential_id": None,
            "neurwerk.identity_source": "keycloak-jwt",
            "neurwerk.identity_assurance": "authenticated",
            "neurwerk.dispatch_attempted": True,
        }
    )
    linked = group(
        **{
            "neurwerk.credential_id": None,
            "neurwerk.identity_source": "github-account",
            "neurwerk.identity_assurance": "provider-attributed",
            "neurwerk.identity_mode": "linked",
            "neurwerk.dispatch_attempted": "true",
        }
    )
    upgrade = {**linked, "group": {**linked["group"], "neurwerk.transport": "websocket"}}
    rows = await collect_llm([old, jwt, linked, upgrade])
    assert len({row.dimensions.key for row in rows}) == 3
    assert {row.dimensions.identity_assurance: row.requests for row in rows} == {
        None: 2,
        "authenticated": 2,
        "provider-attributed": 2,
    }
    with pytest.raises(SourceError):
        await collect_llm([jwt, linked], **{"neurwerk.identity_mode": "linked"})


@pytest.mark.parametrize("transport", ["http", "sse"])
async def test_dispatch_is_required_only_for_identity_v2_and_never_counts_upgrades(transport):
    identity = {
        "neurwerk.identity_source": "neurwerk-api-key",
        "neurwerk.identity_assurance": "authenticated",
        "neurwerk.credential_kind": "personal",
        "neurwerk.transport": transport,
    }
    missing = group(**identity)
    del missing["group"]["neurwerk.dispatch_attempted"]
    historical = group()
    del historical["group"]["neurwerk.dispatch_attempted"]
    rows = await collect_llm(
        [
            historical,
            group(**{"neurwerk.dispatch_attempted": False}),
            group(**{"neurwerk.transport": "websocket"}),
            missing,
            group(**identity, **{"neurwerk.dispatch_attempted": "false"}),
            group(**identity, **{"neurwerk.dispatch_attempted": True}),
            group(
                **{
                    **identity,
                    "neurwerk.transport": "websocket",
                    "neurwerk.dispatch_attempted": True,
                }
            ),
        ]
    )
    by_source = {row.dimensions.identity_source: row for row in rows}
    assert len(rows) == 2 and by_source[None].requests == 4
    dispatched = by_source["neurwerk-api-key"]
    assert dispatched.requests == 2 and dispatched.total_tokens == 10
    assert dispatched.cost_usd == Decimal("0.03") and dispatched.dimensions.transport == transport
    assert not await collect_llm([group(**identity)], **{"neurwerk.request_id": "blocked"})


@pytest.mark.parametrize(
    "groups",
    [
        [group(), group()],
        [group(**{"agentgateway.user": "other"})],
        [group(**{"neurwerk.identity_assurance": "authenticated"})],
        [
            group(
                **{
                    "neurwerk.identity_source": "keycloak-jwt",
                    "neurwerk.identity_assurance": "authenticated",
                }
            )
        ],
        [
            group(
                **{
                    "neurwerk.identity_source": "github-account",
                    "neurwerk.identity_mode": "linked",
                    "neurwerk.identity_assurance": "provider-attributed",
                }
            )
        ],
        [group(**{"neurwerk.cost_known": "yes"})],
        [{**group(), "requests": "2"}],
        [{**group(), "cost": -1}],
    ],
)
async def test_native_rejects_partial_or_malformed_data(groups):
    with pytest.raises(SourceError):
        await collect_llm(groups)
