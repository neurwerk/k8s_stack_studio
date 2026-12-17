"""Verify the role, data and query boundaries of the operational overview."""

import json
import shutil
import subprocess
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI

from k8s_stack_studio.controllers.monitoring import router
from k8s_stack_studio.lib.auth import StudioAdmissionMiddleware, StudioPrincipal
from k8s_stack_studio.lib.monitoring import Monitoring, _counts, _coverage, _power
from k8s_stack_studio.models.monitoring import MonitoringConfig


def matrix(*rows):
    return httpx.Response(
        200,
        json={
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [{"metric": m, "values": v} for m, v in rows],
            },
        },
    )


async def test_overview_permissions_cache_and_query_boundary(monkeypatch):
    monkeypatch.setattr("time.time", lambda: 1_800_000_000)
    queries = []

    def prometheus(request: httpx.Request):
        queries.append(request)
        if "agentgateway_requests_total" not in request.url.params["query"]:
            return matrix()
        end = int(request.url.params["end"])
        return matrix(
            ({"reason": "Upstream", "status": "403", "route": "private-label"}, [[end, "2"]]),
            ({"reason": "ExtAuth", "status": "401"}, [[end, "1"]]),
            ({"reason": "Overload", "status": "503"}, [[end, "3"]]),
            ({"reason": "ExtProc", "status": "503"}, [[end, "4"]]),
        )

    app = FastAPI()
    app.include_router(router)
    app.add_middleware(StudioAdmissionMiddleware)
    roles: set[str] = set()

    @app.middleware("http")
    async def identity(request, call_next):
        request.scope["user"] = StudioPrincipal("self", frozenset(roles), frozenset(), {})
        return await call_next(request)

    config = MonitoringConfig.model_validate(
        {
            "url": "http://prometheus:9090",
            "electricity": {"currency": "EUR", "price_per_kwh": 0.3},
        }
    )
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(prometheus)) as upstream,
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test") as client,
    ):
        path = "/api/monitoring"
        roles.update({"studio-user", "platform-admin"})
        assert (await client.get(path)).status_code == 404
        app.state.monitoring = Monitoring(upstream, config, "UTC")
        for denied in ({"platform-admin"}, {"studio-user", "gateway-admin", "langfuse-admin"}):
            roles = denied
            assert (await client.get(path)).status_code == 403
        roles = {"studio-user", "platform-admin", "langfuse-admin"}
        for params in ({"window": "30d"}, {"query": "up"}, {"server": "other"}):
            assert (await client.get(path, params=params)).status_code == 422
        assert not queries
        response = await client.get(path, headers={"Authorization": "Bearer example"})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["electricity"]["currency"] == "EUR"
        assert "private-label" not in response.text
        assert response.json()["totals"] == {"requests": 10, "rejected": 4, "errors": 4}
        assert response.json()["samples"][-1]["errors"] == 4
        assert response.json()["samples"][0]["requests"] is None
        count = len(queries)
        assert count > 0
        roles.remove("langfuse-admin")
        assert (await client.get(path)).json()["electricity"] is None
        assert len(queries) == count
        for req in queries:
            assert req.url.host == "prometheus" and req.url.path == "/api/v1/query_range"
            assert "authorization" not in req.headers
            params = req.url.params
            assert int(params["end"]) - int(params["start"]) <= 86400
            if "agentgateway_requests_total" in params["query"]:
                assert 'pod=~"infra-agentgateway-gateway-.+"' in params["query"]
                assert "sum by (status, reason)" in params["query"]

        def unavailable(request):
            return httpx.Response(503, text="private-upstream-information")

        async with httpx.AsyncClient(transport=httpx.MockTransport(unavailable)) as broken:
            app.state.monitoring = Monitoring(broken, config, "UTC")
            failure = await client.get(path)
            assert failure.status_code == 503
            assert "private-upstream-information" not in failure.text


