"""Bounded, owner-checked reads of LLM and MCP activity from Langfuse v4."""

from __future__ import annotations

import hmac
import json
import re
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from pydantic import AwareDatetime, BaseModel, Field, StrictStr
from studio_collector.models import is_platform_subject

from k8s_stack_studio.models.gateway_metadata import (
    IDENTITY_FIELDS,
    GatewayFilters,
    GatewayMetadata,
)
from k8s_stack_studio.models.usage import UsageAccounting

ActivityType = Literal["all", "llm", "mcp"]
ObservationType = Literal["GENERATION", "TOOL"]


class LangfuseReadError(Exception):
    """An upstream read or ownership validation failed."""


class InvalidActivityCursorError(Exception):
    """A continuation does not belong to this caller and exact browsing window."""


class Observation(BaseModel):
    """Typed Langfuse observation; metadata stays inside the API process."""

    id: StrictStr
    user_id: StrictStr = Field(alias="userId")
    type: ObservationType
    start_time: AwareDatetime = Field(alias="startTime")
    end_time: AwareDatetime | None = Field(default=None, alias="endTime")
    session_id: str | None = Field(default=None, alias="sessionId")
    name: str | None = None
    model: str | None = None
    level: str | None = None
    status_message: str | None = Field(default=None, alias="statusMessage")
    input: str | None = None
    output: str | None = None
    input_usage: int | None = Field(default=None, alias="inputUsage", ge=0)
    output_usage: int | None = Field(default=None, alias="outputUsage", ge=0)
    total_usage: int | None = Field(default=None, alias="totalUsage", ge=0)
    total_cost: float | None = Field(default=None, alias="totalCost", ge=0, allow_inf_nan=False)
    metadata: dict[str, Any] = Field(default_factory=dict)


class Exchange(BaseModel):
    """A model request and response."""

    id: str
    user_id: str = Field(alias="userId")
    type: Literal["GENERATION"] = "GENERATION"
    start_time: AwareDatetime = Field(alias="startTime")
    duration_ms: int | None = Field(default=None, alias="durationMs")
    session_id: str | None = Field(default=None, alias="sessionId")
    name: str | None = None
    model: str | None = None
    level: str | None = None
    input: str | None = None
    output: str | None = None
    tokens: int | None = None
    cost_usd: float | None = Field(default=None, alias="costUsd")
    metadata: dict[str, Any] = Field(default_factory=dict)
    gateway: GatewayMetadata = Field(default_factory=GatewayMetadata)
    accounting: UsageAccounting = Field(default_factory=UsageAccounting)


class ToolCall(BaseModel):
    """Only the recorded MCP fields needed for a person's activity view."""

    id: str
    user_id: str = Field(alias="userId")
    type: Literal["TOOL"] = "TOOL"
    start_time: AwareDatetime = Field(alias="startTime")
    duration_ms: int | None = Field(default=None, alias="durationMs")
    session_id: str | None = Field(default=None, alias="sessionId")
    server: str | None = None
    tool: str
    parameters: str | None = None
    result: str | None = None
    status: str | None = None
    tokens: int | None = None
    cost_usd: float | None = Field(default=None, alias="costUsd")
    metadata: dict[str, Any] = Field(default_factory=dict)
    gateway: GatewayMetadata = Field(default_factory=GatewayMetadata)
    accounting: UsageAccounting = Field(default_factory=UsageAccounting)


Activity = Exchange | ToolCall


class ActivityPage(BaseModel):
    """One bounded page; explicit dates freeze the browsing window."""

    items: list[Activity]
    cursor: str | None = None
    start: AwareDatetime
    end: AwareDatetime


