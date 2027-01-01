import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest

from studio_collector.events import EventSource, MissingEventIndexError
from studio_collector.models import SourceError
from studio_collector.pricing import Account, Catalogue, Price

START = datetime(2026, 11, 19, 14, tzinfo=UTC)
END = START + timedelta(hours=1)


def hit(*, event_id=None, timestamp=None, server="brave"):
    return {
        "_index": "fluent-bit-2026.11.19",
        "_id": str(uuid4()),
        "_source": {
            "studio_mcp": {
                "version": 1,
                "id": event_id or str(uuid4()),
                "occurred_at": timestamp or START.isoformat(),
                "dimensions": {
                    "server": server,
                    "tool": f"neurwerk-contextforge-{server}-brave-web-search",
                    "principal_id": "person",
                    "app_id": "studio",
                },
            }
        },
    }


def page(hits, total):
    return {
        "_scroll_id": "snapshot",
        "timed_out": False,
        "_shards": {"total": 1, "successful": 1, "failed": 0},
        "hits": {"total": {"value": total, "relation": "eq"}, "hits": hits},
    }


async def collect(pages, kind="mcp"):
    pending = iter(pages)
    cleared = []

    def handler(request):
        if request.method == "DELETE":
            cleared.append(True)
            return httpx.Response(200, json={"succeeded": True})
        if request.url.path.endswith("/_search"):
            body = json.loads(request.content)
            envelope = f"studio_{kind}"
            assert body["_source"] == [envelope]
            assert body["track_total_hits"]
            filters = body["query"]["bool"]["filter"]
            if kind == "websocket":
                terms = {key: value for f in filters for key, value in f.get("term", {}).items()}
                assert terms == {
                    "kubernetes.namespace_name.keyword": "monitor-agentgateway-extproc",
                    "kubernetes.container_name.keyword": "extproc",
                }
                assert {
                    "prefix": {
                        "kubernetes.pod_name.keyword": "monitor-agentgateway-extproc-deployment-"
                    }
                } in filters
            assert filters[-1] == {
                "range": {
                    f"{envelope}.occurred_at": {"gte": START.isoformat(), "lt": END.isoformat()}
                }
            }
        value = next(pending)
        return value if isinstance(value, httpx.Response) else httpx.Response(200, json=value)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        try:
            rows, _ = await EventSource(client, "https://logs", kind).collect(START, END)
            return rows
        finally:
            assert cleared


async def test_snapshot_pages_deduplicate_deliveries_but_not_separate_invocations():
    first = hit()
    duplicate = deepcopy(first)
    duplicate["_id"] = str(uuid4())
    second = hit()
    rows = await collect([page([first], 3), page([duplicate, second], 3)])
    assert len(rows) == 1 and rows[0].requests == 2
    assert rows[0].dimensions.app_id == "studio"
    catalogue = Catalogue(
        default_rate=Decimal(0),
        accounts=[
            Account(
                server="brave",
                billing_account="search",
                prices=[
                    Price(
                        effective_from=START,
                        tools={
                            "neurwerk-contextforge-brave-brave-web-search": Decimal(5),
                        },
                    )
                ],
            )
        ],
    )
    assert catalogue.apply(rows[0], START).cost_usd == Decimal("0.010")
    free = (await collect([page([hit(server="free")], 1)]))[0]
    assert catalogue.apply(free, START).cost_known == 1
    assert catalogue.apply(free, START).cost_usd == 0
    assert Catalogue().apply(free, START).cost_known == 0


@pytest.mark.parametrize(
    "fault",
    [
        "timeout",
        "shard",
        "approximate",
        "total",
        "empty",
        "repeated",
        "conflict",
        "http",
    ],
)
async def test_incomplete_or_conflicting_snapshots_never_return_partial_counts(fault):
    first = hit()
    next_hit = hit()
    second = page([next_hit], 2)
    if fault == "timeout":
        second["timed_out"] = True
    elif fault == "shard":
        second["_shards"]["failed"] = 1
    elif fault == "approximate":
        second["hits"]["total"]["relation"] = "gte"
    elif fault == "total":
        second["hits"]["total"]["value"] = 3
    elif fault == "empty":
        second["hits"]["hits"] = []
    elif fault == "repeated":
        second["hits"]["hits"] = [first]
    elif fault == "conflict":
        next_hit["_source"]["studio_mcp"]["id"] = first["_source"]["studio_mcp"]["id"]
        next_hit["_source"]["studio_mcp"]["dimensions"]["app_id"] = "other"
    elif fault == "http":
        second = httpx.Response(503)
    with pytest.raises(SourceError):
        await collect([page([first], 2), second])


