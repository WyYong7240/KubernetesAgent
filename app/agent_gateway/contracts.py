from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Any, Literal, Protocol, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.api import FaultScope
from app.work_orders.service import redact_sensitive_values


SUBMIT_PATH = "/internal/v1/analysis-runs"
RUN_PATH = "/internal/v1/analysis-runs/{run_id}"
CANCEL_PATH = "/internal/v1/analysis-runs/{run_id}/cancel"
SESSION_PATH = "/internal/v1/sessions/{session_id}"


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")).hexdigest()


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AnalysisState(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


class AnalysisRequest(ContractModel):
    """Opaque context schema is versioned by PR4; this envelope never fabricates evidence.

    Hashes cover canonical JSON, including fixed supplementary input snapshots.
    Revalidate model_dump(mode='json') at a transport boundary: frozen models do
    not make nested dicts immutable. These identifiers are correlations, not auth.
    """

    schema_version: Literal["1.0"] = "1.0"
    task_type: Literal["diagnose_and_plan", "discussion"] = "diagnose_and_plan"
    work_order_id: UUID
    run_id: UUID
    attempt_count: int = Field(ge=0)
    analysis_generation: int = Field(ge=1)
    context_version: int = Field(ge=1)
    authorized_scope: FaultScope
    context_snapshot: dict[str, Any]
    supplementary_inputs: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    context_hash: str = Field(default="", pattern=r"^(?:|[0-9a-f]{64})$")
    input_hash: str = Field(default="", pattern=r"^(?:|[0-9a-f]{64})$")

    @model_validator(mode="after")
    def validate_hashes(self) -> Self:
        for value in (self.context_snapshot, self.supplementary_inputs):
            if redact_sensitive_values(value) != value:
                raise ValueError("Analysis inputs must already have sensitive fields redacted")
        context_hash = canonical_hash(self.context_snapshot)
        if self.context_hash and self.context_hash != context_hash:
            raise ValueError("Context hash does not match its snapshot")
        object.__setattr__(self, "context_hash", context_hash)
        input_hash = canonical_hash(self.model_dump(mode="json", exclude={"input_hash"}))
        if self.input_hash and self.input_hash != input_hash:
            raise ValueError("Input hash does not match the complete request")
        object.__setattr__(self, "input_hash", input_hash)
        return self


class RunBinding(ContractModel):
    work_order_id: UUID
    run_id: UUID
    attempt_count: int = Field(ge=0)
    analysis_generation: int = Field(ge=1)
    context_version: int = Field(ge=1)
    context_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @classmethod
    def from_request(cls, request: AnalysisRequest) -> "RunBinding":
        return cls.model_validate(request.model_dump(include=set(cls.model_fields)))


class AnalysisReceipt(ContractModel):
    """A real implementation returns HTTP 202 only after Session + Run commit."""

    session_id: UUID
    binding: RunBinding
    state: AnalysisState


class AnalysisResult(ContractModel):
    schema_version: Literal["1.0", "2.0"] = "1.0"
    output_version: int = Field(ge=1)
    diagnosis: dict[str, Any]
    command_drafts: list[dict[str, Any]]
    evidence_refs: list[str] = Field(default_factory=list)
    plan_candidates: list[dict[str, Any]] = Field(default_factory=list, max_length=5)


class AnalysisSnapshot(AnalysisReceipt):
    result: AnalysisResult | None = None
    error_code: str | None = Field(default=None, pattern=r"^[a-z0-9_.]{1,128}$")

    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        if (self.state is AnalysisState.SUCCEEDED) != (self.result is not None):
            raise ValueError("Only a succeeded Run has a diagnostic result")
        if self.state is AnalysisState.FAILED and self.error_code is None:
            raise ValueError("A failed Run must provide an error code")
        return self


class AnalysisConflictError(ValueError):
    """HTTP 409: same Run ID with different canonical input."""


class AnalysisRunNotFoundError(LookupError):
    """HTTP 404: query/cancel target is not yet durably accepted."""


class AgentGateway(Protocol):
    """Service identity is supplied by transport config, never by model output.

    submit: same Run/input -> existing Session/Run; same Run/different input -> 409.
    get: authoritative polling, independent of the context lease and browser.
    cancel: idempotent; terminal results stay immutable. No execution side effects.
    PR2 defines this interface; it does not register server routes or send HTTP.
    """

    async def submit(self, request: AnalysisRequest) -> AnalysisReceipt: ...
    async def get(self, run_id: UUID) -> AnalysisSnapshot: ...
    async def cancel(self, run_id: UUID) -> AnalysisSnapshot: ...