_SECRET_KEY = re.compile(
    r"(?:^|[._-])(?:authorization|cookie|password|secret|credential|apikey|api[._-]?key|"
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|jwt[._-]sub)(?:$|[._-])",
    re.IGNORECASE,
)
_BEARER = re.compile(r"\bBearer\s+\S+", re.IGNORECASE)
_URL_USERINFO = re.compile(r"([a-z][a-z0-9+.-]*://)[^/@\s]+:[^/@\s]+@", re.IGNORECASE)
_SECRET_PARAM = re.compile(
    r"([?&](?:token|access_token|api_key|key|secret|password)=)[^&#\s]+", re.IGNORECASE
)
_VISIBLE_METADATA = frozenset(
    {
        "requested_model",
        "attributes.gen_ai.request.model",
        "attributes.gen_ai.response.model",
        "attributes.gen_ai.provider.name",
        "attributes.gen_ai.operation.name",
        "attributes.http.method",
        "attributes.http.status",
        "attributes.langfuse.session.id",
        "resourceAttributes.service.name",
        "mcp.server",
        "mcp.tool",
        "attributes.mcp.target",
        "attributes.gen_ai.tool.name",
    }
)


def _redact_text(value: str) -> str:
    """Mask credentials in recorded text before returning it to a browser."""
    value = _URL_USERINFO.sub(r"\1******@", value)
    value = _SECRET_PARAM.sub(r"\1******", value)
    return _BEARER.sub("Bearer ******", value)


