"""Read scoped invocations, dispatches and inspections from stable OpenSearch scrolls."""

from __future__ import annotations

import collections
import hashlib
import json
from collections.abc import Iterable
from contextlib import suppress
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from studio_collector.models import (
    OUTCOME_FIELDS,
    Counter,
    Delivery,
    Dimensions,
    InspectionOutcome,
    LlmCounters,
    ProviderOutcome,
    SourceError,
    UsageEvidence,
    UsageRow,
    Validation,
)


class Invocation(BaseModel):
    """A metadata-only event; arguments and results are never accepted."""

    model_config = ConfigDict(extra="forbid")
    version: int = Field(strict=True, ge=1, le=1)
    id: UUID
    occurred_at: AwareDatetime
    dimensions: Dimensions


class ExtProcEvent(Invocation):
    """A model operation with recorded identity and a stable event reference."""

    @field_validator("occurred_at", mode="before")
    @classmethod
    def utc_timestamp(cls, value: object) -> datetime:
        """Only accept UTC ISO timestamps from extProc."""
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else None
        if stamp is None or stamp.utcoffset() != timedelta(0):
            raise ValueError("Expected a UTC timestamp")  # noqa: TRY003
        return stamp

    @model_validator(mode="after")
    def check_model(self) -> ExtProcEvent:
        """Never attribute an unmarked, ambiguous or MCP event to a model operation."""
        d = self.dimensions
        if not d.identity_source or not d.transport or d.server or d.tool:
            raise ValueError("Missing or inconsistent model attribution")  # noqa: TRY003
        return self

    def fingerprint(self) -> bytes:
        """Bind the UUID to the full normalized event, including its original instant."""
        canonical = json.dumps(self.model_dump(mode="json", exclude_none=True), sort_keys=True)
        return hashlib.sha256(canonical.encode()).digest()


class Inspection(ExtProcEvent):
    """One pre-dispatch block or HTTP/SSE response inspection, never usage."""

    outcome: InspectionOutcome

    @model_validator(mode="after")
    def check_inspection(self) -> Inspection:
        """Only pre-dispatch blocks belong here for WebSocket operations."""
        d = self.dimensions
        route = (d.binding_id, d.operation_id)
        # A denial can precede model selection. Never invent a destination for it.
        if self.outcome != "blocked" or d.destination_id is not None:
            route += (d.destination_id,)
        if d.provider_credential_source != "none" or d.identity_source == "github-account":
            route += (d.provider_id,)
        if d.destination_kind != "model" or not all(value and value.strip() for value in route):
            raise ValueError("Missing model inspection route")  # noqa: TRY003
        if d.transport == "websocket" and self.outcome != "blocked":
            raise ValueError("WebSocket responses belong to dispatch accounting")  # noqa: TRY003
        return self


class InspectionBatch:
    """Count inspections without constructing inference or pricing measures."""

    def __init__(self, events: Iterable[Invocation]) -> None:
        """Aggregate the deduplicated snapshot and retain its separate UUID registry."""
        self.counts = collections.Counter[tuple[Dimensions, InspectionOutcome]]()
        self.fingerprints: dict[UUID, bytes] = {}
        for event in events:
            if not isinstance(event, Inspection) or event.id in self.fingerprints:
                raise SourceError
            self.fingerprints[event.id] = event.fingerprint()
            self.counts[event.dimensions, event.outcome] += 1


