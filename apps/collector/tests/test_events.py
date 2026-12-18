import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest

from studio_collector.events import EventSource, InspectionBatch, MissingEventIndexError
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
            namespace = "infra-agentgateway" if kind == "mcp" else "monitor-agentgateway-extproc"
            assert body["_source"] == [envelope]
            assert body["track_total_hits"]
            assert body["query"]["bool"]["filter"] == [
                {"term": {"kubernetes.namespace_name.keyword": namespace}},
                {"exists": {"field": f"{envelope}.id"}},
                {
                    "range": {
                        f"{envelope}.occurred_at": {"gte": START.isoformat(), "lt": END.isoformat()}
                    }
                },
            ]
        value = next(pending)
        return value if isinstance(value, httpx.Response) else httpx.Response(200, json=value)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        try:
            batch = await EventSource(client, "https://logs", kind).collect(START, END)
            return batch if isinstance(batch, InspectionBatch) else batch[0]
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
                    "principal_id": "gh:v1:" + "a" * 64,
                    "identity_source": "github-account",
                    "identity_assurance": "provider-attributed",
                    "identity_mode": "provider",
                    "transport": "websocket",
                    "provider_id": "copilot",
                    "model": "example",
                },
                "provider_outcome": "completed",
                "validation": "accepted",
                "delivery": "delivered",
                "usage_evidence": "validated",
                **updates,
            }
        },
    }


async def test_dispatch_deduplication_retains_retries_withheld_usage_and_missing_counters():
    counts = {
        "input_tokens": 8,
        "cache_read_tokens": 3,
        "cache_write_tokens": 1,
        "output_tokens": 2,
        "total_tokens": 10,
        "duration_ms": 40,
    }
    first = dispatch(**counts)
    duplicate = {**first, "_id": str(uuid4())}
    retry = dispatch(**counts)
    withheld = dispatch(
        validation="rejected", delivery="withheld", usage_evidence="unvalidated", **counts
    )
    failed = dispatch(
        provider_outcome="failed",
        validation="unknown",
        delivery="failed",
        usage_evidence="unavailable",
    )
    rows = await collect(
        [page([first, withheld], 5), page([duplicate, retry, failed], 5)], "websocket"
    )
    assert len(rows) == 3
    by_delivery = {row.dimensions.delivery: row for row in rows}
    delivered = by_delivery["delivered"]
    assert delivered.requests == delivered.tokens_known == 2
    assert delivered.total_tokens == 20 and delivered.duration_ms == 80
    assert delivered.input_tokens == 16 and delivered.output_tokens == 4
    assert delivered.cache_read_tokens == 6 and delivered.cache_write_tokens == 2
    assert delivered.counter_samples["cache_read_tokens"] == 2
    rejected = by_delivery["withheld"]
    assert rejected.requests == 1 and rejected.total_tokens == 10 and rejected.tokens_known == 0
    assert rejected.dimensions.validation == "rejected"
    assert rejected.dimensions.provider_outcome == "completed"
    assert rejected.dimensions.usage_evidence == "unvalidated"
    missing = by_delivery["failed"]
    assert missing.requests == 1 and missing.tokens_known == 0 and not missing.counter_samples
    assert all(row.cost_known == 0 for row in rows)


async def test_conflicting_dispatches_fail_the_whole_snapshot():
    first = dispatch(total_tokens=5)
    conflict = dispatch(id=first["_source"]["studio_websocket"]["id"], total_tokens=6)
    with pytest.raises(SourceError):
        await collect([page([first], 2), page([conflict], 2)], "websocket")


async def test_dispatch_preserves_the_full_producer_identifier():
    event = dispatch(total_tokens=1)
    dimensions = event["_source"]["studio_websocket"]["dimensions"]
    dimensions["model"] = "x" * 256
    (row,) = await collect([page([event], 1)], "websocket")
    assert row.dimensions.model == dimensions["model"]
    dimensions["model"] += "x"
    with pytest.raises(SourceError):
        await collect([page([event], 1)], "websocket")


@pytest.mark.parametrize(
    "counter",
    ["input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens"],
)
async def test_unavailable_dispatch_cannot_report_even_zero_tokens(counter):
    invalid = dispatch(usage_evidence="unavailable", **{counter: 0})
    with pytest.raises(SourceError):
        await collect([page([dispatch(total_tokens=1), invalid], 2)], "websocket")


@pytest.mark.parametrize(
    "counts",
    [
        {"input_tokens": 2, "output_tokens": 3, "total_tokens": 4},
        {"input_tokens": 2, "output_tokens": 3, "total_tokens": 6},
        {"output_tokens": 2, "total_tokens": 1},
        {"input_tokens": 3, "cache_read_tokens": 2, "cache_write_tokens": 2},
        {"cache_read_tokens": 3, "output_tokens": 1, "total_tokens": 3},
    ],
)
async def test_contradictory_dispatch_counters_cannot_be_validated(counts):
    with pytest.raises(SourceError):
        await collect([page([dispatch(**counts)], 1)], "websocket")


