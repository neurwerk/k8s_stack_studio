"""Read fixed, aggregated time series. Never proxy user-supplied PromQL or labels."""

from __future__ import annotations

import asyncio
import math
import re
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field

from k8s_stack_studio.models.monitoring import (
    GPU,
    Filesystem,
    MonitoringConfig,
    Overview,
    Sample,
    ServerReadings,
    Traffic,
    Window,
)

# Only the caller-facing gateway. The provider gateway sees a second leg of MCP requests.
_PODS = 'namespace="infra-agentgateway",pod=~"infra-agentgateway-gateway-.+"'
_GATEWAY = f'{_PODS},job="infra-agentgateway/infra-agentgateway-proxy"'
_REQUESTS = f"agentgateway_requests_total{{{_GATEWAY}}}"
_NODES = 'namespace="monitor-kube-prometheus-stack",job="node-exporter"'
_EXT = 'namespace="monitor-agentgateway-extproc",job="monitor-agentgateway-extproc-service"'
_PII = 'namespace="monitor-pii-engine",job="monitor-pii-engine-service"'


def _healthy(selector: str) -> str:
    return (
        f"and on() (min(up{{{selector}}}) == 1) "
        f"and on() (time() - min(timestamp(up{{{selector}}})) < 90)"
    )


def _sum_gauge(metric: str, selector: str) -> str:
    gauge = f"{metric}{{{selector}}}"
    return f"sum({gauge}) {_healthy(selector)} and on() (count({gauge}) == count(up{{{selector}}}))"


_GAUGES = {
    "streams": _sum_gauge("extproc_active_streams", _EXT),
    "analyses": _sum_gauge("pii_engine_analyses_in_flight", _PII),
    "queued": _sum_gauge("pii_engine_queue_depth", _PII),
    "cpu": (
        f'100 * (1 - avg(rate(node_cpu_seconds_total{{{_NODES},mode="idle"}}[5m]))) '
        f"{_healthy(_NODES)}"
    ),
    "memory": (
        f"100 * (1 - sum(node_memory_MemAvailable_bytes{{{_NODES}}})"
        f" / sum(node_memory_MemTotal_bytes{{{_NODES}}})) {_healthy(_NODES)}"
    ),
}
_RANGES: dict[Window, tuple[int, int]] = {
    "1h": (3600, 30),
    "24h": (86400, 300),
    "7d": (604800, 1800),
}
_POLICY = {
    "JwtAuth",
    "Oidc",
    "BasicAuth",
    "APIKeyAuth",
    "ExtAuth",
    "Authorization",
    "ExtProc",
    "Guardrail",
    "RateLimit",
}


class _Series(BaseModel):
    metric: dict[str, str]
    values: list[tuple[int, float]] = Field(max_length=1600)

    def readings(self) -> dict[int, float]:
        return {t: v for t, v in self.values if math.isfinite(v) and v >= 0}


class _Matrix(BaseModel):
    result_type: Literal["matrix"] = Field(alias="resultType")
    result: list[_Series] = Field(max_length=512)


class _Response(BaseModel):
    status: Literal["success"]
    data: _Matrix


class MonitoringUnavailableError(Exception):
    """The monitoring backend failed to provide a usable response."""


def _counts(seconds: int) -> str:
    """Include a new series' first event only with evidence of a zero baseline.

    Gateway counters are lazy. A healthy earlier scrape without that series, or
    a pod created inside the window, establishes that baseline. Otherwise use
    Prometheus' observed, reset-aware increase and leave absent data absent.
    """
    period = f"{seconds}s"
    counter = f"{_REQUESTS}[{period}]"
    # Lazy series persist once emitted. More successful scrapes than samples
    # also proves a zero baseline when the boundary scrape itself failed.
    counter_present = f"count_over_time({counter})"
    baseline = (
        f"({counter_present} < on(pod,job,instance) group_left "
        f"sum_over_time(up{{{_GATEWAY}}}[{period}]))"
    )
    created = (
        f"(up{{{_GATEWAY}}} offset {period} == 1) or on(pod) "
        f"(max_over_time(kube_pod_created{{{_PODS}}}[{period}]) >= time() - {seconds})"
    )
    return (
        "sum by (status, reason) ("
        f"((last_over_time({counter}) unless {_REQUESTS} offset {period}) "
        f"and (resets({counter}) == 0) "
        f"and ({baseline} or ({counter_present} and on(pod) ({created})))) "
        f"or increase({counter}))"
    )