class WebSocketDispatch(ExtProcEvent):
    """One dispatched operation, independently of connection or delivery success."""

    provider_outcome: ProviderOutcome
    validation: Validation
    delivery: Delivery
    usage_evidence: UsageEvidence
    input_tokens: Counter | None = None
    output_tokens: Counter | None = None
    cache_read_tokens: Counter | None = None
    cache_write_tokens: Counter | None = None
    total_tokens: Counter | None = None
    duration_ms: Counter | None = None

    @model_validator(mode="after")
    def check_usage(self) -> WebSocketDispatch:
        """Check claims of availability and validation without rewriting raw observations."""
        inputs, outputs, total = self.input_tokens, self.output_tokens, self.total_tokens
        if self.usage_evidence == "unavailable":
            counters = (inputs, outputs, total, self.cache_read_tokens, self.cache_write_tokens)
            if any(value is not None for value in counters):
                raise ValueError("Unavailable usage has token counters")  # noqa: TRY003
        elif self.usage_evidence == "validated":
            # Cache reads and writes are part of input, not additional tokens.
            cached = (self.cache_read_tokens or 0) + (self.cache_write_tokens or 0)
            if inputs is not None and cached > inputs:
                raise ValueError("Cache counts exceed input tokens")  # noqa: TRY003
            minimum = (inputs if inputs is not None else cached) + (outputs or 0)
            if total is not None and (
                total < minimum or (inputs is not None and outputs is not None and total != minimum)
            ):
                raise ValueError("Inconsistent validated token total")  # noqa: TRY003
        return self

    def add_usage(self, row: UsageRow) -> None:
        """Retain observed sums without upgrading unvalidated samples or inferring cost."""
        row.add_counters(
            LlmCounters(
                input_tokens=self.input_tokens,
                output_tokens=self.output_tokens,
                cache_read_tokens=self.cache_read_tokens,
                cache_write_tokens=self.cache_write_tokens,
                duration_ms=self.duration_ms,
            ),
            1,
        )
        if self.total_tokens is not None:
            row.total_tokens += self.total_tokens
            if self.usage_evidence == "validated":
                row.tokens_known += 1


class Hit(BaseModel):
    """One indexed document, potentially a duplicate of an earlier delivery."""

    source: dict[str, object] = Field(alias="_source")
    id: str = Field(alias="_id", min_length=1)
    index: str = Field(alias="_index", min_length=1)


class Total(BaseModel):
    """Reject approximate or truncated hit totals."""

    value: int = Field(ge=0, strict=True)
    relation: Literal["eq"]


class Hits(BaseModel):
    """One page in a snapshot."""

    total: Total
    hits: list[Hit]


class Shards(BaseModel):
    """A partial shard result cannot replace a valid reporting bucket."""

    failed: Literal[0]
    total: int = Field(gt=0, strict=True)


class Cursor(BaseModel):
    """Capture the scroll handle even when validating its documents fails."""

    scroll_id: str = Field(alias="_scroll_id", min_length=1)


class Page(Cursor):
    """A successful, complete OpenSearch page."""

    timed_out: Literal[False]
    shards: Shards = Field(alias="_shards")
    hits: Hits


def _remember(
    hit: Hit,
    envelope: str,
    events: dict[UUID, Invocation],
    documents: set[tuple[str, str]],
    start: datetime,
    end: datetime,
) -> None:
    document = (hit.index, hit.id)
    if document in documents:
        raise SourceError
    documents.add(document)
    raw = hit.source.get(envelope)
    if envelope == "studio_mcp":
        event = Invocation.model_validate(raw)
        if not event.dimensions.server or not event.dimensions.tool:
            raise SourceError
    elif envelope == "studio_inspection":
        event = Inspection.model_validate(raw)
    else:
        event = WebSocketDispatch.model_validate(raw)
        if event.dimensions.transport != "websocket":
            raise SourceError
    if not start <= event.occurred_at < end or event.dimensions.model_fields_set & OUTCOME_FIELDS:
        raise SourceError
    previous = events.setdefault(event.id, event)
    if previous != event:
        raise SourceError


class MissingEventIndexError(SourceError):
    """The daily log index for this reporting hour is no longer available."""

    def __init__(self, day: date) -> None:
        """Retain only a requested day, never the upstream error payload."""
        super().__init__()
        self.day = day


