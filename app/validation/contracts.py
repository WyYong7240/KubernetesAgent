from __future__ import annotations

from typing import Any, Literal, Protocol
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, StrictBool


class ValidationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    validation_id: UUID
    attempt: int = Field(ge=1)
    stage: Literal["sandbox", "dry_run"]
    binding: dict[str, Any]


class StageResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    validation_id: UUID
    attempt: int = Field(ge=1)
    stage: Literal["sandbox", "dry_run"]
    binding_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    outcome: Literal["passed", "failed", "unavailable"]
    capability_version: str = Field(min_length=1, max_length=128)
    tool_version: str | None = Field(default=None, max_length=128)
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    error_code: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,128}$")
    checks: dict[str, StrictBool] = Field(default_factory=dict, max_length=40)
    evidence: dict[str, Any] = Field(default_factory=dict)


class ValidationAdapter(Protocol):
    async def validate(self, request: ValidationInput) -> StageResult: ...


class UnavailableAdapter:
    """Default until the Linux sandbox / protected cluster validator is supplied."""
    async def validate(self, request: ValidationInput) -> StageResult:
        return StageResult(validation_id=request.validation_id, attempt=request.attempt,
            stage=request.stage, binding_hash=request.binding["binding_hash"], outcome="unavailable",
            capability_version="unconfigured", error_code=f"{request.stage}_not_configured")


SANDBOX_CHECKS = frozenset({"no_credentials", "network_disabled", "non_root", "read_only_root",
                          "capabilities_dropped", "no_privilege_escalation", "resource_limits", "fixed_tools"})
DRY_RUN_CHECKS = frozenset({"server_side_dry_run", "admission_enforced", "target_unchanged",
                          "target_identity_matches", "fresh_policy_facts", "rbac", "admission",
                          "object_valid", "hpa", "pdb", "quota", "allowed_diff"})


def require_pass_evidence(result: StageResult):
    if result.outcome != "passed":
        return
    if result.error_code:
        raise ValueError("Successful report cannot contain an error")
    required = SANDBOX_CHECKS if result.stage == "sandbox" else DRY_RUN_CHECKS
    if not required <= result.checks.keys() or not all(result.checks[k] is True for k in required):
        raise ValueError("Missing mandatory validation checks")
    if not result.tool_version or (result.stage == "sandbox" and not result.image_digest):
        raise ValueError("Missing tool/image identity")
