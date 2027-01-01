"""Read metadata-only MCP invocations and WebSocket dispatches from OpenSearch."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from contextlib import suppress
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

import httpx
from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from studio_collector.models import Dimensions, LlmCounters, SourceError, UsageRow


def _event_integer(value: object) -> int:
    # Fluent Bit Lua can serialize integers as doubles. Never round or coerce strings.
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value < 2**53
        or int(value) != value
    ):
        raise ValueError("Invalid event integer")  # noqa: TRY003
    return int(value)


EventCounter = Annotated[int, BeforeValidator(_event_integer)]


class Invocation(BaseModel):
    """A gateway-generated event; arguments and results are never accepted."""

    model_config = ConfigDict(extra="forbid")
    version: Annotated[Literal[1], BeforeValidator(_event_integer)]
    id: UUID
    occurred_at: AwareDatetime
    dimensions: Dimensions


class WebSocketDispatch(Invocation):
    """One create written to the provider, even if delivery was interrupted."""

    provider_outcome: Literal["completed", "incomplete", "failed", "unknown"]
    validation: Literal["accepted", "rejected", "unknown"]
    delivery: Literal["written", "partial", "withheld", "unknown"]
    usage_evidence: Literal["validated", "unavailable"]
    duration_ms: EventCounter
    input_tokens: EventCounter | None = None
    output_tokens: EventCounter | None = None
    total_tokens: EventCounter | None = None
    cache_read_tokens: EventCounter | None = None
    cache_write_tokens: EventCounter | None = None
    reasoning_tokens: EventCounter | None = None

    @field_validator("id", mode="before")
    @classmethod
    def dispatch_id(cls, value: object) -> UUID:
        """Require the canonical UUID4 generated for this create."""
        uid = UUID(value) if isinstance(value, str) else None
        if uid is None or uid.version != 4 or str(uid) != value:
            raise ValueError("Invalid dispatch ID")  # noqa: TRY003
        return uid

    @field_validator("occurred_at", mode="before")
    @classmethod
    def utc_timestamp(cls, value: object) -> datetime:
        """Only accept UTC ISO timestamps from extProc."""
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else None
        if stamp is None or stamp.utcoffset() != timedelta(0):
            raise ValueError("Expected a UTC timestamp")  # noqa: TRY003
        return stamp

    @field_validator("dimensions")
    @classmethod
    def attribution(cls, dimensions: Dimensions) -> Dimensions:
        """Require the model route and caller, without inventing optional credentials."""
        optional = {"credential_id", "credential_kind", "app_id"}
        required = Dimensions.model_fields.keys() - optional - {"server", "tool"}
        supplied = dimensions.model_fields_set
        if (
            dimensions.transport != "websocket"
            or dimensions.operation_id not in {"create", "response.create"}
            or not required <= supplied <= required | optional
            or ("credential_id" in supplied) != ("credential_kind" in supplied)
            or any(not (getattr(dimensions, name) or "").strip() for name in supplied)
        ):
            raise ValueError("Invalid model dispatch attribution")  # noqa: TRY003
        return dimensions

    @model_validator(mode="after")
    def check_usage(self) -> WebSocketDispatch:
        """Validate reported counts without deriving missing counters or totals."""
        fields = {name for name in self.model_fields_set if name.endswith("_tokens")}
        if (self.usage_evidence == "validated") != bool(fields) or any(
            getattr(self, name) is None for name in fields
        ):
            raise ValueError("Inconsistent token evidence")  # noqa: TRY003
        inputs, outputs, total = self.input_tokens, self.output_tokens, self.total_tokens
        # Cache reads and writes can overlap; each is a subset of input.
        cached = max(self.cache_read_tokens or 0, self.cache_write_tokens or 0)
        reasoning = self.reasoning_tokens or 0
        if (inputs is not None and cached > inputs) or (
            outputs is not None and reasoning > outputs
        ):
            raise ValueError("Token subset exceeds its parent")  # noqa: TRY003
        minimum = (inputs if inputs is not None else cached) + (
            outputs if outputs is not None else reasoning
        )
        if total is not None and (
            total < minimum or (inputs is not None and outputs is not None and total != minimum)
        ):
            raise ValueError("Inconsistent validated token total")  # noqa: TRY003
        return self

    def fingerprint(self) -> bytes:
        """Bind the UUID to the entire normalized event, including its original instant."""
        canonical = json.dumps(self.model_dump(mode="json", exclude_none=True), sort_keys=True)
        return hashlib.sha256(canonical.encode()).digest()

    def add_usage(self, row: UsageRow) -> None:
        """Count known usage even when a terminal response could not be delivered."""
        success = (
            self.provider_outcome == "completed"
            and self.validation == "accepted"
            and self.delivery == "written"
        )
        row.add_counters(
            LlmCounters(
                input_tokens=self.input_tokens,
                output_tokens=self.output_tokens,
                cache_read_tokens=self.cache_read_tokens,
                cache_write_tokens=self.cache_write_tokens,
                reasoning_tokens=self.reasoning_tokens,
                duration_ms=self.duration_ms,
                errors=int(not success),
            ),
            1,
        )
        if self.total_tokens is not None:
            row.total_tokens += self.total_tokens
            row.tokens_known += 1
        if self.dimensions.billing_classification == "subscription":
            row.cost_known += 1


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
    successful: int = Field(ge=0, strict=True)


class Cursor(BaseModel):
    """Capture the scroll handle even when validating its documents fails."""

    scroll_id: str = Field(alias="_scroll_id", min_length=1)


class Page(Cursor):
    """A successful, complete OpenSearch page."""

    timed_out: Literal[False]
    terminated_early: Literal[False] = False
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
    if hit.source.keys() != {envelope}:
        raise SourceError
    if envelope == "studio_mcp":
        event = Invocation.model_validate(hit.source[envelope])
        if not event.dimensions.server or not event.dimensions.tool:
            raise SourceError
    else:
        event = WebSocketDispatch.model_validate(hit.source[envelope])
    if not start <= event.occurred_at < end:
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
        self, client: httpx.AsyncClient, url: str, kind: Literal["mcp", "websocket"]
    ) -> None:
        """Use a scoped, TLS-verifying, read-only search client."""
        self.client = client
        self.url = url.rstrip("/")
        self.envelope = f"studio_{kind}"
        self.producer_filters = (
            [{"term": {"kubernetes.namespace_name.keyword": "infra-agentgateway"}}]
            if kind == "mcp"
            else [
                {"term": {"kubernetes.namespace_name.keyword": "monitor-agentgateway-extproc"}},
                {"term": {"kubernetes.container_name.keyword": "extproc"}},
                {
                    "prefix": {
                        "kubernetes.pod_name.keyword": "monitor-agentgateway-extproc-deployment-"
                    }
                },
            ]
        )

    async def _open_scroll(
        self, start: datetime, end: datetime, body: dict[str, object]
    ) -> httpx.Response:
        # Require the bucket's UTC days; a wildcard alone still succeeds after expiry.
        # Include the wildcard for late arrivals indexed on other days.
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

    async def collect(
        self, start: datetime, end: datetime
    ) -> tuple[list[UsageRow], dict[UUID, bytes]]:
        """Read a half-open event interval from a stable snapshot, then aggregate."""
        body: dict[str, object] = {
            "size": 1000,
            "sort": ["_doc"],
            "_source": [self.envelope],
            "track_total_hits": True,
            "query": {
                "bool": {
                    "filter": [
                        *self.producer_filters,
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
                if page.hits.total.value != total or page.shards.successful != page.shards.total:
                    raise SourceError
                fetched += len(page.hits.hits)
                if fetched > total:
                    raise SourceError
                for hit in page.hits.hits:
                    _remember(hit, self.envelope, events, documents, start, end)
                if fetched == total:
                    return self.aggregate(events.values())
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
        """Keep dispatch fingerprints out of the reporting dimensions."""
        rows: dict[Dimensions, UsageRow] = {}
        dispatches: dict[UUID, bytes] = {}
        for event in events:
            row = rows.setdefault(event.dimensions, UsageRow(dimensions=event.dimensions))
            row.requests += 1
            if isinstance(event, WebSocketDispatch):
                dispatches[event.id] = event.fingerprint()
                event.add_usage(row)
        return list(rows.values()), dispatches