class EventSource:
    """Count each captured operation once, scoped to its producer and envelope."""

    def __init__(
        self, client: httpx.AsyncClient, url: str, kind: Literal["mcp", "websocket", "inspection"]
    ) -> None:
        """Use a scoped, TLS-verifying, read-only search client."""
        self.client = client
        self.url = url.rstrip("/")
        self.namespace, self.envelope = {
            "mcp": ("infra-agentgateway", "studio_mcp"),
            "websocket": ("monitor-agentgateway-extproc", "studio_websocket"),
            "inspection": ("monitor-agentgateway-extproc", "studio_inspection"),
        }[kind]

    async def collect(
        self, start: datetime, end: datetime
    ) -> tuple[list[UsageRow], dict[UUID, bytes]] | InspectionBatch:
        """Read a half-open event interval from a stable snapshot, then aggregate."""
        events = await self._snapshot(start, end)
        if self.envelope == "studio_inspection":
            return InspectionBatch(events.values())
        return self.aggregate(events.values())

    async def _open_scroll(
        self, start: datetime, end: datetime, body: dict[str, object]
    ) -> httpx.Response:
        # A wildcard alone still succeeds after older indices have been archived.
        # Require the bucket's UTC days in the same search, including late arrivals
        # from other indices without counting the exclusive end as another day.
        first = start.astimezone(UTC).date()
        last = (end.astimezone(UTC) - timedelta(microseconds=1)).date()
        days = (first + timedelta(days=i) for i in range((last - first).days + 1))
        indices = {f"fluent-bit-{day:%Y.%m.%d}": day for day in days}
        response = await self.client.post(
            f"{self.url}/{','.join(indices)},fluent-bit-*/_search",
            params={
                "scroll": "2m",
                "allow_partial_search_results": "false",
                "allow_no_indices": "false",
                "ignore_unavailable": "false",
            },
            json=body,
        )
        if response.status_code == 404:
            match response.json():
                case {"error": {"type": "index_not_found_exception", "index": str(index)}}:
                    if index in indices:
                        raise MissingEventIndexError(indices[index])
        return response

    async def _snapshot(self, start: datetime, end: datetime) -> dict[UUID, Invocation]:
        body: dict[str, object] = {
            "size": 1000,
            "sort": ["_doc"],
            "_source": [self.envelope],
            "track_total_hits": True,
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"kubernetes.namespace_name.keyword": self.namespace}},
                        {"exists": {"field": f"{self.envelope}.id"}},
                        {
                            "range": {
                                f"{self.envelope}.occurred_at": {
                                    "gte": start.isoformat(),
                                    "lt": end.isoformat(),
                                }
                            }
                        },
                    ]
                }
            },
        }
        scroll_id = None
        events: dict[UUID, Invocation] = {}
        documents: set[tuple[str, str]] = set()
        fetched = 0
        total = None
        try:
            response = await self._open_scroll(start, end, body)
            for _ in range(1000):
                response.raise_for_status()
                payload = response.json()
                scroll_id = Cursor.model_validate(payload).scroll_id
                page = Page.model_validate(payload)
                if total is None:
                    total = page.hits.total.value
                if page.hits.total.value != total:
                    raise SourceError
                fetched += len(page.hits.hits)
                if fetched > total:
                    raise SourceError
                for hit in page.hits.hits:
                    _remember(hit, self.envelope, events, documents, start, end)
                if fetched == total:
                    return events
                if not page.hits.hits:
                    raise SourceError
                response = await self.client.post(
                    f"{self.url}/_search/scroll", json={"scroll": "2m", "scroll_id": scroll_id}
                )
            raise SourceError
        except (httpx.HTTPError, ValueError) as error:
            raise SourceError from error
        finally:
            if scroll_id:
                # The bounded scroll expires even if releasing it fails.
                with suppress(httpx.HTTPError):
                    await self.client.request(
                        "DELETE", f"{self.url}/_search/scroll", json={"scroll_id": [scroll_id]}
                    )

    @staticmethod
    def aggregate(events: Iterable[Invocation]) -> tuple[list[UsageRow], dict[UUID, bytes]]:
        """Keep dispatch fingerprints separate from the reporting dimensions."""
        rows: dict[Dimensions, UsageRow] = {}
        dispatches: dict[UUID, bytes] = {}
        for event in events:
            if isinstance(event, Inspection):
                raise SourceError
            dimensions = event.dimensions
            if isinstance(event, WebSocketDispatch):
                dispatches[event.id] = event.fingerprint()
                dimensions = dimensions.model_copy(update=event.model_dump(include=OUTCOME_FIELDS))
            row = rows.setdefault(dimensions, UsageRow(dimensions=dimensions))
            row.requests += Decimal(1)
            if isinstance(event, WebSocketDispatch):
                event.add_usage(row)
        return list(rows.values()), dispatches
