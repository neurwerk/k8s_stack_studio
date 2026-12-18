"""Fixed, bounded presentation dimensions; never an arbitrary upstream filter."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, model_validator
from studio_collector.models import (
    Dimensions,
    Identifier,
    IdentityAssurance,
    IdentityMode,
    IdentitySource,
    Transport,
)

MetadataValue = Annotated[Identifier, Field(pattern=r"^[^\s\x00-\x1f\x7f]+$")]
IDENTITY_FIELDS = (
    "identity_source",
    "identity_assurance",
    "identity_mode",
    "credential_id",
    "credential_kind",
)
BillingClassification = Literal[
    "global_api", "override_api", "subscription", "self_hosted", "unknown"
]


class GatewayFilters(BaseModel):
    """Exact matches on approved normalized metadata, with no caller-selected owner."""

    model_config = ConfigDict(extra="forbid")

    entry_mode: Literal["api", "forward_proxy"] | None = None
    destination_kind: Literal["model", "mcp", "application"] | None = None
    destination_id: MetadataValue | None = None
    provider_id: MetadataValue | None = None
    binding_id: MetadataValue | None = None
    protocol_profile: MetadataValue | None = None
    operation_id: MetadataValue | None = None
    provider_credential_source: Literal["global", "override", "none"] | None = None
    policy_revision: MetadataValue | None = None
    requested_model: MetadataValue | None = None
    resolved_model: MetadataValue | None = None
    billing_classification: BillingClassification | None = None
    request_id: MetadataValue | None = None
    app_id: MetadataValue | None = None
    credential_id: MetadataValue | None = None
    credential_kind: Literal["personal", "managed"] | None = None
    identity_source: IdentitySource | None = None
    identity_assurance: IdentityAssurance | None = None
    identity_mode: IdentityMode | None = None

    def attributes(self) -> dict[str, str]:
        """Map only declared fields, including when a route extends this model."""
        return {
            f"neurwerk.{name}": value
            for name in GatewayFilters.model_fields
            if (value := getattr(self, name)) is not None
        }


class UsageFilters(GatewayFilters):
    """Select a reporting source without forwarding that selector upstream."""

    kind: Literal["llm", "mcp"] = "llm"
    transport: Transport | Literal["unknown"] | None = None
    server: MetadataValue | None = None
    tool: MetadataValue | None = None

    @model_validator(mode="after")
    def check_websocket(self) -> UsageFilters:
        """Only dispatched LLM operations have WebSocket records, without native request IDs."""
        if self.transport == "websocket" and (self.kind != "llm" or self.request_id):
            raise ValueError("Invalid WebSocket usage filters")  # noqa: TRY003
        return self


class UsageQuery(UsageFilters):
    """Inclusive calendar bounds plus the same display filters."""

    start: Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")] | None = None
    end: Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")] | None = None
    compare_year: bool = False


class GatewayMetadata(GatewayFilters):
    """Allowlisted trace context; absent or malformed evidence remains unknown."""

    billing_classification: BillingClassification = "unknown"
    request_text_inspection: Literal[
        "scanned", "cached_decision", "not_scanned", "disabled", "unknown"
    ] = "unknown"
    dispatch_binding_id: MetadataValue | None = None
    dispatch_destination_id: MetadataValue | None = None
    dispatch_attempted: StrictBool | None = None
    request_outcome: Literal["http_error", "gateway_error", "unknown"] = "unknown"
    target_credential_mode: Literal["global", "override", "none", "unknown"] = "unknown"
    token_usage_known: StrictBool | None = None
    cost_known: StrictBool | None = None

    @classmethod
    def from_metadata(cls, metadata: dict[str, object], principal_id: str) -> GatewayMetadata:
        """Read only normalized top-level scalars, never raw headers or nested payloads."""
        values: dict[str, object] = {}
        for name in cls.model_fields:
            value = metadata.get(f"neurwerk.{name}")
            if value is None or name in IDENTITY_FIELDS:
                continue
            try:
                cls.model_validate({name: value})
            except ValidationError:
                continue
            values[name] = value
        # Validate the raw tuple together: discarding one malformed field could raise assurance.
        identity = {
            name: metadata[f"neurwerk.{name}"]
            for name in IDENTITY_FIELDS
            if f"neurwerk.{name}" in metadata
        }
        # Flattened attributes cannot establish identity or contradict the normalized fields.
        conflict = any(
            metadata.get(f"attributes.neurwerk.{name}", identity.get(name)) != identity.get(name)
            for name in IDENTITY_FIELDS
        )
        if identity and not conflict:
            try:
                Dimensions.model_validate({"principal_id": principal_id, **identity})
                return cls.model_validate({**values, **identity})
            except ValidationError:
                pass
        return cls.model_validate(values)