def _coverage(seconds: int) -> str:
    """Check each raw failure and every 30-second slot, independently of chart resolution."""
    up = f"up{{{_GATEWAY}}}"
    return (
        f"(min(min_over_time({up}[{seconds}s])) == 1) and on() "
        f"(count_over_time((time() - min(timestamp({up})) < 45)[{seconds}s:30s]) "
        f"== {seconds // 30})"
    )


def _traffic(series: list[_Series], samples: Mapping[int, Traffic]) -> None:
    """Count each response once; a provider's 4xx isn't a gateway policy rejection."""
    for row in series:
        status = row.metric.get("status", "")
        reason = row.metric.get("reason", "")
        rejected = reason == "Overload" or (reason in _POLICY and status.startswith("4"))
        failed = status.startswith("5") and not rejected
        for timestamp, value in row.readings().items():
            point = samples.get(timestamp)
            if point is None:
                continue
            point.requests = (point.requests or 0) + value
            point.rejected = (point.rejected or 0) + (value if rejected else 0)
            point.errors = (point.errors or 0) + (value if failed else 0)


def _gpu(series: _Series, times: range, stats: dict[tuple[str, str, str], float]) -> GPU:
    readings = {t: v for t, v in series.readings().items() if v <= 100}
    history = [readings.get(t) for t in times]
    device = (series.metric["studio_server"], series.metric["UUID"])
    coverage = stats.get(("gpu_count", *device), 0)
    return GPU(
        index=int(series.metric["gpu"]),
        model=series.metric.get("modelName"),
        history=history,
        average=stats.get(("gpu_average", *device)),
        high_percent=stats.get(("gpu_high", *device)),
        partial=coverage < (times[-1] - times[0]) // 30,
    )


def _energy(watts: dict[int, float], midnight: int, end: int) -> float | None:
    """Integrate one-minute intervals; never charge through a gap in today's readings."""
    total = 0.0
    for start in range(midnight, end, 60):
        if start not in watts:
            return None
        total += watts[start] * min(60, end - start)
    return total / 3_600_000 if watts else None


def _power(selector: str) -> str:
    """A fresh scrape alone cannot detect a stopped textfile producer."""
    meter = f"studio_host_power_watts{{{selector}}}"
    direct = f'studio_host_power_watts{{{selector},studio_power_source=""}}'
    chassis = f'studio_host_power_watts{{{selector},studio_power_source="chassis_textfile"}}'
    mtime = f'node_textfile_mtime_seconds{{{selector},file=~"(.*/)?chassis[.]prom"}}'
    return (
        "max by (studio_server, studio_power_average_seconds) ("
        f"({direct} or ({chassis} "
        f"and on(studio_server,job,instance) (time() - {mtime} >= 0 < 90) "
        f"and on(studio_server,job,instance) (node_textfile_scrape_error{{{selector}}} == 0))) "
        f"and (time() - timestamp({meter}) < 90)) "
        f"and on(studio_server) (count by (studio_server) ({meter}) == 1)"
    )


_IO = {
    "receive": ("network_receive_bytes_total", "network_receive_bytes_total"),
    "transmit": ("network_transmit_bytes_total", "network_transmit_bytes_total"),
    "read": ("disk_read_bytes_total", "disk_read_bytes_total"),
    "write": ("disk_written_bytes_total", "disk_write_bytes_total"),
}
_MOUNTS = "/|/(boot|home|var|srv|data|opt)|/mnt/[a-zA-Z0-9_-]+"