@pytest.mark.parametrize("gap", ["earlier", "current", None])
async def test_observed_utilization_and_meter_coverage(monkeypatch, gap):
    # 00:02:30 in Berlin: the latest reading is between one-minute energy samples.
    end = int(datetime(2026, 1, 1, 23, 2, 30, tzinfo=UTC).timestamp())
    monkeypatch.setattr("time.time", lambda: end)
    config = MonitoringConfig.model_validate(
        {
            "url": "http://prometheus",
            "servers": {
                "metal": {"name": "Host", "kind": "physical", "gpu": True, "power": True},
                "vm": {"name": "Guest", "kind": "vm", "gpu": True, "host": "metal"},
            },
        }
    )

    def prometheus(request: httpx.Request):
        params = request.url.params
        if "DCGM_FI_DEV_GPU_UTIL" in params["query"]:
            labels = {"UUID": "GPU-private", "gpu": "0", "modelName": "Example"}
            if int(params["start"]) == end:
                # The fine-grained report sees a sustained burst between chart points.
                value = (
                    "120"
                    if "count_over_time" in params["query"]
                    else ("25" if ">= bool 95" in params["query"] else "48")
                )
                return matrix(({**labels, "studio_server": "metal"}, [[end, value]]))
            return matrix(
                (
                    {**labels, "studio_server": "metal"},
                    [[end - 120, "0"], [end - 90, "95"], [end - 60, "NaN"], [end, "100"]],
                ),
                ({**labels, "studio_server": "vm"}, [[end, "100"]]),
            )
        if "studio_host_power_watts" in params["query"]:
            values = [] if gap == "current" else [[end, "0"]]
            if int(params["step"]) == 60:
                values = [
                    [end - 150, "600"],
                    [end - 90, "NaN" if gap == "earlier" else "600"],
                    [end - 30, "600"],
                ]
            return matrix(({"studio_server": "metal"}, values))
        return matrix()

    async with httpx.AsyncClient(transport=httpx.MockTransport(prometheus)) as client:
        result = await Monitoring(client, config, "Europe/Berlin").overview("1h")
    assert result.today.isoformat() == "2026-01-02"
    host, guest = result.servers
    assert guest.gpus == [] and guest.watts is None
    assert host.watts == result.samples[-1].watts == (None if gap == "current" else 0)
    assert host.kwh == (None if gap else 0.025)
    (gpu,) = host.gpus
    assert gpu.history[-5:] == [0, 95, None, None, 100]
    assert gpu.average == 48 and gpu.high_percent == 25
    assert "GPU-private" not in result.model_dump_json()


async def test_vm_readings_belong_to_configured_parent_and_keep_missing_values():
    config = MonitoringConfig.model_validate(
        {
            "url": "http://prometheus",
            "servers": {
                "metal": {"name": "Host", "kind": "physical", "node": True},
                "guest": {
                    "name": "Guest",
                    "kind": "vm",
                    "host": "metal",
                    "node": True,
                    "proxmox": True,
                },
                "worker": {"name": "Worker", "kind": "vm", "host": "metal", "node": True},
            },
        }
    )

    def prometheus(request):
        query = request.url.params["query"]
        end = int(request.url.params["end"])
        if "studio_vm_filesystem_" in query:
            labels = {"studio_server": "metal", "studio_vm": "guest"}
            available = "avail_bytes" in query
            return matrix(
                ({**labels, "mountpoint": "/"}, [[end, "0" if available else "100"]]),
                ({**labels, "mountpoint": "/data"}, [[end, "12" if available else "20"]]),
                ({**labels, "mountpoint": "/var"}, [[end, "1"]]),
                ({**labels, "mountpoint": "/var"}, [[end, "2"]]),
                ({**labels, "mountpoint": "/", "studio_server": "other"}, [[end, "8"]]),
            )
        if "studio_vm_cpu_utilization_ratio" in query:
            return matrix(
                ({"studio_server": "metal", "studio_vm": "guest"}, [[end, "0"]]),
                ({"studio_server": "other", "studio_vm": "guest"}, [[end, "71"]]),
            )
        if "avg by (studio_server)" in query and "node_cpu_seconds_total" in query:
            return matrix(
                ({"studio_server": "metal"}, [[end, "25"]]),
                ({"studio_server": "worker"}, [[end, "60"]]),
            )
        return matrix()

    async with httpx.AsyncClient(transport=httpx.MockTransport(prometheus)) as client:
        host, guest, worker = (await Monitoring(client, config, "UTC").overview("1h")).servers
    assert (host.cpu, guest.cpu, worker.cpu) == (25, 0, 60)
    assert guest.memory is None and guest.receive_bytes_per_second is None
    assert [(d.mountpoint, d.available_bytes, d.usable_bytes) for d in guest.filesystems] == [
        ("/", 0, 100),
        ("/data", 12, 20),
    ]
    assert not host.filesystems and not worker.filesystems


