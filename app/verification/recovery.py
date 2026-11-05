"""Recovery eligibility is a decision aid, never a reusable write authorization."""
from datetime import datetime
from typing import Literal
from pydantic import Field
from app.verification.rules import Contract


class CompensationGrant(Contract):
    kind: Literal["restore_pre_execution_replicas"]
    baseline_replicas: int = Field(ge=1)
    max_attempts: Literal[1] = 1
    expires_at: datetime


def compensation_decision(*, operation: str, execution_status: str, grant: dict,
                          now: datetime, attempts: int, target_uid: str, current_uid: str,
                          applied_spec_hash: str, current_spec_hash: str,
                          scope_permitted: bool, reverse_dry_run_passed: bool) -> str:
    """Executor must recheck all facts at its atomic write gate, with current RV.

    Missing successful execution evidence and external changes require human
    intervention. The original report/approval expiry must never be extended.
    """
    if operation != "deployment.scale_up":
        return "manual:operation_not_reversible"
    if execution_status != "APPLIED":
        return "manual:application_unproven"
    try:
        sealed = CompensationGrant.model_validate(grant)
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
