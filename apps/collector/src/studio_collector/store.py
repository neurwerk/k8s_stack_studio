"""Collector-owned PostgreSQL schema and atomic bucket replacement."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import asyncpg

from studio_collector.calendar import midnight
from studio_collector.events import InspectionBatch
from studio_collector.models import Kind, LlmCounters, SourceError, StoreError, UsageRow
from studio_collector.pricing import Catalogue

WRITER_LOCK = 819402561
Source = Literal["llm", "mcp", "websocket", "inspection"]
MEASURES = ("requests", "total_tokens", "tokens_known", "cost_usd", "cost_known")
LLM_COUNTERS = tuple(LlmCounters.model_fields)
TABLES = {
    ("hourly", "llm"): "usage_hourly_llm",
    ("daily", "llm"): "usage_daily_llm",
    ("hourly", "mcp"): "usage_hourly_mcp",
    ("daily", "mcp"): "usage_daily_mcp",
}


async def initialize(connection: asyncpg.Connection, timezone: ZoneInfo) -> None:
    """Initialize only Studio reporting storage, under the collector writer lock."""
    async with connection.transaction():
        await connection.execute("SELECT pg_advisory_xact_lock($1)", WRITER_LOCK)
        await connection.execute("""
            CREATE TABLE IF NOT EXISTS usage_meta (
                singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
                version integer NOT NULL CHECK(version = 1),
                activated_at timestamptz NOT NULL DEFAULT date_trunc('second', now()),
                timezone text NOT NULL
            );
            CREATE TABLE IF NOT EXISTS usage_source_status (
                kind text PRIMARY KEY,
                attempted_at timestamptz NOT NULL,
                succeeded_at timestamptz,
                failed boolean NOT NULL DEFAULT false
            );
            CREATE TABLE IF NOT EXISTS usage_bucket_status (
                kind text NOT NULL,
                bucket_start timestamptz NOT NULL,
                bucket_end timestamptz NOT NULL,
                collected_through timestamptz NOT NULL,
                refreshed_at timestamptz NOT NULL DEFAULT now(),
                pricing jsonb,
                PRIMARY KEY(kind, bucket_start)
            );
            CREATE TABLE IF NOT EXISTS usage_dispatches (
                id uuid PRIMARY KEY,
                fingerprint bytea NOT NULL CHECK(octet_length(fingerprint) = 32)
            );
            CREATE TABLE IF NOT EXISTS usage_inspection_events (
                id uuid PRIMARY KEY,
                fingerprint bytea NOT NULL CHECK(octet_length(fingerprint) = 32)
            );
        """)
        # Each stream has its own progress and failure state even when sharing LLM tables.
        for status in ("usage_source_status", "usage_bucket_status"):
            if not await connection.fetchval(
                "SELECT EXISTS(SELECT FROM pg_constraint WHERE conrelid=$1::text::regclass "
                "AND conname=$2)",
                status,
                f"{status}_stream_check",
            ):
                await connection.execute(
                    f"ALTER TABLE {status} DROP CONSTRAINT IF EXISTS {status}_kind_check, "
                    f"DROP CONSTRAINT IF EXISTS {status}_source_check, "
                    f"ADD CONSTRAINT {status}_stream_check "
                    "CHECK(kind IN ('llm','mcp','websocket','inspection'))"
                )
        await connection.execute(
            "INSERT INTO usage_meta(version, timezone) VALUES(1, $1) ON CONFLICT DO NOTHING",
            timezone.key,
        )
        await connection.execute(
            "ALTER TABLE usage_meta ADD COLUMN IF NOT EXISTS mcp_events_activated_at timestamptz"
        )
        for source in ("websocket", "inspection"):
            await connection.execute(
                f"ALTER TABLE usage_meta ADD COLUMN IF NOT EXISTS {source}_activated_at "
                "timestamptz NOT NULL DEFAULT date_trunc('second', now())"
            )
        await connection.execute(
            "ALTER TABLE usage_source_status ADD COLUMN IF NOT EXISTS completed_through timestamptz"
        )
        await metadata(connection, timezone)
        for table in ("usage_hourly_inspection", "usage_daily_inspection"):
            await connection.execute(f"""
                CREATE TABLE IF NOT EXISTS {table} (
                    bucket_start timestamptz NOT NULL,
                    bucket_end timestamptz NOT NULL CHECK(bucket_end > bucket_start),
                    group_key text NOT NULL CHECK(length(group_key) = 64),
                    dimensions jsonb NOT NULL,
                    outcome text NOT NULL CHECK(outcome IN
                        ('blocked','validated','interrupted','failed','incomplete')),
                    events bigint NOT NULL CHECK(events > 0),
                    PRIMARY KEY(bucket_start, group_key, outcome)
                );
                CREATE INDEX IF NOT EXISTS {table}_principal_id_time
                    ON {table} ((dimensions->>'principal_id'), bucket_start);
            """)
        for (grain, kind), table in TABLES.items():
            pricing = (
                ", rate numeric CHECK(rate >= 0), price_revision text, billing_account text"
                if (grain, kind) == ("hourly", "mcp")
                else ""
            )
            await connection.execute(f"""
                CREATE TABLE IF NOT EXISTS {table} (
                    bucket_start timestamptz NOT NULL,
                    bucket_end timestamptz NOT NULL CHECK(bucket_end > bucket_start),
                    group_key text NOT NULL CHECK(length(group_key) = 64),
                    dimensions jsonb NOT NULL,
                    requests numeric NOT NULL CHECK(requests >= 0),
                    total_tokens bigint NOT NULL CHECK(total_tokens >= 0),
                    tokens_known numeric NOT NULL CHECK(tokens_known BETWEEN 0 AND requests),
                    cost_usd numeric NOT NULL CHECK(cost_usd >= 0),
                    cost_known numeric NOT NULL CHECK(cost_known BETWEEN 0 AND requests),
                    refreshed_at timestamptz NOT NULL DEFAULT now()
                    {pricing},
                    PRIMARY KEY(bucket_start, group_key)
                )
            """)
            if kind == "llm" and not await connection.fetchval(
                "SELECT EXISTS(SELECT FROM pg_attribute WHERE attrelid=$1::text::regclass "
                "AND attname='input_tokens_samples' AND NOT attisdropped)",
                table,
            ):
                fractional = ("ttft_ms", "max_ttft_ms", "generation_ms")
                additions = ", ".join(
                    f"ADD COLUMN IF NOT EXISTS {name} "
                    f"{'numeric' if name in fractional else 'bigint'} "
                    f"CHECK ({name} >= 0), ADD COLUMN IF NOT EXISTS {name}_samples bigint "
                    f"CHECK ({name}_samples BETWEEN 0 AND requests)"
                    for name in LLM_COUNTERS
                )
                await connection.execute(f"ALTER TABLE {table} {additions}")
            fields = ["principal_id", "app_id", "credential_id"]
            fields += ["model"] if kind == "llm" else ["server", "tool"]
            for field in fields:
                await connection.execute(
                    f"CREATE INDEX IF NOT EXISTS {table}_{field}_time "
                    f"ON {table} ((dimensions->>'{field}'), bucket_start)"
                )
        # Approved one-time cutover: sampled MCP estimates cannot become event counts.
        # The existing LLM activation, rows, and source status remain untouched.
        if not await connection.fetchval("SELECT mcp_events_activated_at FROM usage_meta"):
            for table in (TABLES["hourly", "mcp"], TABLES["daily", "mcp"]):
                await connection.execute(f"DELETE FROM {table}")  # noqa: S608 -- fixed tables
                await connection.execute(
                    f"ALTER TABLE {table} ADD CONSTRAINT {table}_integer_requests "
                    "CHECK(requests = trunc(requests))"
                )
            await connection.execute("DELETE FROM usage_bucket_status WHERE kind='mcp'")
            await connection.execute("DELETE FROM usage_source_status WHERE kind='mcp'")
            await connection.execute(
                "UPDATE usage_meta SET mcp_events_activated_at=date_trunc('second', now())"
            )


async def metadata(
    connection: asyncpg.Connection, timezone: ZoneInfo, kind: Source = "llm"
) -> datetime:
    """Check schema/calendar identity; calendar changes require a fresh activation."""
    row = await connection.fetchrow("SELECT * FROM usage_meta WHERE singleton")
    if not row or row["version"] != 1 or row["timezone"] != timezone.key:
        raise StoreError
    if kind in ("websocket", "inspection"):
        return row[f"{kind}_activated_at"]
    return row["mcp_events_activated_at"] if kind == "mcp" else row["activated_at"]


async def pricing_for(
    connection: asyncpg.Connection, start: datetime, catalogue: Catalogue
) -> Catalogue:
    """An already collected bucket keeps its original dated pricing catalogue."""
    saved = await connection.fetchval(
        "SELECT pricing FROM usage_bucket_status WHERE kind='mcp' AND bucket_start=$1", start
    )
    return Catalogue.model_validate_json(saved) if saved else catalogue.at(start)


async def _register_events(
    connection: asyncpg.Connection,
    table: Literal["usage_dispatches", "usage_inspection_events"],
    events: dict[UUID, bytes],
) -> None:
    # Each stream binds its UUIDs across overlapping runs and different time buckets.
    ids, fingerprints = list(events), list(events.values())
    await connection.execute(
        f"INSERT INTO {table} SELECT * FROM unnest($1::uuid[], $2::bytea[]) "  # noqa: S608
        "ON CONFLICT DO NOTHING",
        ids,
        fingerprints,
    )
    if await connection.fetchval(
        "SELECT EXISTS(SELECT FROM unnest($1::uuid[], $2::bytea[]) AS batch(id, fingerprint) "  # noqa: S608
        f"JOIN {table} AS saved USING(id) WHERE saved.fingerprint <> batch.fingerprint)",
        ids,
        fingerprints,
    ):
        raise SourceError


async def replace_inspections(
    connection: asyncpg.Connection,
    start: datetime,
    end: datetime,
    through: datetime,
    timezone: ZoneInfo,
    batch: InspectionBatch,
) -> None:
    """Replace inspection counts, their UUID registrations and coverage atomically."""
    if len(batch.fingerprints) != sum(batch.counts.values()):
        raise SourceError
    day = start.astimezone(timezone).date()
    day_start, day_end = midnight(day, timezone), midnight(day + timedelta(days=1), timezone)
    async with connection.transaction():
        if batch.fingerprints:
            await _register_events(connection, "usage_inspection_events", batch.fingerprints)
        await connection.execute("DELETE FROM usage_hourly_inspection WHERE bucket_start=$1", start)
        for (dimensions, outcome), count in batch.counts.items():
            await connection.execute(
                "INSERT INTO usage_hourly_inspection "
                "(bucket_start,bucket_end,group_key,dimensions,outcome,events) "
                "VALUES ($1,$2,$3,$4,$5,$6)",
                start,
                end,
                dimensions.key,
                dimensions.storage_json(),
                outcome,
                count,
            )
        await connection.execute(
            "DELETE FROM usage_daily_inspection WHERE bucket_start=$1", day_start
        )
        await connection.execute(
            "INSERT INTO usage_daily_inspection "
            "(bucket_start,bucket_end,group_key,dimensions,outcome,events) "
            "SELECT $1,$2,group_key,dimensions,outcome,SUM(events) FROM usage_hourly_inspection "
            "WHERE bucket_start >= $1 AND bucket_start < $2 GROUP BY group_key,dimensions,outcome",
            day_start,
            day_end,
        )
        await _record_success(connection, "inspection", start, end, through)


async def replace(
    connection: asyncpg.Connection,
    source: Source,
    start: datetime,
    end: datetime,
    through: datetime,
    timezone: ZoneInfo,
    rows: list[UsageRow],
    pricing: Catalogue | None = None,
    *,
    dispatches: dict[UUID, bytes] | None = None,
) -> None:
    """Replace one source's bucket and daily rollup without touching other sources."""
    if source == "inspection":
        raise StoreError
    kind: Kind = "mcp" if source == "mcp" else "llm"
    expected = sum(row.requests for row in rows) if source == "websocket" else 0
    if len(dispatches or {}) != expected:
        raise SourceError
    hourly, daily = TABLES["hourly", kind], TABLES["daily", kind]
    partition = ""
    if kind == "llm":
        websocket = source == "websocket"
        if any((row.dimensions.transport == "websocket") != websocket for row in rows):
            raise StoreError
        # NULL includes all pre-transport history and ambiguous native responses.
        partition = (
            " AND dimensions->>'transport' = 'websocket'"
            if websocket
            else " AND dimensions->>'transport' IS DISTINCT FROM 'websocket'"
        )
    day = start.astimezone(timezone).date()
    day_start, day_end = midnight(day, timezone), midnight(day + timedelta(days=1), timezone)
    measures = MEASURES + LLM_COUNTERS if kind == "llm" else MEASURES
    columns = ", ".join(measures)
    sums = ", ".join(f"SUM({name})" for name in MEASURES)
    if kind == "llm":
        for name in LLM_COUNTERS:
            aggregate = "MAX" if name == "max_ttft_ms" else "SUM"
            columns += f", {name}_samples"
            sums += f", {aggregate}({name})"
        sums += "".join(f", SUM({name}_samples)" for name in LLM_COUNTERS)
    async with connection.transaction():
        if dispatches:
            await _register_events(connection, "usage_dispatches", dispatches)
        await connection.execute(f"DELETE FROM {hourly} WHERE bucket_start=$1{partition}", start)  # noqa: S608
        for row in rows:
            values = [
                start,
                end,
                row.dimensions.key,
                row.dimensions.storage_json(),
                *(getattr(row, name) for name in measures),
            ]
            extra = ""
            if kind == "mcp":
                extra = ", rate, price_revision, billing_account"
                values.extend([row.rate, row.price_revision, row.billing_account])
            else:
                values.extend(row.counter_samples.get(name) for name in LLM_COUNTERS)
            parameters = ",".join(f"${i}" for i in range(1, len(values) + 1))
            await connection.execute(
                f"INSERT INTO {hourly} "  # noqa: S608 -- fixed table and column allowlists
                f"(bucket_start,bucket_end,group_key,dimensions,{columns}{extra}) "
                f"VALUES ({parameters})",
                *values,
            )
        await connection.execute(f"DELETE FROM {daily} WHERE bucket_start=$1{partition}", day_start)  # noqa: S608
        await connection.execute(
            f"INSERT INTO {daily} (bucket_start,bucket_end,group_key,dimensions,{columns}) "  # noqa: S608
            f"SELECT $1,$2,group_key,dimensions,{sums} FROM {hourly} "
            f"WHERE bucket_start >= $1 AND bucket_start < $2{partition} "
            "GROUP BY group_key,dimensions",
            day_start,
            day_end,
        )
        await _record_success(connection, source, start, end, through, pricing)