async def test_first_gateway_failure_and_sustained_gpu_load(tmp_path):
    """Run the actual PromQL against single-event counters and a sub-bucket burst."""
    promtool = shutil.which("promtool")
    if not promtool:
        pytest.skip("promtool required to evaluate synthetic time series")
    config = MonitoringConfig.model_validate(
        {
            "url": "http://prometheus",
            "servers": {
                "metal": {"name": "Host", "kind": "physical", "gpu": True, "node": True},
                "guest": {
                    "name": "Guest",
                    "kind": "vm",
                    "host": "metal",
                    "node": True,
                    "proxmox": True,
                },
            },
        }
    )
    async with httpx.AsyncClient() as client:
        queries = Monitoring(client, config, "UTC")._queries(range(0, 3601, 1800), 0)
    gateway = (
        'namespace="infra-agentgateway",job="infra-agentgateway/infra-agentgateway-proxy",'
        'pod="infra-agentgateway-gateway-demo"'
    )
    failure = 'status="503",reason="UpstreamFailure"'
    rejection = 'status="403",reason="ExtAuth"'
    device = 'studio_server="metal",gpu="0",UUID="GPU-a"'
    host = 'studio_server="metal",studio_power_average_seconds="300"'
    power = _power('studio_server=~"metal|direct"')
    vm = 'studio_server="metal",studio_vm="guest"'
    machine = 'studio_server="metal"'
    exporter = f'{machine},job="studio-physical-hosts",instance="host:9100"'
    disk = f'{exporter},mountpoint="/",fstype="ext4"'
    guest_disk = f'{vm},mountpoint="/"'
    inputs = [
        {"series": f"node_filesystem_size_bytes{{{disk}}}", "values": "100+0x120"},
        {"series": f"node_filesystem_free_bytes{{{disk}}}", "values": "40+0x120"},
        {"series": f"node_filesystem_avail_bytes{{{disk}}}", "values": "35+0x120"},
        {"series": f"node_filesystem_device_error{{{disk}}}", "values": "0+0x120"},
        {"series": f"studio_vm_filesystem_avail_bytes{{{guest_disk}}}", "values": "8+0x120"},
        {"series": f"up{{{exporter}}}", "values": "_x118 1 0 stale"},
        {"series": f'up{{{machine},job="dcgm",instance="host:9400"}}', "values": "_x118 0 1 1"},
        {"series": f"node_memory_MemTotal_bytes{{{exporter}}}", "values": "1000+0x120"},
        {"series": f"studio_vm_up{{{vm}}}", "values": "_x116 1 0 1 1 1"},
        {"series": f"studio_vm_cpu_utilization_ratio{{{vm}}}", "values": "0.5+0x120"},
        {
            "series": 'node_textfile_mtime_seconds{studio_server="metal",file="proxmox-vms.prom"}',
            "values": "_x116 3480+0x4",
        },
        # A failed boundary plus missed scrapes between graph points.
        {"series": f"up{{{gateway}}}", "values": "1+0x100 0+0x7 1 0 1+0x9"},
        {"series": f"agentgateway_requests_total{{{gateway},{failure}}}", "values": "_x120 1"},
        {"series": f"agentgateway_requests_total{{{gateway},{rejection}}}", "values": "_x119 1 1"},
        {"series": f"DCGM_FI_DEV_GPU_UTIL{{{device}}}", "values": "0+0x30 95+0x29 0+0x59"},
        {
            "series": f'studio_host_power_watts{{{host},studio_power_source="chassis_textfile"}}',
            "values": "245+0x120",
        },
        {"series": 'node_textfile_scrape_error{studio_server="metal"}', "values": "0+0x120"},
        {
            "series": 'node_textfile_mtime_seconds{studio_server="metal",file="/run/chassis.prom"}',
            "values": "_x116 3480+0x3 stale",
        },
        {"series": 'studio_host_power_watts{studio_server="direct"}', "values": "120+0x120"},
    ]

    for direction, factor in (("receive", 1), ("transmit", 2)):
        for nic, rate in (("enp1s0", 8), ("enp1s0.100", 3), ("eth1", 2)):
            inputs.append(
                {
                    "series": f'node_network_{direction}_bytes_total{{{exporter},device="{nic}"}}',
                    "values": f"0+{rate * factor * 30}x120",
                }
            )

    def check(expression, when, *expected):
        return {
            "expr": expression,
            "eval_time": when,
            "exp_samples": [{"labels": f"{{{labels}}}", "value": v} for labels, v in expected],
        }

    direct = ('studio_server="direct"', 120)
    checks = [
        check(queries["host_usable"][0], "59m", (disk, 95)),
        check(
            queries["host_available"][0],
            "59m",
            (f'__name__="node_filesystem_avail_bytes",{disk}', 35),
        ),
        check(
            queries["vm_available"][0],
            "58m",
            (f'__name__="studio_vm_filesystem_avail_bytes",{guest_disk}', 8),
        ),
        check(queries["vm_available"][0], "58m30s"),
        check(queries["vm_available"][0], "59m30s"),
        check(queries["host_receive"][0], "59m", (machine, 10)),
        check(queries["host_transmit"][0], "59m", (machine, 20)),
        check(queries["host_online"][0], "59m", (machine, 1)),
        check(queries["host_online"][0], "59m30s", (machine, 0)),
        check(queries["host_online"][0], "1h"),
        check(queries["vm_cpu"][0], "58m", (vm, 50)),
        check(queries["vm_cpu"][0], "58m30s"),
        check(queries["vm_cpu"][0], "59m30s"),
        check(_counts(300), "1h", (failure, 1), (rejection, 1)),
        check(_coverage(3600), "1h"),
        check(_coverage(300), "1h", ("", 1)),
        check(queries["gpu_high"][0], "1h", (device, 25)),
        check(queries["gpu_average"][0], "1h", (device, 23.75)),
        check(power, "58m", direct, (host, 245)),
        check(power, "59m30s", direct),
        check(power, "1h", direct),
    ]
    path = tmp_path / "monitoring.yml"
    path.write_text(
        json.dumps(
            {
                "tests": [
                    {
                        "interval": "30s",
                        "input_series": inputs,
                        "promql_expr_test": checks,
                    }
                ]
            }
        )
    )
    subprocess.run([promtool, "test", "rules", str(path)], check=True)
