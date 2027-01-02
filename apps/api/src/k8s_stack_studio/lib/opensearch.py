"""OpenSearch HTTP client — read-only log search for the Studio logs viewer.

Authenticates with the dedicated ``studio-logs-read`` internal user (basic auth,
provisioned by the monitor-opensearch init Job). TLS is verified against the
configured CA cert or the system trust store. Verification can be disabled only
for an explicitly configured loopback development endpoint.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, get_args

import httpx
from pydantic import ValidationError

from k8s_stack_studio.config.settings import Settings
from k8s_stack_studio.models.logs import FailureType, GrantDenial, LogLevel

_logger = logging.getLogger(__name__)

# Default index pattern — Fluent-Bit ships all pod logs here.
DEFAULT_INDEX = "fluent-bit-*"
KNOWN_LOG_LEVELS = [level for level in get_args(LogLevel) if level != "UNKNOWN"]


def _grant_audit(hit: dict[str, Any]) -> dict[str, Any]:
    """Require the collector's trusted producer for the reported denial stage."""
    src = hit.get("_source", {})
    k8s = src.get("kubernetes") or {}
    if (
        src.get("log") != "grant_denial"
        or not str(hit.get("_index", "")).startswith("fluent-bit-")
        or "studio_mcp" in src
        or "studio_websocket" in src
    ):
        return {}
    try:
        audit = GrantDenial.model_validate(src.get("grant_denial"))
    except ValidationError:
        return {}
    if audit.stage == "route_authorization":
        namespace, container, prefix = "infra-agentgateway", "agentgateway", "gateway"
    else:
        namespace, container, prefix = "monitor-agentgateway-extproc", "extproc", "deployment"
    if (
        k8s.get("namespace_name") != namespace
        or k8s.get("container_name") != container
        or not str(k8s.get("pod_name", "")).startswith(f"{namespace}-{prefix}-")
    ):
        return {}
    return {"grant_denial": audit.model_dump(exclude_none=True)}


class OpenSearchClient:
    """Wraps read-only OpenSearch search calls.

    Uses the shared ``httpx.AsyncClient`` for connection pooling when provided
    (via ``get_opensearch`` dependency), falling back to an ad-hoc client
    created per-request when no shared client is injected.
    """

    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """Store connection settings and the optional shared HTTP client."""
        self._base = settings.opensearch_url.rstrip("/")
        self._auth = (settings.opensearch_user, settings.opensearch_password)
        self._client = client
        self._verify = settings.opensearch_tls_verify

    @staticmethod
    def build_search_body(
        q: str | None = None,
        namespace: str | None = None,
        pod: str | None = None,
        size: int = 100,
        offset: int = 0,
        index: str = DEFAULT_INDEX,
        start: datetime | None = None,
        end: datetime | None = None,
        level: LogLevel | None = None,
        failure_type: FailureType | None = None,
    ) -> dict[str, Any]:
        """Build the OpenSearch ``_search`` request body.

        - ``q`` becomes a query_string query against the ``log`` field.
        - ``namespace``/``pod`` become exact-match filters on the Fluent-Bit
          kubernetes metadata fields.
        - Results are sorted by ``@timestamp`` descending (newest first).
        """
        must: list[dict[str, Any]] = []
        filters: list[dict[str, Any]] = []

        if q:
            must.append({"query_string": {"query": q, "default_field": "log"}})
        if namespace:
            filters.append({"term": {"kubernetes.namespace_name.keyword": namespace}})
        if pod:
            filters.append({"term": {"kubernetes.pod_name.keyword": pod}})
        if level == "UNKNOWN":
            filters.append(
                {"bool": {"must_not": [{"terms": {"stack_log.level.keyword": KNOWN_LOG_LEVELS}}]}}
            )
        elif level:
            filters.append({"term": {"stack_log.level.keyword": level}})
        if failure_type:
            filters.append({"term": {"stack_log.failure_type.keyword": failure_type}})
        if start is not None and end is not None:
            filters.append(
                {
                    "range": {
                        "@timestamp": {
                            "gte": start.astimezone(UTC).isoformat(),
                            "lte": end.astimezone(UTC).isoformat(),
                        }
                    }
                }
            )

        bool_query: dict[str, Any] = {"must": must or [{"match_all": {}}]}
        if filters:
            bool_query["filter"] = filters

        body = {
            "size": size,
            "sort": [{"@timestamp": {"order": "desc"}}],
            "query": {"bool": bool_query},
            "track_total_hits": True,
        }
        if offset:
            body["from"] = offset
        return body

    async def search_logs(
        self,
        q: str | None = None,
        namespace: str | None = None,
        pod: str | None = None,
        size: int = 100,
        offset: int = 0,
        index: str = DEFAULT_INDEX,
        start: datetime | None = None,
        end: datetime | None = None,
        level: LogLevel | None = None,
        failure_type: FailureType | None = None,
    ) -> dict[str, Any]:
        """Search logs and return ``{"total": int, "hits": [LogEntry...]}``.

        Raises ``httpx.HTTPError`` on connection/HTTP failures — the controller
        maps this to a 502.
        """
        body = self.build_search_body(
            q=q,
            namespace=namespace,
            pod=pod,
            size=size,
            offset=offset,
            start=start,
            end=end,
            level=level,
            failure_type=failure_type,
        )
        url = f"{self._base}/{index}/_search"

        if self._client is not None:
            # TLS verified by the shared client (C1); pass basic auth per-request.
            resp = await self._client.post(
                url,
                json=body,
                auth=self._auth,
                timeout=httpx.Timeout(15.0),
            )
        else:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(15.0),
                verify=self._verify,
                auth=self._auth,
                trust_env=False,
            ) as client:
                resp = await client.post(url, json=body)
        resp.raise_for_status()
        data = resp.json()

        hits = []
        for hit in data.get("hits", {}).get("hits", []):
            src = hit.get("_source", {})
            k8s = src.get("kubernetes", {}) or {}
            classification = src.get("stack_log")
            if not isinstance(classification, dict):
                classification = {}
            stored_level = classification.get("level")
            stored_type = classification.get("failure_type")
            hits.append(
                {
                    "timestamp": src.get("@timestamp", ""),
                    "log": src.get("log", ""),
                    "namespace": k8s.get("namespace_name", ""),
                    "pod": k8s.get("pod_name", ""),
                    "container": k8s.get("container_name", ""),
                    "index": hit.get("_index", ""),
                    "level": stored_level if stored_level in get_args(LogLevel) else "UNKNOWN",
                    "failure_type": stored_type if stored_type in get_args(FailureType) else None,
                    **_grant_audit(hit),
                }
            )

        total = data.get("hits", {}).get("total", {})
        return {"total": total.get("value", 0), "hits": hits}
