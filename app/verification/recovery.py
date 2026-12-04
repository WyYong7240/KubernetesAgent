"""Recovery eligibility is a decision aid, never a reusable write authorization."""
from datetime import datetime
from typing import Literal
from pydantic import Field, model_validator
from app.verification.rules import Contract


class CompensationGrant(Contract):
    kind: Literal["restore_pre_execution_replicas", "restore_pre_execution_resources"]
    baseline_replicas: int | None = Field(default=None, ge=1)
    baseline_resources: dict[str, str] | None = None
    max_attempts: Literal[1] = 1
    expires_at: datetime

    @model_validator(mode="after")
    def baseline(self):
        if self.kind == "restore_pre_execution_replicas":
            if self.baseline_replicas is None or self.baseline_resources is not None:
                raise ValueError("replica_baseline_required")
        else:
            from app.operations.templates import resources
            if self.baseline_replicas is not None or self.baseline_resources is None:
                raise ValueError("resource_baseline_required")
            resources(self.baseline_resources)
        return self


def compensation_decision(*, operation: str, execution_status: str, grant: dict,
                          now: datetime, attempts: int, target_uid: str, current_uid: str,
                          applied_spec_hash: str, current_spec_hash: str,
                          scope_permitted: bool, reverse_dry_run_passed: bool) -> str:
    """Executor must recheck all facts at its atomic write gate, with current RV.

    Missing successful execution evidence and external changes require human
    intervention. The original report/approval expiry must never be extended.
    """
    kinds = {"deployment.scale_up": "restore_pre_execution_replicas", "deployment.resources": "restore_pre_execution_resources"}
    if operation not in kinds:
        return "manual:operation_not_reversible"
    if execution_status != "APPLIED":
        return "manual:application_unproven"
    try:
        sealed = CompensationGrant.model_validate(grant)
        if sealed.kind != kinds[operation]:
            raise ValueError("compensation_kind_mismatch")
    except ValueError:
        return "manual:compensation_not_authorized"
    if now.utcoffset() is None or sealed.expires_at.utcoffset() is None:
        return "manual:invalid_clock"
    if now >= sealed.expires_at or attempts != 0:
        return "manual:compensation_budget_exhausted"
    if (not target_uid or target_uid != current_uid or len(applied_spec_hash) != 64
        or applied_spec_hash != current_spec_hash):
        return "manual:target_changed"
    if not scope_permitted or not reverse_dry_run_passed:
        return "manual:reverse_validation_required"
    return "eligible_for_executor_recheck"
