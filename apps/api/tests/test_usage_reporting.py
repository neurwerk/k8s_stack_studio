import os
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import override
from uuid import uuid4
from zoneinfo import ZoneInfo

import asyncpg
import httpx
import pytest
from studio_collector import store
from studio_collector.events import Inspection, InspectionBatch
from studio_collector.models import Dimensions, UsageRow
from studio_collector.pricing import Account, Catalogue, Price

from k8s_stack_studio.config.settings import Settings
from k8s_stack_studio.lib.usage import UsageReader
from k8s_stack_studio.models.gateway_metadata import UsageQuery


@pytest.fixture
async def reporting():
    dsn = os.environ.get("USAGE_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("USAGE_TEST_DATABASE_URL must name a disposable test database")
    connection = await asyncpg.connect(dsn)
    schema = "usage_api_test_" + uuid4().hex
    await connection.execute(f'CREATE SCHEMA "{schema}"')
    await connection.execute(f'SET search_path TO "{schema}"')
    timezone = ZoneInfo("UTC")
    await store.initialize(connection, timezone)
    await connection.execute(
        "UPDATE usage_meta SET activated_at=$1,mcp_events_activated_at=$1",
        datetime(2026, 11, 1, tzinfo=UTC),
    )

    class Reader(UsageReader):
        @override
        @asynccontextmanager
        async def connection(self):
            async with connection.transaction(isolation="repeatable_read", readonly=True):
                yield connection

    async with httpx.AsyncClient() as client:
        try:
            yield Reader(Settings(usage_timezone="UTC"), client), connection
        finally:
            await connection.execute(f'DROP SCHEMA "{schema}" CASCADE')
            await connection.close()


async def test_sql_scope_filters_daily_consistency_missing_and_zero(reporting):
    reader, connection = reporting
    start = datetime(2026, 11, 2, tzinfo=UTC)
    for hour in range(24):
        a = start + timedelta(hours=hour)
        rows = (
            []
            if hour
            else [
                UsageRow(
                    dimensions=Dimensions(principal_id="self", app_id="editor", model="m"),
                    requests=Decimal(2),
                    total_tokens=20,
                    cost_usd=Decimal("0.01"),
                    tokens_known=Decimal(2),
                    cost_known=Decimal(2),
                ),
                UsageRow(
                    dimensions=Dimensions(principal_id="other", app_id="editor", model="m"),
                    requests=Decimal(99),
                    total_tokens=990,
                ),
            ]
        )
        await store.replace(
            connection,
            "llm",
            a,
            a + timedelta(hours=1),
            a + timedelta(hours=1),
            ZoneInfo("UTC"),
            rows,
        )
    result = await reader.fetch_daily_usage("self", date(2026, 11, 2), date(2026, 11, 3))
    assert result.days[0].models[0].requests == 2
    assert result.days[0].coverage.complete
    assert not result.days[1].coverage.complete and result.days[1].models == []
    sources = await reader.fetch_source_breakdown(
        "self", date(2026, 11, 2), date(2026, 11, 2), UsageQuery(app_id="editor")
    )
    assert len(sources.people) == 1 and sources.people[0].user_id == "self"
    assert sources.apps[0].total_tokens == 20
    none = await reader.fetch_daily_usage(
        "self", date(2026, 11, 2), date(2026, 11, 2), UsageQuery(app_id="different")
    )
    assert none.days[0].coverage.complete and not none.days[0].models
    hourly = await reader.rows(
        connection, "self", start, start + timedelta(days=1), UsageQuery(), daily=False
    )
    assert sum(row.requests for _, row in hourly) == result.days[0].models[0].requests


async def test_stored_evidence_preserves_principals_history_and_delivery(reporting):
    reader, connection = reporting
    start = datetime(2026, 11, 2, tzinfo=UTC)
    end = start + timedelta(hours=1)
    day = start.date()
    await connection.execute("UPDATE usage_meta SET websocket_activated_at=$1", start)
    provider = "gh:v1:" + "f" * 64

    def row(person="self", **fields):
        return UsageRow(
            dimensions=Dimensions(principal_id=person, model="example", **fields),
            requests=Decimal(1),
        )

    personal = {"credential_id": "key", "credential_kind": "personal"}
    key = {"identity_source": "neurwerk-api-key", "identity_assurance": "authenticated"}
    github = {"identity_source": "github-account", "identity_assurance": "provider-attributed"}
    native = [
        row(**personal),
        row(**key, **personal),
        row("service", **key, credential_id="job", credential_kind="managed"),
        row(identity_source="keycloak-jwt", identity_assurance="authenticated"),
        row(**github, identity_mode="linked"),
        row(provider, **github, identity_mode="provider"),
    ]
    withheld = row(
        **github,
        identity_mode="linked",
        transport="websocket",
        provider_outcome="completed",
        validation="rejected",
        delivery="withheld",
        usage_evidence="unvalidated",
        billing_classification="subscription",
    )
    withheld.total_tokens = 13
    await store.replace(connection, "llm", start, end, end, ZoneInfo("UTC"), native)
    assert not (await reader.coverage(connection, UsageQuery(), start, end)).complete
    await store.replace(
        connection,
        "websocket",
        start,
        end,
        end,
        ZoneInfo("UTC"),
        [withheld],
        dispatches={uuid4(): bytes(32)},
    )
    await store.replace(connection, "llm", start, end, end, ZoneInfo("UTC"), native)
    assert (await reader.coverage(connection, UsageQuery(), start, end)).complete
    own = await reader.fetch_source_breakdown("self", day, day, UsageQuery())
    assert [(p.user_id, p.total.requests) for p in own.people] == [("self", 5)]
    assert len(own.people[0].evidence) == 5
    assert sum(e.requests for e in own.evidence) == 5
    historical = next(e for e in own.evidence if e.identity_source is None)
    assert historical.credential_kind == "personal" and historical.identity_assurance is None
    admin = await reader.fetch_source_breakdown(None, day, day, UsageQuery())
    assert {p.user_id: p.total.requests for p in admin.people} == {
        "self": 5,
        "service": 1,
        provider: 1,
    }
    assert next(p for p in admin.people if p.user_id == provider).credentials[0].id is None
    assert (
        next(p for p in admin.people if p.user_id == "service").evidence[0].credential_kind
        == "managed"
    )
    linked = await reader.fetch_source_breakdown(
        "self", day, day, UsageQuery(identity_source="github-account", identity_mode="linked")
    )
    assert len(linked.evidence) == 2 and linked.people[0].total.requests == 2
    selected = await reader.fetch_source_breakdown(
        "self", day, day, UsageQuery(transport="websocket")
    )
    assert len(selected.evidence) == 1
    event = selected.evidence[0]
    assert event.delivery == "withheld" and event.validation == "rejected"
    assert event.accounting.tokens.reported_sum == 13 and event.accounting.tokens.known_records == 0
    assert (
        event.accounting.cost_usd.known_records
        == event.accounting.usage_cost_usd.known_records
        == 0
    )
    authenticated = await reader.fetch_daily_usage(
        "self", day, day, UsageQuery(identity_assurance="authenticated")
    )
    assert authenticated.days[0].models[0].requests == 2
    assert not (
        await reader.fetch_source_breakdown("self", day, day, UsageQuery(identity_mode="provider"))
    ).people
    await store.failed(connection, "websocket")
    assert (await reader.coverage(connection, UsageQuery(), start, end)).stale
    assert not (await reader.coverage(connection, UsageQuery(transport="http"), start, end)).stale


async def test_inspection_scope_outcomes_and_coverage_are_disjoint_from_usage(reporting):
    reader, connection = reporting
    start = datetime(2026, 11, 2, tzinfo=UTC)
    day, tz = start.date(), ZoneInfo("UTC")
    await connection.execute("UPDATE usage_meta SET inspection_activated_at=$1", start)
    native = UsageRow(
        dimensions=Dimensions(principal_id="self", transport="http", model="chat"),
        requests=Decimal(1),
        total_tokens=10,
        tokens_known=Decimal(1),
        cost_usd=Decimal("0.03"),
        cost_known=Decimal(1),
    )
    for hour in range(24):
        a = start + timedelta(hours=hour)
        b = a + timedelta(hours=1)
        await store.replace(connection, "llm", a, b, b, tz, [native] if hour == 0 else [])
    before = await reader.fetch_source_breakdown(None, day, day, UsageQuery())
    assert before.inspection.rows == [] and before.inspection.coverage.stale
    assert not before.inspection.coverage.complete and before.coverage.complete

    def event(outcome, transport="http", owner="self", **extra):
        return Inspection.model_validate(
            {
                "version": 1,
                "id": uuid4(),
                "occurred_at": start.isoformat(),
                "outcome": outcome,
                "dimensions": {
                    "transport": transport,
                    "destination_kind": "model",
                    "destination_id": "chat",
                    "provider_id": "provider",
                    "binding_id": "binding",
                    "operation_id": "responses",
                    "app_id": "editor",
                    "principal_id": owner,
                    "identity_source": "keycloak-jwt",
                    "identity_assurance": "authenticated",
                    **extra,
                },
            }
        )

    pseudonym = "gh:v1:" + "a" * 64
    github = {"identity_source": "github-account", "identity_assurance": "provider-attributed"}
    events = [
        event("blocked"),
        event("blocked", app_id="other"),
        event("validated"),
        event("failed"),
        event("incomplete"),
        event("interrupted", "sse", identity_mode="linked", **github),
        event("blocked", "websocket", pseudonym, identity_mode="provider", **github),
        event("blocked", owner="other"),
    ]
    for hour in range(24):
        a = start + timedelta(hours=hour)
        b = a + timedelta(hours=1)
        batch = InspectionBatch(events if hour == 0 else [])
        await store.replace_inspections(connection, a, b, b, tz, batch)
    admin = await reader.fetch_source_breakdown(None, day, day, UsageQuery())
    assert admin.model_dump(exclude={"inspection"}) == before.model_dump(exclude={"inspection"})
    assert admin.inspection.coverage.complete and not admin.inspection.coverage.stale
    assert {row.user_id for row in admin.inspection.rows} == {"self", "other", pseudonym}
    assert sum(row.blocked for row in admin.inspection.rows) == 4
    breakdown = await reader.fetch_user_breakdown(day, day, UsageQuery())
    assert [person.user_id for person in breakdown.users] == ["self"]
    daily = await reader.fetch_daily_usage(None, day, day)
    assert daily.days[0].models[0].requests == 1
    assert daily.days[0].models[0].total_tokens == 10
    assert daily.days[0].models[0].cost_usd == 0.03
    assert await reader.fetch_billing(day) == []

    async def scoped(owner="self", **filters):
        return await reader.fetch_source_breakdown(owner, day, day, UsageQuery(**filters))

    own = await scoped()
    assert {row.user_id for row in own.inspection.rows} == {"self"}
    assert sum(row.blocked for row in own.inspection.rows) == 2
    http = await scoped(transport="http", app_id="editor", provider_id="provider")
    (counts,) = http.inspection.rows
    assert counts.blocked == counts.validated == counts.failed == counts.incomplete == 1
    assert counts.interrupted == 0 and not http.people
    linked = await scoped(identity_mode="linked", identity_assurance="provider-attributed")
    (sse,) = linked.inspection.rows
    assert sse.transport == "sse" and sse.interrupted == 1 and not linked.evidence
    blocked = await scoped(pseudonym, transport="websocket")
    assert blocked.inspection.rows[0].blocked == 1 and not blocked.people
    for filters in [
        {"transport": "unknown"},
        {"transport": "websocket"},
        {"identity_mode": "provider"},
        {"destination_id": "other"},
        {"binding_id": "other"},
        {"operation_id": "other"},
        {"credential_id": "another-key"},
        {"server": "search"},
    ]:
        assert not (await scoped(**filters)).inspection.rows
    assert (await scoped(kind="mcp")).inspection is None
    previous = day - timedelta(days=1)
    history = await reader.fetch_source_breakdown(None, previous, previous, UsageQuery())
    assert not history.inspection.coverage.complete and not history.inspection.rows
    await store.failed(connection, "inspection")
    stale = await scoped()
    assert stale.inspection.coverage.stale and stale.inspection.rows == own.inspection.rows
    assert stale.coverage.complete and not stale.coverage.stale


async def test_long_chart_points_keep_totals_and_missing_previous_year(reporting):
    reader, connection = reporting
    start = datetime(2026, 11, 2, tzinfo=UTC)
    row = UsageRow(
        dimensions=Dimensions(principal_id="self", server="search", tool="lookup"),
        requests=Decimal(1),
    )
    await store.replace(
        connection,
        "mcp",
        start,
        start + timedelta(hours=1),
        start + timedelta(hours=1),
        ZoneInfo("UTC"),
        [row],
    )
    result = await reader.fetch_daily_usage(
        "self", date(2020, 1, 1), date(2026, 11, 2), UsageQuery(kind="mcp", compare_year=True)
    )
    assert len(result.days) <= 366
    assert sum(m.requests for d in result.days for m in d.models) == 1
    assert result.previous_year and all(not d.models for d in result.previous_year)
    tool = next(m for d in result.days for m in d.models)
    assert tool.server == "search" and tool.tool == "lookup"
    assert tool.accounting.tokens.state == "unknown"


async def test_partial_historical_day_is_not_measured_zero_for_missing_hours(reporting):
    reader, connection = reporting
    start = datetime(2026, 11, 2, tzinfo=UTC)
    await store.replace(
        connection,
        "llm",
        start,
        start + timedelta(hours=1),
        start + timedelta(hours=1),
        ZoneInfo("UTC"),
        [],
    )
    result = await reader.fetch_daily_usage("self", start.date(), start.date())
    assert not result.coverage.complete and not result.days[0].coverage.complete
    assert not result.days[0].models


async def test_billing_adjusts_once_across_tools_and_users_and_keeps_account_isolation(reporting):
    reader, connection = reporting
    start = datetime(2026, 11, 2, tzinfo=UTC)
    price = Price(
        effective_from=datetime(2026, 11, 1, tzinfo=UTC),
        default=Decimal(5),
        monthly_fee=Decimal(10),
        included_calls=Decimal(2000),
    )
    catalogue = Catalogue(
        accounts=[
            Account(server="docs", billing_account="one-seat", prices=[price]),
            Account(server="other", billing_account="other-seat", prices=[price]),
        ]
    )
    rows = [
        catalogue.apply(
            UsageRow(
                dimensions=Dimensions(server=server, tool=tool, principal_id=person),
                requests=Decimal(calls),
            ),
            start,
        )
        for server, tool, person, calls in [
            ("docs", "resolve", "self", 1500),
            ("docs", "query", "other", 1000),
            ("other", "query", "self", 1000),
        ]
    ]
    await store.replace(
        connection,
        "mcp",
        start,
        start + timedelta(hours=1),
        start + timedelta(hours=1),
        ZoneInfo("UTC"),
        rows,
        catalogue,
    )
    estimates = {row.billing_account: row for row in await reader.fetch_billing(start.date())}
    assert estimates["one-seat"].gross_usage_usd == Decimal("12.5")
    assert estimates["one-seat"].adjusted_estimate_usd == Decimal("12.5")
    assert estimates["other-seat"].adjusted_estimate_usd == Decimal(10)
    assert all(not e.complete for e in estimates.values())


async def test_request_lookup_is_scoped_and_never_queries_pre_activation(reporting):
    reader, _connection = reporting
    from unittest.mock import AsyncMock

    reader.source.collect = AsyncMock(return_value=[])
    await reader.fetch_daily_usage(
        "self",
        date(2026, 10, 30),
        date(2026, 11, 1),
        UsageQuery(request_id="request-1", app_id="editor", identity_mode="linked"),
    )
    calls = reader.source.collect.call_args_list
    assert len(calls) == 1
    assert calls[0].args[0] == datetime(2026, 11, 1, tzinfo=UTC)
    assert calls[0].args[2] == {
        "agentgateway.user": "self",
        "neurwerk.request_id": "request-1",
        "neurwerk.app_id": "editor",
        "neurwerk.identity_mode": "linked",
    }
    day = date(2026, 11, 1)
    result = await reader.fetch_source_breakdown("self", day, day, UsageQuery(request_id="lookup"))
    assert result.inspection is None