@pytest.mark.parametrize(
    "updates",
    [
        {"id": "not-a-uuid"},
        {"occurred_at": "2026-11-19T14:00:00"},
        {"arguments": {"private": "not accepted"}},
    ],
)
async def test_invalid_event_rejects_the_entire_bucket(updates):
    invalid = hit()
    invalid["_source"]["studio_mcp"].update(updates)
    with pytest.raises(SourceError):
        await collect([page([hit(), invalid], 2)])


async def test_event_boundaries_and_late_recollection_are_whole_calls():
    first = hit(timestamp="2026-11-19T15:00:00+01:00")
    late = hit(timestamp="2026-11-19T14:59:59.999999Z")
    assert (await collect([page([first], 1)]))[0].requests == 1
    assert (await collect([page([first, late], 2)]))[0].requests == 2
    for timestamp in [END.isoformat(), (START - timedelta(microseconds=1)).isoformat()]:
        with pytest.raises(SourceError):
            await collect([page([hit(timestamp=timestamp)], 1)])


async def test_empty_complete_snapshot_is_empty_usage():
    assert await collect([page([], 0)]) == []


async def test_newer_logs_cannot_make_an_expired_day_look_empty():
    midnight = END.replace(hour=0) + timedelta(days=1)
    expired = "fluent-bit-2026.11.19"

    def search(request):
        if request.method == "DELETE":
            return httpx.Response(200)
        # A wildcard search still succeeds because the next day is available.
        if expired in request.url.path and request.url.params.get("ignore_unavailable") == "false":
            return httpx.Response(
                404, json={"error": {"type": "index_not_found_exception", "index": expired}}
            )
        return httpx.Response(200, json=page([], 0))

    async with httpx.AsyncClient(transport=httpx.MockTransport(search)) as client:
        source = EventSource(client, "https://logs", "websocket")
        for end in (midnight, midnight + timedelta(minutes=30)):
            with pytest.raises(MissingEventIndexError) as missing:
                await source.collect(end - timedelta(hours=1), end)
            assert missing.value.day == START.date()
        assert await source.collect(midnight, midnight + timedelta(hours=1)) == ([], {})


def dispatch(**updates):
    return {
        "_index": "fluent-bit-2026.11.19",
        "_id": str(uuid4()),
        "_source": {
            "studio_websocket": {
                "version": 1,
                "id": str(uuid4()),
                "occurred_at": START.isoformat(),
                "dimensions": {
                    "principal_id": "person",
                    "credential_id": "key",
                    "credential_kind": "personal",
                    "app_id": "editor",
                    "binding_id": "editor-proxy",
                    "provider_id": "copilot",
                    "destination_kind": "model",
                    "destination_id": "chat",
                    "protocol_profile": "responses",
                    "entry_mode": "proxy",
                    "provider_credential_source": "client",
                    "policy_revision": "revision",
                    "requested_model": "alias",
                    "resolved_model": "example",
                    "billing_classification": "subscription",
                    "model": "example",
                    "operation_id": "create",
                    "transport": "websocket",
                },
                "provider_outcome": "completed",
                "validation": "accepted",
                "delivery": "written",
                "duration_ms": 40,
                "usage_evidence": "validated",
                **updates,
            }
        },
    }


async def test_two_creates_on_one_socket_count_once_each_across_scroll_pages():
    first = dispatch(
        input_tokens=8,
        output_tokens=2,
        total_tokens=10,
        cache_read_tokens=7,
        cache_write_tokens=6,
        reasoning_tokens=1,
    )
    duplicate = deepcopy(first)
    duplicate["_id"] = str(uuid4())
    duplicate["_source"]["studio_websocket"].update(
        version=1.0, duration_ms=40.0, total_tokens=10.0
    )
    second = dispatch(input_tokens=4, output_tokens=0, total_tokens=4, cache_read_tokens=0)
    (row,) = await collect([page([first], 3), page([duplicate, second], 3)], "websocket")
    assert row.requests == row.tokens_known == row.cost_known == 2
    assert row.cost_usd == 0 and row.errors == 0 and row.duration_ms == 80
    assert row.input_tokens == 12 and row.output_tokens == 2 and row.total_tokens == 14
    assert row.cache_read_tokens == 7 and row.cache_write_tokens == 6 and row.reasoning_tokens == 1
    assert row.counter_samples["cache_read_tokens"] == row.counter_samples["output_tokens"] == 2
    assert row.counter_samples["cache_write_tokens"] == row.counter_samples["reasoning_tokens"] == 1


