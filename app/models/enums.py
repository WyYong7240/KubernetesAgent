from enum import StrEnum


class AutomationMode(StrEnum):
    MANUAL_ONLY = "manual_only"
    AUTO_TRIAGE = "auto_triage"
    AUTO_VALIDATE = "auto_validate"
    APPROVAL_REQUIRED = "approval_required"
    AUTO_EXECUTE_LIMITED = "auto_execute_limited"


class WorkOrderStatus(StrEnum):
    RECEIVED = "RECEIVED"
    WAITING_MANUAL = "WAITING_MANUAL"
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    CONTEXT_READY = "CONTEXT_READY"
    DIAGNOSING = "DIAGNOSING"
    DIAGNOSED = "DIAGNOSED"
    PLAN_READY = "PLAN_READY"
    SANDBOX_PASSED = "SANDBOX_PASSED"
    DRY_RUN_PASSED = "DRY_RUN_PASSED"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    RESOLVED = "RESOLVED"
    ROLLED_BACK = "ROLLED_BACK"
    ESCALATED = "ESCALATED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


class ContextCompleteness(StrEnum):
    """Whether every configured evidence source produced usable data."""

    COMPLETE = "complete"
    PARTIAL = "partial"


class AnalysisRequestStatus(StrEnum):
    """Control-plane Outbox state; PR5 dispatches and confirms these rows."""

    PENDING = "PENDING"
    SUBMITTED = "SUBMITTED"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


class AgentSessionType(StrEnum):
    CHAT = "chat"
    WORK_ORDER = "work_order"


class AgentMessageRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class AnalysisRunStatus(StrEnum):
    """Agent-service run state; values match the PR2 gateway contract."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


class AuditEventType(StrEnum):
    WORK_ORDER_CREATED = "work_order.created"
    ROOT_CAUSE_EVENT_RECEIVED = "root_cause_event.received"
    STATUS_CHANGED = "work_order.status_changed"
    MANUAL_TRIGGERED = "work_order.manual_triggered"
    RETRY_REQUESTED = "work_order.retry_requested"
    CANCELLATION_REQUESTED = "work_order.cancellation_requested"
    WORKER_CLAIMED = "worker.claimed"
    LEASE_RENEWED = "worker.lease_renewed"
    LEASE_RECOVERED = "worker.lease_recovered"
    AUTO_RETRY_SCHEDULED = "worker.retry_scheduled"
    WORKER_FAILED = "worker.failed"
    DEMO_COMPLETED = "worker.demo_completed"
    CONTEXT_COLLECTED = "context.collected"
    ANALYSIS_SUBMITTED = "analysis.submitted"
    ANALYSIS_COMPLETED = "analysis.completed"
    ANALYSIS_FAILED = "analysis.failed"
    ANALYSIS_CANCELED = "analysis.canceled"
    ANALYSIS_REANALYSIS_REQUESTED = "analysis.reanalysis_requested"
    PLAN_VALIDATED = "plan.validated"
    PLAN_READY = "plan.ready"