def _safe_metadata(value: object, key: str = "") -> object:
    """Keep recorded context while withholding credentials before it reaches the browser."""
    if _SECRET_KEY.search(key):
        return "******"
    if isinstance(value, dict):
        return {str(name): _safe_metadata(part, str(name)) for name, part in value.items()}
    if isinstance(value, list):
        return [_safe_metadata(part) for part in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value


class _PageMetadata(BaseModel):
    """The native Langfuse continuation is opaque and size bounded."""

    cursor: StrictStr | None = Field(default=None, min_length=1, max_length=4096)


class _Page(BaseModel):
    """Langfuse observation page with native continuation."""

    data: list[Observation]
    meta: _PageMetadata = Field(default_factory=_PageMetadata)


def _recorded_content(value: str | None, metadata: dict[str, Any], prefix: str) -> str | None:
    """Prefer direct I/O; v4 MCP traces can store flattened I/O only in metadata."""
    if value:
        return _redact_text(value)
    fields = {
        key.removeprefix(prefix): content
        for key, content in metadata.items()
        if key.startswith(prefix) and key != f"{prefix}isError"
    }
    return json.dumps(fields, ensure_ascii=False) if fields else None


def _activity(row: Observation, *, search: bool) -> Activity | None:
    duration_ms = (
        max(0, round((row.end_time - row.start_time).total_seconds() * 1000))
        if row.end_time is not None
        else None
    )
    tokens = row.total_usage
    if tokens is None and (row.input_usage is not None or row.output_usage is not None):
        tokens = (row.input_usage or 0) + (row.output_usage or 0)
    gateway = GatewayMetadata.from_metadata(row.metadata, row.user_id)
    accounting = UsageAccounting()
    accounting.tokens.add(
        tokens or 0,
        1,
        known=gateway.token_usage_known is True
        and (
            row.total_usage is not None
            or (row.input_usage is not None and row.output_usage is not None)
        ),
    )
    accounting.cost_usd.add(
        row.total_cost or 0.0, 1, known=gateway.cost_known is True and row.total_cost is not None
    )
    # Only genuinely unmarked history can lack evidence. A partial or malformed marker,
    # including a credential without its identity, must not fall through as historical.
    marked = any(
        f"neurwerk.{name}" in row.metadata or f"attributes.neurwerk.{name}" in row.metadata
        for name in IDENTITY_FIELDS
    )
    if not is_platform_subject(row.user_id) or (
        marked and gateway.identity_assurance != "authenticated"
    ):
        if search:
            return None  # Even a match would reveal something about the withheld content.
        summary = {
            "id": row.id,
            "userId": row.user_id,
            "startTime": row.start_time,
            "durationMs": duration_ms,
            "tokens": tokens,
            "costUsd": row.total_cost,
            "accounting": accounting,
            "gateway": GatewayMetadata(
                identity_source=gateway.identity_source,
                identity_assurance=gateway.identity_assurance,
                identity_mode=gateway.identity_mode,
            ),
        }
        if row.type == "GENERATION":
            return Exchange.model_validate(summary)
        return ToolCall.model_validate({**summary, "tool": "MCP tool"})

    metadata = {
        name: _safe_metadata(value, name)
        for name, value in row.metadata.items()
        if name in _VISIBLE_METADATA
        and isinstance(value, (str, bool, int, float))
        and (not isinstance(value, str) or len(value) <= 256)
    }
    recorded_session = row.session_id or row.metadata.get("attributes.langfuse.session.id")
    session_id = (
        recorded_session if isinstance(recorded_session, str) and recorded_session else None
    )
    if row.type == "GENERATION":
        recorded = row.model_dump(by_alias=True)
        recorded["input"] = _redact_text(row.input) if row.input else row.input
        recorded["output"] = _redact_text(row.output) if row.output else row.output
        recorded["durationMs"] = duration_ms
        recorded["sessionId"] = session_id
        recorded["tokens"] = tokens
        recorded["costUsd"] = row.total_cost
        recorded["metadata"] = metadata
        recorded["gateway"] = gateway
        recorded["accounting"] = accounting
        response_model = row.metadata.get("attributes.gen_ai.response.model")
        if isinstance(response_model, str) and response_model:
            recorded["model"] = response_model
        return Exchange.model_validate(recorded)
    content_metadata = {
        name: _safe_metadata(value, name)
        for name, value in row.metadata.items()
        if name.startswith("attributes.langfuse.observation.input.")
        or name.startswith("attributes.langfuse.observation.output.")
    }
    tool = metadata.get("mcp.tool") or metadata.get("attributes.gen_ai.tool.name") or row.name
    server = metadata.get("mcp.server") or metadata.get("attributes.mcp.target")
    error = row.metadata.get("attributes.langfuse.observation.output.isError")
    status = (
        "Error"
        if error is True or error == "true"
        else "Completed"
        if error is False or error == "false"
        else row.status_message or (row.level if row.level not in (None, "DEFAULT") else None)
    )
    return ToolCall(
        id=row.id,
        userId=row.user_id,
        startTime=row.start_time,
        durationMs=duration_ms,
        sessionId=session_id,
        server=server if isinstance(server, str) else None,
        tool=tool if isinstance(tool, str) else "MCP tool",
        parameters=_recorded_content(
            row.input,
            content_metadata,
            "attributes.langfuse.observation.input.",
        ),
        result=_recorded_content(
            row.output,
            content_metadata,
            "attributes.langfuse.observation.output.",
        ),
        status=_redact_text(status) if status else status,
        tokens=tokens,
        costUsd=row.total_cost,
        metadata=metadata,
        gateway=gateway,
        accounting=accounting,
    )


class LangfuseClient:
    """Never allow browser-provided filters or identities into upstream queries."""

    def __init__(
        self, base_url: str, public_key: str, secret_key: str, client: httpx.AsyncClient
    ) -> None:
        """Keep project credentials exclusively inside the API process."""
        self._url = f"{base_url.rstrip('/')}/api/public/v2/observations"
        self._auth = httpx.BasicAuth(public_key, secret_key)
        self._cursor_key = secret_key.encode()
        self._client = client

    def _cursor_signature(
        self,
        cursor: str,
        user_id: str,
        start: datetime,
        end: datetime,
        types: list[str],
        filters: GatewayFilters,
    ) -> str:
        """Bind native continuation to its verified owner and unchanged query."""
        context = json.dumps(
            [
                "studio-activity-v1",
                cursor,
                user_id,
                start.isoformat(),
                end.isoformat(),
                types,
                filters.attributes(),
            ],
            sort_keys=True,
        )
        return hmac.digest(self._cursor_key, context.encode(), "sha256").hex()

    async def _page(
        self,
        user_id: str,
        start: datetime,
        end: datetime,
        types: list[str],
        column: str | None,
        query: str,
        filters: GatewayFilters,
        cursor: str | None = None,
    ) -> _Page:
        """Create *all* upstream conditions on the server, including the owner."""
        params: dict[str, str | int] = {
            "fields": "core,basic,io,model,metadata,usage",
            "limit": 10,
        }
        if cursor:
            params["cursor"] = cursor
        attributes = filters.attributes()
        if column is None and len(types) == 1 and not attributes:
            params.update(
                userId=user_id,
                type=types[0],
                fromStartTime=start.isoformat(),
                toStartTime=end.isoformat(),
            )
        else:
            # An advanced filter overrides ALL first-class filters.
            conditions: list[dict[str, Any]] = [
                {"type": "string", "column": "userId", "operator": "=", "value": user_id},
                {"type": "stringOptions", "column": "type", "operator": "any of", "value": types},
                {
                    "type": "datetime",
                    "column": "startTime",
                    "operator": ">=",
                    "value": start.isoformat(),
                },
                {
                    "type": "datetime",
                    "column": "startTime",
                    "operator": "<",
                    "value": end.isoformat(),
                },
            ]
            conditions.extend(
                {
                    "type": "stringObject",
                    "column": "metadata",
                    "key": key,
                    "operator": "=",
                    "value": value,
                }
                for key, value in attributes.items()
            )
            if column is not None:
                if column == "metadata":
                    conditions.append(
                        {
                            "type": "stringObject",
                            "column": "metadata",
                            "key": "attributes.langfuse.observation.input.query",
                            "operator": "matches",
                            "value": query,
                        }
                    )
                else:
                    conditions.append(
                        {"type": "string", "column": column, "operator": "matches", "value": query}
                    )
            params["filter"] = json.dumps(conditions)
        try:
            response = await self._client.get(
                self._url, params=params, auth=self._auth, timeout=10.0
            )
            response.raise_for_status()
            page = _Page.model_validate(response.json())
        except (httpx.HTTPError, ValueError) as exc:
            raise LangfuseReadError from exc
        if len(page.data) > 10 or (cursor and page.meta.cursor == cursor):
            raise LangfuseReadError
        for row in page.data:
            if (
                not row.id
                or row.user_id != user_id
                or row.type not in types
                or not start <= row.start_time.astimezone(UTC) < end
                or any(row.metadata.get(key) != value for key, value in attributes.items())
            ):
                raise LangfuseReadError
        return page

    async def recent(
        self,
        user_id: str,
        start: datetime,
        end: datetime,
        query: str | None,
        activity_type: ActivityType = "all",
        filters: GatewayFilters | None = None,
        cursor: str | None = None,
    ) -> ActivityPage:
        """Page browsing with native cursors; text search stays bounded to ten results."""
        types = {"all": ["GENERATION", "TOOL"], "llm": ["GENERATION"], "mcp": ["TOOL"]}[
            activity_type
        ]
        filters = filters or GatewayFilters()
        upstream_cursor = None
        if cursor:
            upstream_cursor, separator, signature = cursor.rpartition(".")
            expected = self._cursor_signature(upstream_cursor, user_id, start, end, types, filters)
            if (
                query
                or not separator
                or not upstream_cursor
                or not hmac.compare_digest(signature, expected)
            ):
                raise InvalidActivityCursorError
        next_cursor = None
        if not query:
            page = await self._page(user_id, start, end, types, None, "", filters, upstream_cursor)
            rows = page.data
            if page.meta.cursor:
                signature = self._cursor_signature(
                    page.meta.cursor, user_id, start, end, types, filters
                )
                next_cursor = f"{page.meta.cursor}.{signature}"
        else:
            # Langfuse combines filters with AND. Search each content field separately.
            rows = []
            for column in ("input", "output", "metadata"):
                if column == "metadata" and activity_type == "llm":
                    continue
                search_types = ["TOOL"] if column == "metadata" else types
                page = await self._page(user_id, start, end, search_types, column, query, filters)
                rows.extend(page.data)
            rows = list({row.id: row for row in rows}.values())
        return ActivityPage(
            items=[
                item
                for row in sorted(rows, key=lambda item: item.start_time, reverse=True)
                if (item := _activity(row, search=bool(query))) is not None
            ][:10],
            cursor=next_cursor,
            start=start,
            end=end,
        )