def _vm_queries(guests: list[str]) -> dict[str, str]:
    selector = 'studio_vm=~"' + "|".join(guests) + '"'
    mtime = 'node_textfile_mtime_seconds{file=~"(.*/)?proxmox-vms[.]prom"}'
    fresh = (
        f"and on(studio_server,job,instance) (time() - {mtime} >= 0 < 90) "
        "and on(studio_server,job,instance) (node_textfile_scrape_error == 0)"
    )
    up = f"studio_vm_up{{{selector}}}"
    running = f"and on(studio_server,studio_vm,job,instance) ({up} == 1) {fresh}"
    queries = {
        "vm_online": f"{up} {fresh}",
        "vm_available": f"studio_vm_filesystem_avail_bytes{{{selector}}} {running}",
        "vm_usable": f"studio_vm_filesystem_size_bytes{{{selector}}} {running}",
        "vm_cpu": f"100 * studio_vm_cpu_utilization_ratio{{{selector}}} {running}",
        "vm_memory": (
            f"100 * studio_vm_memory_used_bytes{{{selector}}} / "
            f"(studio_vm_memory_total_bytes{{{selector}}} > 0) {running}"
        ),
    }
    for key, (_, metric) in _IO.items():
        queries[f"vm_{key}"] = f"rate(studio_vm_{metric}{{{selector}}}[5m]) {running}"
    return queries


def _node_queries(nodes: list[str]) -> dict[str, str]:
    selector = 'studio_server=~"' + "|".join(nodes) + '"'
    target = f'up{{{selector},job=~"node-exporter|studio-physical-hosts"}}'
    disks = f'{selector},mountpoint=~"{_MOUNTS}",fstype=~"ext[234]|xfs|btrfs|zfs"'
    available = f"node_filesystem_avail_bytes{{{disks}}}"
    valid = (
        f"and (time() - timestamp({available}) < 90) "
        f"and (node_filesystem_device_error{{{disks}}} == 0)"
    )
    fresh = (
        "and on(studio_server) (time() - max by (studio_server) "
        f"(timestamp(node_memory_MemTotal_bytes{{{selector}}})) < 90)"
    )
    queries = {
        "host_available": f"{available} {valid}",
        "host_usable": (
            f"(node_filesystem_size_bytes{{{disks}}} - node_filesystem_free_bytes{{{disks}}}"
            f" + {available}) {valid}"
        ),
        "host_online": (
            f"min by (studio_server) ({target} and (time() - timestamp({target}) < 90))"
        ),
        "host_cpu": (
            "100 * (1 - avg by (studio_server) "
            f'(rate(node_cpu_seconds_total{{{selector},mode="idle"}}[5m]))) {fresh}'
        ),
        "host_memory": (
            f"100 * (1 - max by (studio_server) (node_memory_MemAvailable_bytes{{{selector}}})"
            f" / max by (studio_server) (node_memory_MemTotal_bytes{{{selector}}})) {fresh}"
        ),
    }
    for key, (metric, _) in _IO.items():
        # Avoid counting virtual bridges, guest taps and disk partitions again.
        devices = (
            "en[^.]+|eth[0-9]+|wl[^.]+"
            if metric.startswith("network")
            else ("[sv]d[a-z]+|xvd[a-z]+|nvme[0-9]+n[0-9]+|mmcblk[0-9]+")
        )
        queries[f"host_{key}"] = (
            f'sum by (studio_server) (rate(node_{metric}{{{selector},device=~"{devices}"}}[5m]))'
            f" {fresh}"
        )
    return queries


def _machine_id(config: MonitoringConfig, source: str, row: _Series) -> str | None:
    parent = row.metric.get("studio_server", "")
    identity = row.metric.get("studio_vm", "") if source == "vm" else parent
    owner = config.servers.get(identity)
    if not owner or not owner.node or owner.proxmox != (source == "vm"):
        return None
    if owner.proxmox and owner.host != parent:
        return None
    return identity


def _filesystems(
    config: MonitoringConfig, results: dict[str, list[_Series]], end: int
) -> dict[str, list[Filesystem]]:
    volumes: dict[tuple[str, str], dict[str, list[float]]] = {}
    for source in ("host", "vm"):
        for field in ("available", "usable"):
            for row in results.get(f"{source}_{field}", []):
                identity = _machine_id(config, source, row)
                mount = row.metric.get("mountpoint", "")
                value = row.readings().get(end)
                if identity and value is not None and re.fullmatch(_MOUNTS, mount):
                    pair = volumes.setdefault((identity, mount), {})
                    pair.setdefault(field, []).append(value)
    disks: dict[str, list[Filesystem]] = {}
    for (identity, mount), pair in sorted(volumes.items()):
        # Ambiguous mountpoints and incomplete readings must not be summed.
        match pair:
            case {"available": [available], "usable": [usable]} if (
                available <= usable and usable > 0
            ):
                disks.setdefault(identity, []).append(
                    Filesystem(
                        mountpoint=mount, available_bytes=int(available), usable_bytes=int(usable)
                    )
                )
    return disks


