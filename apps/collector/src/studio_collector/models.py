"""Bounded, normalized reporting dimensions and source-independent measures."""

from __future__ import annotations

import hashlib
import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Kind = Literal["llm", "mcp"]
Transport = Literal["http", "sse", "websocket"]
IdentitySource = Literal["keycloak-jwt", "neurwerk-api-key", "github-account"]
IdentityAssurance = Literal["authenticated", "provider-attributed"]
IdentityMode = Literal["linked", "provider"]
ProviderOutcome = Literal["completed", "failed", "incomplete", "cancelled", "unknown"]
Validation = Literal["accepted", "rejected", "unknown"]
Delivery = Literal["delivered", "partial", "withheld", "failed", "unknown"]
UsageEvidence = Literal["validated", "unavailable", "unvalidated"]
InspectionOutcome = Literal["blocked", "validated", "interrupted", "failed", "incomplete"]
OUTCOME_FIELDS = {"provider_outcome", "validation", "delivery", "usage_evidence"}
Identifier = Annotated[str, Field(min_length=1, max_length=256)]
Amount = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


def is_platform_subject(value: str) -> bool:
    """Reserve the entire provider namespace, including future pseudonym versions."""
    return bool(value.strip()) and not value.startswith("gh:")


class Evidence(BaseModel):
    """Recorded identity and dispatch evidence; absent fields make no claims."""

    identity_source: IdentitySource | None = None
    identity_assurance: IdentityAssurance | None = None
    identity_mode: IdentityMode | None = None
    provider_outcome: ProviderOutcome | None = None
    validation: Validation | None = None
    delivery: Delivery | None = None
    usage_evidence: UsageEvidence | None = None


class Dimensions(Evidence):
    """Stable identifiers only; request IDs never become aggregate dimensions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    principal_id: Identifier | None = None
    app_id: Identifier | None = None
    credential_id: Identifier | None = None
    credential_kind: Identifier | None = None
    model: Identifier | None = None
    server: Identifier | None = None
    tool: Identifier | None = None
    entry_mode: Identifier | None = None
    transport: Transport | None = None
    destination_kind: Identifier | None = None
    destination_id: Identifier | None = None
    provider_id: Identifier | None = None
    binding_id: Identifier | None = None
    protocol_profile: Identifier | None = None
    operation_id: Identifier | None = None
    provider_credential_source: Identifier | None = None
    policy_revision: Identifier | None = None
    requested_model: Identifier | None = None
    resolved_model: Identifier | None = None
    billing_classification: Identifier | None = None

    @model_validator(mode="after")
    def check_identity(self) -> Dimensions:
        """Accept absent historical evidence or one complete identity v2 combination."""
        principal = self.principal_id or ""
        platform = is_platform_subject(principal)
        keyless = self.credential_id is None and self.credential_kind is None
        match self.identity_source, self.identity_assurance, self.identity_mode:
            case None, None, None:
                return self
            case "keycloak-jwt", "authenticated", None:
                valid = platform and keyless
            case "neurwerk-api-key", "authenticated", None:
                valid = (
                    platform
                    and bool((self.credential_id or "").strip())
                    and self.credential_kind in ("personal", "managed")
                )
            case "github-account", "provider-attributed", "linked":
                valid = platform and keyless
            case "github-account", "provider-attributed", "provider":
                valid = keyless and re.fullmatch(r"gh:v1:[0-9a-f]{64}", principal) is not None
            case _:
                valid = False
        if not valid:
            raise ValueError("Inconsistent identity evidence")  # noqa: TRY003
        return self

    @property
    def key(self) -> str:
        """Use a bounded unique key even when metadata exceeds B-tree tuple limits."""
        return hashlib.sha256(self.storage_json().encode()).hexdigest()

    def storage_json(self) -> str:
        """Omit only new, absent dimensions; original nulls are part of the grouping hash."""
        optional = (*Evidence.model_fields, "transport")
        return self.model_dump_json(exclude={k for k in optional if getattr(self, k) is None})


ATTRIBUTES = {
    name: "agentgateway.user" if name == "principal_id" else f"neurwerk.{name}"
    for name in Dimensions.model_fields
    if name not in {"model", "server", "tool"} | OUTCOME_FIELDS
}


Counter = Annotated[int, Field(ge=0, strict=True)]


class LlmCounters(BaseModel):
    """Optional native aggregates. Cache and reasoning counts are subsets of token totals."""

    input_tokens: Counter | None = None
    output_tokens: Counter | None = None
    cache_read_tokens: Counter | None = None
    cache_write_tokens: Counter | None = None
    reasoning_tokens: Counter | None = None
    errors: Counter | None = None
    duration_ms: Counter | None = None
    ttft_requests: Counter | None = None
    ttft_ms: Amount | None = None
    max_ttft_ms: Amount | None = None
    generation_tokens: Counter | None = None
    generation_ms: Amount | None = None


class UsageRow(LlmCounters):
    """Reported sums plus independent evidence counts."""

    model_config = ConfigDict(extra="forbid")

    dimensions: Dimensions
    requests: Amount = Decimal(0)
    total_tokens: int = Field(default=0, ge=0, strict=True)
    tokens_known: Amount = Decimal(0)
    cost_usd: Amount = Decimal(0)
    cost_known: Amount = Decimal(0)
    counter_samples: dict[str, Counter] = Field(default_factory=dict)
    rate: Amount | None = None
    price_revision: str | None = None
    billing_account: str | None = None

    def add_counters(self, counters: LlmCounters, requests: int) -> None:
        """Retain reported contributions and the group sizes supporting each aggregate."""
        for name in LlmCounters.model_fields:
            value = getattr(counters, name)
            if value is None:
                continue
            self.counter_samples[name] = self.counter_samples.get(name, 0) + requests
            previous = getattr(self, name)
            if previous is not None:
                value = max(previous, value) if name == "max_ttft_ms" else previous + value
            setattr(self, name, value)


class SourceError(RuntimeError):
    """The source did not return a complete, valid result."""


class StoreError(RuntimeError):
    """Reporting schema is missing or incompatible."""


class InvalidUsageRangeError(ValueError):
    """The requested inclusive date range is invalid."""