async def test_unvalidated_observations_stay_separate_without_recomputing_totals():
    events = [
        dispatch(input_tokens=2, output_tokens=3, total_tokens=5),
        dispatch(usage_evidence="unvalidated", input_tokens=2, output_tokens=3, total_tokens=7),
        dispatch(usage_evidence="unvalidated", output_tokens=1),
        dispatch(usage_evidence="unavailable", duration_ms=20),
    ]
    rows = await collect([page(events, len(events))], "websocket")
    by_evidence = {row.dimensions.usage_evidence: row for row in rows}
    known = by_evidence["validated"]
    assert known.tokens_known == known.requests == 1 and known.total_tokens == 5
    observed = by_evidence["unvalidated"]
    assert observed.requests == 2 and observed.total_tokens == 7 and observed.tokens_known == 0
    assert observed.input_tokens == 2 and observed.output_tokens == 4
    assert observed.counter_samples == {"input_tokens": 1, "output_tokens": 2}
    missing = by_evidence["unavailable"]
    assert missing.duration_ms == 20 and missing.tokens_known == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"principal_id": "person"},
        {"principal_id": "gh:v1:" + "A" * 64},
        {"principal_id": "gh:v1:" + "a" * 63},
        {"identity_mode": "linked"},
        {"identity_assurance": "authenticated"},
        {"transport": "http"},
        {"credential_kind": "personal", "credential_id": "key"},
        {"identity_source": None, "identity_assurance": None, "identity_mode": None},
    ],
)
async def test_dispatch_rejects_invalid_pseudonyms_and_inconsistent_evidence(changes):
    invalid = dispatch()
    invalid["_source"]["studio_websocket"]["dimensions"].update(changes)
    with pytest.raises(SourceError):
        await collect([page([invalid], 1)], "websocket")


def inspection(outcome="blocked", transport="http", **updates):
    event = dispatch()
    envelope = event["_source"].pop("studio_websocket")
    dimensions = envelope["dimensions"]
    dimensions.update(
        transport=transport,
        destination_kind="model",
        destination_id="chat",
        binding_id="subscription",
        operation_id="responses",
    )
    event["_source"]["studio_inspection"] = {
        "version": 1,
        "id": envelope["id"],
        "occurred_at": START.isoformat(),
        "dimensions": dimensions,
        "outcome": outcome,
        **updates,
    }
    return event


async def test_inspection_snapshot_counts_separate_outcomes_and_deduplicates_deliveries():
    first = inspection("validated", "sse")
    duplicate = {**first, "_id": str(uuid4())}
    early = inspection("blocked", "websocket")
    del early["_source"]["studio_inspection"]["dimensions"]["destination_id"]
    other = [
        inspection("validated", "sse"),
        early,
        inspection("interrupted", "sse"),
        inspection("failed"),
        inspection("incomplete"),
        inspection("blocked"),
    ]
    batch = await collect([page([first], 8), page([duplicate, *other], 8)], "inspection")
    assert isinstance(batch, InspectionBatch)
    assert len(batch.fingerprints) == 7
    assert {(d.transport, outcome): n for (d, outcome), n in batch.counts.items()} == {
        ("sse", "validated"): 2,
        ("sse", "interrupted"): 1,
        ("websocket", "blocked"): 1,
        ("http", "failed"): 1,
        ("http", "incomplete"): 1,
        ("http", "blocked"): 1,
    }
    conflict = inspection("failed", "sse", id=first["_source"]["studio_inspection"]["id"])
    with pytest.raises(SourceError):
        await collect([page([first, conflict], 2)], "inspection")


@pytest.mark.parametrize(
    "changes,dimensions",
    [
        ({"outcome": "delivered"}, {}),
        ({"outcome": "validated"}, {"transport": "websocket"}),
        ({"total_tokens": 0}, {}),
        ({"occurred_at": "2026-11-19T15:00:00+01:00"}, {}),
        ({"occurred_at": END.isoformat()}, {}),
        ({"version": 2}, {}),
        ({"id": "invalid"}, {}),
        ({}, {"transport": None}),
        ({}, {"identity_source": None, "identity_assurance": None, "identity_mode": None}),
        ({}, {"identity_assurance": "authenticated"}),
        ({}, {"tool": "search"}),
        ({}, {"delivery": "failed"}),
        ({}, {"destination_kind": "application"}),
        ({"outcome": "validated"}, {"destination_id": None}),
        ({}, {"provider_id": None}),
        ({}, {"binding_id": None}),
        ({}, {"operation_id": None}),
    ],
)
async def test_malformed_inspection_rejects_the_snapshot(changes, dimensions):
    invalid = inspection(**changes)
    invalid["_source"]["studio_inspection"]["dimensions"].update(dimensions)
    with pytest.raises(SourceError):
        await collect([page([inspection(), invalid], 2)], "inspection")