def _machine_readings(
    config: MonitoringConfig, results: dict[str, list[_Series]], end: int
) -> dict[tuple[str, str], float]:
    readings = {}
    for source in ("host", "vm"):
        for field in ("online", "cpu", "memory", *_IO):
            for row in results.get(f"{source}_{field}", []):
                if not (identity := _machine_id(config, source, row)):
                    continue
                if (value := row.readings().get(end)) is not None:
                    readings[field, identity] = value
    return readings


def _servers(
    config: MonitoringConfig,
    results: dict[str, list[_Series]],
    times: range,
    midnight: int,
    samples: Mapping[int, Sample],
) -> list[ServerReadings]:
    readings = _machine_readings(config, results, times[-1])
    disks = _filesystems(config, results, times[-1])
    gauges = {
        (key, row.metric.get("studio_server")): row.readings()
        for key in ("watts", "power")
        for row in results.get(key, [])
    }
    averages = {
        row.metric["studio_server"]: int(seconds)
        for row in results.get("power", [])
        if (seconds := row.metric.get("studio_power_average_seconds", "")).isdecimal()
        and len(seconds) <= 5
    }
    meters = [gauges.get(("power", key), {}) for key, s in config.servers.items() if s.power]
    if meters:
        for timestamp, sample in samples.items():
            if all(timestamp in readings for readings in meters):
                sample.watts = sum(readings[timestamp] for readings in meters)
    stats = {
        (key, row.metric["studio_server"], row.metric["UUID"]): value
        for key in ("gpu_average", "gpu_high", "gpu_count")
        for row in results.get(key, [])
        if (value := row.readings().get(times[-1])) is not None
    }
    # A passthrough GPU can be exported on both the hypervisor and the guest.
    # Prefer the configured physical owner and report each device UUID just once.
    devices: dict[str, _Series] = {}
    for row in results.get("gpu", []):
        owner = config.servers.get(row.metric.get("studio_server", ""))
        uuid = row.metric.get("UUID")
        if owner and owner.gpu and uuid and (uuid not in devices or owner.kind == "physical"):
            devices[uuid] = row
    servers = []
    for key, server in config.servers.items():
        watts = gauges.get(("watts", key), {}) if server.power else {}
        gpus = [
            _gpu(row, times, stats)
            for row in devices.values()
            if row.metric["studio_server"] == key
        ]
        current = gauges.get(("power", key), {}).get(times[-1]) if server.power else None
        online = readings.get(("online", key))
        servers.append(
            ServerReadings(
                **server.model_dump(),
                id=key,
                online=bool(online) if online is not None else None,
                cpu=readings.get(("cpu", key)),
                memory=readings.get(("memory", key)),
                receive_bytes_per_second=readings.get(("receive", key)),
                transmit_bytes_per_second=readings.get(("transmit", key)),
                read_bytes_per_second=readings.get(("read", key)),
                write_bytes_per_second=readings.get(("write", key)),
                filesystems=disks.get(key, []),
                gpus=sorted(gpus, key=lambda g: g.index),
                watts=current,
                power_average_seconds=averages.get(key),
                kwh=_energy(watts, midnight, times[-1]) if current is not None else None,
            )
        )
    return servers


