"""Collector-owned log classification and search vocabulary."""

import re
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

LogLevel = Literal["TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "FATAL", "UNKNOWN"]
FailureType = Literal[
    "timeout",
    "connection_error",
    "upstream_error",
    "processing_error",
    "background_error",
    "upload_error",
    "document_error",
    "stream_error",
    "application_error",
]

type _Identifier = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
]


class GrantDenial(BaseModel):
    """Verified admission metadata for a rejected invocation, separate from usage."""

    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    principal_id: str
    credential_id: str | None = None
    credential_kind: Literal["personal", "managed"] | None = None
    entry_mode: Literal["api", "forward_proxy"]
    binding_id: _Identifier
    provider_id: _Identifier | None = None
    destination_kind: Literal["model", "mcp"]
    destination_id: str = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_./:-]+$")
    operation_id: _Identifier
    protocol_profile: _Identifier
    policy_revision: _Identifier
    transport: Literal["http", "websocket"]
    decision: Literal["permission_denied"]
    stage: Literal["request_admission", "route_authorization"]

    @field_validator("principal_id", "credential_id")
    @classmethod
    def bounded_identity(cls, value: str) -> str:
        """Only accept bounded opaque identifiers."""
        if (
            not value
            or value != value.strip()
            or not value.isprintable()
            or len(value.encode()) > 256
        ):
            raise ValueError("Invalid audit identity")  # noqa: TRY003
        return value

    @model_validator(mode="after")
    def complete_context(self) -> Self:
        """Ignore partial key tuples or inconsistent destination metadata."""
        if (self.credential_kind is None) != (self.credential_id is None):
            raise ValueError("Incomplete credential identity")  # noqa: TRY003
        if self.stage == "route_authorization" and (
            self.destination_kind != "mcp"
            or len(self.destination_id) > 48
            or not all(
                re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", label)
                for label in self.destination_id.split(".")
            )
            or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", self.request_id)
            or not re.fullmatch(r"[a-f0-9]{64}", self.policy_revision)
        ):
            raise ValueError("Invalid MCP route denial")  # noqa: TRY003
        if self.destination_kind == "mcp" and (
            self.provider_id is not None
            or self.binding_id != f"mcp-{self.destination_id}"
            or self.transport != "http"
            or self.entry_mode != "api"
            or self.protocol_profile != "mcp-streamable-http-v1"
            or self.operation_id != "exchange"
        ):
            raise ValueError("Inconsistent MCP audit")  # noqa: TRY003
        return self
