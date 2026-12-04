from __future__ import annotations

from app.models.enums import WorkOrderStatus


TERMINAL_STATUSES = frozenset(
    {
        WorkOrderStatus.RESOLVED,
        WorkOrderStatus.ROLLED_BACK,
        WorkOrderStatus.ESCALATED,
        WorkOrderStatus.FAILED,
        WorkOrderStatus.CANCELED,
    }
)

DISCUSSION_STATUSES = frozenset({WorkOrderStatus.DIAGNOSED, WorkOrderStatus.PLAN_READY,
    WorkOrderStatus.SANDBOX_PASSED, WorkOrderStatus.DRY_RUN_PASSED, WorkOrderStatus.PENDING_APPROVAL})

ALLOWED_TRANSITIONS: dict[WorkOrderStatus, frozenset[WorkOrderStatus]] = {
    WorkOrderStatus.RECEIVED: frozenset(
        {WorkOrderStatus.WAITING_MANUAL, WorkOrderStatus.QUEUED, WorkOrderStatus.CANCELED}
    ),
    WorkOrderStatus.WAITING_MANUAL: frozenset({WorkOrderStatus.QUEUED, WorkOrderStatus.CANCELED}),
    WorkOrderStatus.QUEUED: frozenset({WorkOrderStatus.PROCESSING, WorkOrderStatus.CANCELED}),
    WorkOrderStatus.PROCESSING: frozenset(
        {
            WorkOrderStatus.CONTEXT_READY,
            WorkOrderStatus.FAILED,
            WorkOrderStatus.ESCALATED,
            WorkOrderStatus.CANCELED,
        }
    ),
    WorkOrderStatus.CONTEXT_READY: frozenset(
        {WorkOrderStatus.DIAGNOSING, WorkOrderStatus.QUEUED, WorkOrderStatus.FAILED, WorkOrderStatus.CANCELED}
    ),
    WorkOrderStatus.DIAGNOSING: frozenset(
        {
            WorkOrderStatus.DIAGNOSED,
            WorkOrderStatus.FAILED,
            WorkOrderStatus.ESCALATED,
            WorkOrderStatus.CANCELED,
        }
    ),
    WorkOrderStatus.DIAGNOSED: frozenset(
        {
            WorkOrderStatus.PLAN_READY,
            WorkOrderStatus.QUEUED,
            WorkOrderStatus.CONTEXT_READY,
            WorkOrderStatus.FAILED,
            WorkOrderStatus.CANCELED,
        }
    ),
    WorkOrderStatus.PLAN_READY: frozenset(
        {WorkOrderStatus.QUEUED, WorkOrderStatus.SANDBOX_PASSED, WorkOrderStatus.CONTEXT_READY, WorkOrderStatus.FAILED, WorkOrderStatus.CANCELED}
    ),
    WorkOrderStatus.SANDBOX_PASSED: frozenset(
        {WorkOrderStatus.PLAN_READY, WorkOrderStatus.DRY_RUN_PASSED, WorkOrderStatus.FAILED, WorkOrderStatus.CANCELED}
    ),
    WorkOrderStatus.DRY_RUN_PASSED: frozenset(
        {WorkOrderStatus.PLAN_READY, WorkOrderStatus.PENDING_APPROVAL, WorkOrderStatus.FAILED, WorkOrderStatus.CANCELED}
    ),
    WorkOrderStatus.PENDING_APPROVAL: frozenset(
        {WorkOrderStatus.EXECUTING, WorkOrderStatus.PLAN_READY, WorkOrderStatus.CANCELED, WorkOrderStatus.ESCALATED}
    ),
    WorkOrderStatus.EXECUTING: frozenset(
        {
            WorkOrderStatus.VERIFYING,
            WorkOrderStatus.FAILED,
            WorkOrderStatus.ESCALATED,
            WorkOrderStatus.CANCEL_REQUESTED,
        }
    ),
    WorkOrderStatus.VERIFYING: frozenset(
        {
            WorkOrderStatus.RESOLVED,
            WorkOrderStatus.ROLLED_BACK,
            WorkOrderStatus.FAILED,
            WorkOrderStatus.ESCALATED,
            WorkOrderStatus.CANCEL_REQUESTED,
        }
    ),
    WorkOrderStatus.CANCEL_REQUESTED: frozenset(
        {WorkOrderStatus.CANCELED, WorkOrderStatus.ESCALATED}
    ),
    WorkOrderStatus.FAILED: frozenset({WorkOrderStatus.QUEUED}),
    WorkOrderStatus.ESCALATED: frozenset({WorkOrderStatus.QUEUED}),
    WorkOrderStatus.RESOLVED: frozenset(),
    WorkOrderStatus.ROLLED_BACK: frozenset(),
    WorkOrderStatus.CANCELED: frozenset(),
}


class InvalidStateTransition(ValueError):
    pass


def allowed_manual_actions(status: WorkOrderStatus) -> list[str]:
    actions = []
    if status is WorkOrderStatus.WAITING_MANUAL:
        actions.append("trigger")
    if status is WorkOrderStatus.CONTEXT_READY:
        actions.append("analyze")
    if status in {WorkOrderStatus.CONTEXT_READY, WorkOrderStatus.DIAGNOSED, WorkOrderStatus.PLAN_READY}:
        actions.append("refresh-context")
    if status in {WorkOrderStatus.FAILED, WorkOrderStatus.ESCALATED}:
        actions.append("retry")
    if status in {WorkOrderStatus.DIAGNOSED, WorkOrderStatus.PLAN_READY}:
        actions.append("reanalyze")
    targets = ALLOWED_TRANSITIONS[status]
    if WorkOrderStatus.CANCELED in targets or WorkOrderStatus.CANCEL_REQUESTED in targets:
        actions.append("cancel")
    return actions


def ensure_transition(
    source: WorkOrderStatus, target: WorkOrderStatus, *, context_recovery: bool = False
) -> None:
    # Recovery is an explicit queue operation, never a general/manual transition.
    if context_recovery and source is WorkOrderStatus.PROCESSING and target is WorkOrderStatus.QUEUED:
        return
    if target not in ALLOWED_TRANSITIONS[source]:
        raise InvalidStateTransition(f"Cannot transition work order from {source} to {target}.")