async def test_interruption_before_or_after_terminal_preserves_only_observed_usage():
    before = dispatch(
        provider_outcome="unknown",
        validation="unknown",
        delivery="partial",
        usage_evidence="unavailable",
    )
    after = dispatch(delivery="partial", input_tokens=8, output_tokens=2, total_tokens=10)
    (row,) = await collect([page([before, after], 2)], "websocket")
    assert row.requests == row.errors == 2 and row.duration_ms == 80
    assert row.total_tokens == 10 and row.tokens_known == 1
    assert row.input_tokens == 8 and row.output_tokens == 2 and row.reasoning_tokens is None
    assert row.counter_samples == {
        "errors": 2,
        "duration_ms": 2,
        "input_tokens": 1,
        "output_tokens": 1,
    }
    withheld = dispatch(validation="rejected", delivery="withheld", input_tokens=1, output_tokens=2)
    (row,) = await collect([page([withheld], 1)], "websocket")
    assert row.requests == row.errors == 1 and row.input_tokens == 1 and row.output_tokens == 2
    assert row.total_tokens == row.tokens_known == 0


@pytest.mark.parametrize(
    "field",
    ["principal_id", "credential_id", "app_id", "binding_id", "model", "billing_classification"],
)
async def test_distinct_attribution_never_shares_counters_or_prices(field):
    first = dispatch(total_tokens=5)
    second = dispatch(total_tokens=0)
    second["_source"]["studio_websocket"]["dimensions"][field] = "other"
    rows = await collect([page([first, second], 2)], "websocket")
    assert len(rows) == 2
    other = next(row for row in rows if getattr(row.dimensions, field) == "other")
    assert other.requests == other.tokens_known == 1 and other.total_tokens == 0
    assert other.cost_known == (0 if field == "billing_classification" else 1)


async def test_duplicate_uuid_with_conflicting_usage_rejects_the_whole_snapshot():
    first = dispatch(total_tokens=5)
    conflict = dispatch(id=first["_source"]["studio_websocket"]["id"], total_tokens=6)
    with pytest.raises(SourceError):
        await collect([page([first], 2), page([conflict], 2)], "websocket")


@pytest.mark.parametrize(
    "updates,dimensions",
    [
        ({"id": uuid4().hex}, {}),
        ({"id": "00000000-0000-0000-0000-000000000000"}, {}),
        ({"occurred_at": "2026-11-19T15:00:00+01:00"}, {}),
        ({"version": True}, {}),
        ({"body": "not metadata"}, {}),
        ({"duration_ms": False}, {}),
        ({"duration_ms": 1.5}, {}),
        ({"total_tokens": 2**53}, {}),
        ({"total_tokens": "5"}, {}),
        ({"usage_evidence": "unavailable", "total_tokens": 0}, {}),
        ({"input_tokens": 2, "output_tokens": 3, "total_tokens": 6}, {}),
        ({"input_tokens": 2, "cache_read_tokens": 3}, {}),
        ({"input_tokens": 2, "cache_write_tokens": 3}, {}),
        ({"output_tokens": 2, "reasoning_tokens": 3}, {}),
        ({}, {"principal_id": None}),
        ({}, {"request_id": "upgraded-connection"}),
        ({}, {"transport": "http"}),
        ({}, {"operation_id": "upgrade"}),
        ({}, {"tool": "search"}),
    ],
)
async def test_invalid_dispatch_never_partially_refreshes_a_bucket(updates, dimensions):
    invalid = dispatch(**{"total_tokens": 5, **updates})
    invalid["_source"]["studio_websocket"]["dimensions"].update(dimensions)
    with pytest.raises(SourceError):
        await collect([page([dispatch(total_tokens=1), invalid], 2)], "websocket")