class Monitoring:
    """Coalesce concurrent refreshes; cache at most one snapshot per preset."""

    def __init__(self, client: httpx.AsyncClient, config: MonitoringConfig, timezone: str) -> None:
        """Bind the monitoring client to the deployment's private endpoint."""
        self.client = client
        self.config = config
        self.timezone = ZoneInfo(timezone)
        self.cache: dict[Window, Overview] = {}
        self.locks = {key: asyncio.Lock() for key in _RANGES}

    async def _query(self, expression: str, times: range) -> list[_Series]:
        response = await self.client.get(
            f"{str(self.config.url).rstrip('/')}/api/v1/query_range",
            params={
                "query": expression,
                "start": times[0],
                "end": times[-1],
                "step": times.step,
                "limit": 513,
                "timeout": "5s",
            },
            timeout=7,
        )
        response.raise_for_status()
        return _Response.model_validate_json(response.content).data.result

    def _queries(self, times: range, midnight: int) -> dict[str, tuple[str, range]]:
        end = times[-1]
        now = range(end, end + 1, 30)
        queries = {name: (expr, times) for name, expr in _GAUGES.items()}
        queries["totals"] = (_counts(end - times[0]), now)
        queries["coverage"] = (_coverage(end - times[0]), now)
        for key, period in (("traffic", times), ("current", now)):
            if key == "current" and times.step <= 300:
                continue
            seconds = max(period.step, 300)
            queries[key] = (
                f"{_counts(seconds)} / {seconds} {_healthy(_GATEWAY)}",
                period,
            )
        # IDs are validated DNS labels from deployment settings, never request parameters.
        servers = self.config.servers
        if nodes := [key for key, s in servers.items() if s.node and not s.proxmox]:
            queries.update({key: (expr, now) for key, expr in _node_queries(nodes).items()})
        if guests := [key for key, s in servers.items() if s.proxmox]:
            queries.update({key: (expr, now) for key, expr in _vm_queries(guests).items()})
        if gpus := [key for key, s in servers.items() if s.gpu]:
            selector = 'studio_server=~"' + "|".join(gpus) + '"'
            device = f'DCGM_FI_DEV_GPU_UTIL{{{selector},gpu=~"[0-9]{{1,3}}",UUID=~"GPU-.+"}}'
            utilization = (
                "max by (studio_server, gpu, UUID, modelName) "
                f"(({device} >= 0 <= 100) and (time() - timestamp({device}) < 45))"
            )
            # Keep the sparkline small, but measure load at scrape resolution even over 7d.
            span = f"[{end - times[0]}s:30s]"
            queries["gpu"] = (utilization, times)
            queries["gpu_average"] = (f"avg_over_time(({utilization}){span})", now)
            queries["gpu_high"] = (f"100 * avg_over_time(({utilization} >= bool 95){span})", now)
            queries["gpu_count"] = (f"count_over_time(({utilization}){span})", now)
        if meters := [key for key, s in servers.items() if s.power]:
            selector = 'studio_server=~"' + "|".join(meters) + '"'
            power = _power(selector)
            queries["watts"] = (power, range(midnight, end + 1, 60))
            queries["power"] = (power, times)
        return queries

    async def overview(self, window: Window) -> Overview:
        """Collect fixed-size reports, retaining unavailable points as gaps."""
        async with self.locks[window]:
            end = int(time.time()) // 30 * 30
            cached = self.cache.get(window)
            if cached and cached.samples[-1].time == end:
                return cached
            duration, step = _RANGES[window]
            times = range(end - duration, end + 1, step)
            local = datetime.fromtimestamp(end, self.timezone)
            midnight = int(local.replace(hour=0, minute=0, second=0).timestamp())
            queries = self._queries(times, midnight)
            try:
                async with asyncio.timeout(9):
                    rows = await asyncio.gather(
                        *(self._query(*q) for q in queries.values()), return_exceptions=True
                    )
                if all(isinstance(row, BaseException) for row in rows):
                    raise MonitoringUnavailableError
                results = {
                    key: row if isinstance(row, list) else []
                    for key, row in zip(queries, rows, strict=True)
                }
                snapshot = self._snapshot(results, times, midnight)
                snapshot.partial = any(isinstance(row, BaseException) for row in rows)
            except (TimeoutError, ValueError, KeyError) as exc:
                raise MonitoringUnavailableError from exc
            self.cache[window] = snapshot
            return snapshot

    def _snapshot(self, results: dict[str, list[_Series]], times: range, midnight: int) -> Overview:
        samples = {t: Sample(time=t) for t in times}
        totals = Traffic()
        _traffic(results["totals"], {times[-1]: totals})
        _traffic(results["traffic"], samples)
        current = Traffic()
        _traffic(results.get("current", results["traffic"]), {times[-1]: current})
        for name in _GAUGES:
            for row in results[name]:
                for t, value in row.readings().items():
                    if t in samples:
                        setattr(samples[t], name, value)
        servers = _servers(self.config, results, times, midnight, samples)
        return Overview(
            today=datetime.fromtimestamp(times[-1], self.timezone).date(),
            totals=totals,
            traffic_complete=bool(results["coverage"]),
            current=current,
            samples=list(samples.values()),
            servers=servers,
        )