async def _record_success(
    connection: asyncpg.Connection,
    source: Source,
    start: datetime,
    end: datetime,
    through: datetime,
    pricing: Catalogue | None = None,
) -> None:
    """Commit coverage and the monotonic retry watermark with the bucket."""
    await connection.execute(
        """
        INSERT INTO usage_bucket_status
            (kind,bucket_start,bucket_end,collected_through,pricing)
        VALUES($1,$2,$3,$4,$5)
        ON CONFLICT(kind,bucket_start) DO UPDATE SET
            collected_through=excluded.collected_through, refreshed_at=now()
        """,
        source,
        start,
        end,
        through,
        pricing.model_dump_json() if pricing else None,
    )
    await connection.execute(
        """
        INSERT INTO usage_source_status(kind,attempted_at,succeeded_at,completed_through)
        VALUES($1,now(),now(),$2) ON CONFLICT(kind) DO UPDATE SET
            attempted_at=now(),succeeded_at=now(),failed=false,
            completed_through=GREATEST(usage_source_status.completed_through,excluded.completed_through)
        """,
        source,
        through,
    )


async def failed(connection: asyncpg.Connection, kind: Source) -> None:
    """Expose a source failure without changing its last valid data."""
    await connection.execute(
        """
        INSERT INTO usage_source_status(kind,attempted_at,failed) VALUES($1,now(),true)
        ON CONFLICT(kind) DO UPDATE SET attempted_at=now(),failed=true
    """,
        kind,
    )


def decode(row: asyncpg.Record) -> UsageRow:
    """Read the same normalized measures from hourly and daily records."""
    return UsageRow.model_validate(
        {
            "dimensions": json.loads(row["dimensions"]),
            **{name: row[name] for name in MEASURES},
            **{name: row.get(name) for name in LLM_COUNTERS},
            "counter_samples": {
                name: count
                for name in LLM_COUNTERS
                if (count := row.get(f"{name}_samples")) is not None
            },
        }
    )
