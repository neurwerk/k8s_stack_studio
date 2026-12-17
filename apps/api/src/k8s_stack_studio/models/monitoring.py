"""Client inventory and the bounded, label-free Studio monitoring response."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal, Self

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, model_validator

Window = Literal["1h", "24h", "7d"]
ServerId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]


class MonitoringQuery(BaseModel):
    """Only the time preset is browser-selectable."""

    model_config = ConfigDict(extra="forbid")
    window: Window = "24h"


class Server(BaseModel):
    """One client-assigned identity shared by its exporter targets."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["physical", "vm"]
    host: ServerId | None = None
    node: bool = False
    proxmox: bool = False
    gpu: bool = False
    power: bool = False


class Tariff(BaseModel):
    """Price of one kWh in the client's local currency."""

    model_config = ConfigDict(extra="forbid")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    price_per_kwh: float = Field(ge=0, allow_inf_nan=False)


class InvalidMonitoringConfigError(ValueError):
    """The endpoint or machine hierarchy is invalid."""

    def __init__(self) -> None:
        """Do not surface credentials from a bad origin."""
        super().__init__("Expected a credential-free URL and physical hosts for VMs and meters")


class MonitoringConfig(BaseModel):
    """One internal Prometheus origin and optional client-managed hardware."""

    model_config = ConfigDict(extra="forbid")
    url: AnyHttpUrl
    servers: dict[ServerId, Server] = Field(default_factory=dict, max_length=64)
    electricity: Tariff | None = None

    @model_validator(mode="after")
    def validate_inventory(self) -> Self:
        """Only physical machines can own meters or parent other machines."""
        if self.url.username or self.url.password or self.url.query or self.url.fragment:
            raise InvalidMonitoringConfigError
        for server in self.servers.values():
            if server.proxmox and (not server.host or not server.node):
                raise InvalidMonitoringConfigError
            if server.kind == "vm" and server.power:
                raise InvalidMonitoringConfigError
            if server.host is not None:
                parent = self.servers.get(server.host)
                if server.kind != "vm" or parent is None or parent.kind != "physical":
                    raise InvalidMonitoringConfigError
        return self


class Traffic(BaseModel):
    """Counts for a window or per-second rates for a sample."""

    requests: float | None = None
    rejected: float | None = None
    errors: float | None = None


class Sample(Traffic):
    """Rates per second, instantaneous gauges and percentages at one UTC timestamp."""

    time: int
    streams: float | None = None
    analyses: float | None = None
    queued: float | None = None
    cpu: float | None = None
    memory: float | None = None
    watts: float | None = None


class GPU(BaseModel):
    """One inventory GPU, including gaps in its utilization history."""

    index: int
    model: str | None
    history: list[float | None]
    average: float | None
    high_percent: float | None
    partial: bool


class Filesystem(BaseModel):
    """Space available to applications, excluding reserved blocks."""

    mountpoint: str
    available_bytes: int
    usable_bytes: int


class ServerReadings(Server):
    """Per-host gauges and estimated energy since local midnight."""

    id: str
    online: bool | None
    receive_bytes_per_second: float | None
    transmit_bytes_per_second: float | None
    read_bytes_per_second: float | None
    write_bytes_per_second: float | None
    filesystems: list[Filesystem]
    cpu: float | None
    memory: float | None
    gpus: list[GPU]
    watts: float | None
    power_average_seconds: int | None
    kwh: float | None


class Overview(BaseModel):
    """Operational metrics only; API spend uses the existing authorized usage API."""

    today: date
    partial: bool = False
    traffic_complete: bool
    totals: Traffic
    current: Traffic
    samples: list[Sample]
    servers: list[ServerReadings]
    electricity: Tariff | None = None
