from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, JSON, String, Text,
    UniqueConstraint, Uuid, func, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.approvals.models import ApprovalRequest, ApprovalEvent, ApprovalState  # register metadata
from app.execution.models import ExecutionRun, ExecutionEvent  # register metadata
from app.verification.models import VerificationRun  # register metadata
from app.rollouts.models import Rollout, RolloutMember  # register metadata
from app.models.enums import (
    AgentMessageRole,
    AgentSessionType,
    AnalysisRequestStatus,
    AnalysisRunStatus,
    AuditEventType,
    AutomationMode,
    ContextCompleteness,
    WorkOrderStatus,
)


def enum_column(enum_class: type, name: str) -> Enum:
    return Enum(
        enum_class,
        name=name,
        native_enum=False,
        create_constraint=True,
        values_callable=lambda members: [member.value for member in members],
    )


class WorkOrder(Base):
    __tablename__ = "work_orders"
    # Return server-generated updated_at on UPDATE, without async lazy loading.
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    status: Mapped[WorkOrderStatus] = mapped_column(
        enum_column(WorkOrderStatus, "work_order_status"), nullable=False, index=True
    )
    automation_mode: Mapped[AutomationMode] = mapped_column(
        enum_column(AutomationMode, "automation_mode"), nullable=False
    )
    control_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="manual", server_default="manual")
    control_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    mode_source: Mapped[str] = mapped_column(String(32), nullable=False, default="event", server_default="event")
    agent_session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100, server_default="100")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    auto_retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    analysis_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    queue_name: Mapped[str] = mapped_column(String(64), nullable=False, default="context", server_default="context")
    lease_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    lease_handler: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    processing_deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    root_cause_events: Mapped[list["RootCauseEvent"]] = relationship(back_populates="work_order")
    audit_events: Mapped[list["AuditEvent"]] = relationship(
        back_populates="work_order", order_by="AuditEvent.created_at"
    )
    fault_contexts: Mapped[list["FaultContext"]] = relationship(
        back_populates="work_order", order_by="FaultContext.version"
    )
    analysis_requests: Mapped[list["AgentAnalysisRequest"]] = relationship(
        back_populates="work_order", order_by="AgentAnalysisRequest.created_at"
    )
    command_plans: Mapped[list["CommandPlan"]] = relationship(back_populates="work_order", order_by="CommandPlan.version")

    __table_args__ = (
        CheckConstraint("control_mode IN ('manual', 'automatic')", name="ck_work_orders_control_mode"),
        CheckConstraint("control_revision >= 1", name="ck_work_orders_control_revision"),
        CheckConstraint("auto_retry_count >= 0", name="ck_work_orders_auto_retry_nonnegative"),
        CheckConstraint("lease_generation >= 0", name="ck_work_orders_generation_nonnegative"),
        CheckConstraint("analysis_generation >= 0", name="ck_work_orders_analysis_generation_nonnegative"),
        Index("ix_work_orders_queue_due", "queue_name", "status", "next_run_at"),
    )


class CommandPlan(Base):
    """Append-only control-plane decision for one independent candidate plan."""
    __tablename__ = "command_plans"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    work_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("work_orders.id", ondelete="RESTRICT"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    candidate_index: Mapped[int] = mapped_column(Integer, nullable=False)
    analysis_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    accepted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    intent: Mapped[str] = mapped_column(String(16), nullable=False)
    plan_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    work_order: Mapped[WorkOrder] = relationship(back_populates="command_plans")

    __table_args__ = (
        UniqueConstraint("work_order_id", "version", name="uq_command_plans_order_version"),
        UniqueConstraint("run_id", "candidate_index", name="uq_command_plans_run_candidate"),
        CheckConstraint("version >= 1 AND candidate_index >= 0 AND analysis_generation >= 1", name="ck_command_plans_positive"),
        CheckConstraint("intent IN ('query', 'change', 'unknown')", name="ck_command_plans_intent"),
    )


class RootCauseEvent(Base):
    __tablename__ = "root_cause_events"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    work_order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("work_orders.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    external_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    correlation_key: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    work_order: Mapped[WorkOrder] = relationship(back_populates="root_cause_events")

    __table_args__ = (
        UniqueConstraint("source", "external_event_id", name="uq_root_cause_event_source_external_id"),
    )


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    work_order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("work_orders.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    event_type: Mapped[AuditEventType] = mapped_column(
        enum_column(AuditEventType, "audit_event_type"), nullable=False
    )
    from_status: Mapped[WorkOrderStatus | None] = mapped_column(
        enum_column(WorkOrderStatus, "audit_from_status"), nullable=True
    )
    to_status: Mapped[WorkOrderStatus | None] = mapped_column(
        enum_column(WorkOrderStatus, "audit_to_status"), nullable=True
    )
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    work_order: Mapped[WorkOrder] = relationship(back_populates="audit_events")

    __table_args__ = (Index("ix_audit_events_work_order_created", "work_order_id", "created_at"),)


class FaultContext(Base):
    """Immutable, versioned read-only evidence snapshot handed to the Agent service.

    Rows are append-only: a new collection attempt adds a new version instead of
    rewriting history, so later diagnosis rounds can cite an exact snapshot.
    """

    __tablename__ = "fault_contexts"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    work_order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("work_orders.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    completeness: Mapped[ContextCompleteness] = mapped_column(
        enum_column(ContextCompleteness, "context_completeness"), nullable=False
    )
    collector_version: Mapped[str] = mapped_column(String(32), nullable=False)
    lease_generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cluster: Mapped[str] = mapped_column(String(253), nullable=False)
    namespace: Mapped[str] = mapped_column(String(63), nullable=False)
    workload_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    workload_name: Mapped[str] = mapped_column(String(253), nullable=False)
    workload_uid: Mapped[str | None] = mapped_column(String(256), nullable=True)
    workload_resource_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    context_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    evidence: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    errors: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    work_order: Mapped[WorkOrder] = relationship(back_populates="fault_contexts")
    analysis_request: Mapped["AgentAnalysisRequest | None"] = relationship(back_populates="fault_context")

    __table_args__ = (
        UniqueConstraint("work_order_id", "version", name="uq_fault_contexts_work_order_version"),
        CheckConstraint("version >= 1", name="ck_fault_contexts_version_positive"),
        CheckConstraint("lease_generation >= 1", name="ck_fault_contexts_generation_positive"),
    )


class AgentAnalysisRequest(Base):
    """Control-plane Outbox row: the durable intent to hand one context version to the Agent service.

    PR4 only writes PENDING rows atomically with the context. PR5 dispatches,
    confirms and imports results; dispatch columns already exist so PR5 needs no
    destructive migration.
    """

    __tablename__ = "agent_analysis_requests"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    work_order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("work_orders.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    fault_context_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("fault_contexts.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    analysis_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    context_version: Mapped[int] = mapped_column(Integer, nullable=False)
    context_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    input_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[AnalysisRequestStatus] = mapped_column(
        enum_column(AnalysisRequestStatus, "analysis_request_status"),
        nullable=False,
        default=AnalysisRequestStatus.PENDING,
        server_default=AnalysisRequestStatus.PENDING.value,
    )
    human_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    dispatch_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    agent_session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    result_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    imported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    work_order: Mapped[WorkOrder] = relationship(back_populates="analysis_requests")
    fault_context: Mapped[FaultContext] = relationship(back_populates="analysis_request")

    __table_args__ = (
        UniqueConstraint("run_id", name="uq_analysis_requests_run_id"),
        Index("uq_analysis_requests_plan_generation", "work_order_id", "analysis_generation", unique=True,
              postgresql_where=text("coalesce(input_payload->>'task_type', 'diagnose_and_plan') <> 'discussion'"),
              sqlite_where=text("coalesce(json_extract(input_payload, '$.task_type'), 'diagnose_and_plan') <> 'discussion'")),

        CheckConstraint("dispatch_attempts >= 0", name="ck_analysis_requests_dispatch_nonnegative"),
        CheckConstraint("attempt_count >= 0", name="ck_analysis_requests_attempt_nonnegative"),
        Index("ix_analysis_requests_status_due", "status", "next_attempt_at"),
    )


class AgentSession(Base):
    """Agent-service owned conversation/analysis container.

    ``work_order_id`` carries the control-plane correlation only: the two services
    may share a PostgreSQL instance but must not depend on cross-service foreign
    keys or transactions.
    """

    __tablename__ = "agent_sessions"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    session_type: Mapped[AgentSessionType] = mapped_column(
        enum_column(AgentSessionType, "agent_session_type"), nullable=False
    )
    work_order_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    external_thread_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    owner_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    authorized_scope: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    messages: Mapped[list["AgentMessage"]] = relationship(
        back_populates="session", order_by="AgentMessage.sequence"
    )
    runs: Mapped[list["AnalysisRun"]] = relationship(back_populates="session", order_by="AnalysisRun.created_at")

    __table_args__ = (
        # One work_order session per work order; chat sessions keep work_order_id NULL.
        Index(
            "uq_agent_sessions_work_order",
            "work_order_id",
            unique=True,
            postgresql_where=text("work_order_id IS NOT NULL"),
            sqlite_where=text("work_order_id IS NOT NULL"),
        ),
        Index(
            "uq_agent_sessions_chat_thread",
            "owner_id",
            "external_thread_id",
            unique=True,
            postgresql_where=text("session_type = 'chat'"),
            sqlite_where=text("session_type = 'chat'"),
        ),
        CheckConstraint(
            "(session_type = 'work_order' AND work_order_id IS NOT NULL) OR "
            "(session_type = 'chat' AND work_order_id IS NULL)",
            name="ck_agent_sessions_type_binding",
        ),
    )


class AgentMessage(Base):
    """Ordered message history; model input is built only from explicit, bounded history."""

    __tablename__ = "agent_messages"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    session_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("agent_sessions.id", ondelete="RESTRICT"), nullable=False
    )
    run_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    role: Mapped[AgentMessageRole] = mapped_column(
        enum_column(AgentMessageRole, "agent_message_role"), nullable=False
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    session: Mapped[AgentSession] = relationship(back_populates="messages")

    __table_args__ = (
        UniqueConstraint("session_id", "sequence", name="uq_agent_messages_session_sequence"),
        CheckConstraint("sequence >= 1", name="ck_agent_messages_sequence_positive"),
        Index("ix_agent_messages_session_created", "session_id", "created_at"),
    )


class AnalysisRun(Base):
    """Durable background analysis request; the client-provided run_id is the idempotency key.

    Queue state, the Agent lease and the business fact are separate: this table is
    the service-side fact, never the work-order business state.
    """

    __tablename__ = "analysis_runs"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("agent_sessions.id", ondelete="RESTRICT"), nullable=False
    )
    work_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[AnalysisRunStatus] = mapped_column(
        enum_column(AnalysisRunStatus, "analysis_run_status"),
        nullable=False,
        default=AnalysisRunStatus.QUEUED,
        server_default=AnalysisRunStatus.QUEUED.value,
    )
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    analysis_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    context_version: Mapped[int] = mapped_column(Integer, nullable=False)
    context_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    input_request: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    output_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    session: Mapped[AgentSession] = relationship(back_populates="runs")

    __table_args__ = (
        # Multiple QUEUED runs may wait, but only one run may hold a session's execution slot.
        Index(
            "uq_analysis_runs_running_session",
            "session_id",
            unique=True,
            postgresql_where=text("status = 'RUNNING'"),
            sqlite_where=text("status = 'RUNNING'"),
        ),
        Index("ix_analysis_runs_status_created", "status", "created_at"),
        Index("ix_analysis_runs_lease_expires", "lease_expires_at"),
        CheckConstraint("attempts >= 0", name="ck_analysis_runs_attempts_nonnegative"),
        CheckConstraint("attempt_count >= 0", name="ck_analysis_runs_attempt_nonnegative"),
        CheckConstraint("analysis_generation >= 1", name="ck_analysis_runs_generation_positive"),
        CheckConstraint("context_version >= 1", name="ck_analysis_runs_context_version_positive"),
    )


class WorkflowPolicy(Base):
    """Append-only revisions of local development workflow defaults."""
    __tablename__ = "workflow_policies"
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    default_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    sources: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    reason: Mapped[str] = mapped_column(String(1000), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ValidationRequest(Base):
    """Durable validation workflow. Binding is immutable; queue state is mutable."""
    __tablename__ = "validation_requests"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    request_key: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, unique=True)
    work_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("work_orders.id", ondelete="RESTRICT"), nullable=False)
    plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("command_plans.id", ondelete="RESTRICT"), nullable=False)
    binding: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    reason: Mapped[str] = mapped_column(String(1000), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    human_requested: Mapped[bool] = mapped_column(Boolean, nullable=False)
    control_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    start_key: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    __table_args__ = (
        CheckConstraint("stage IN ('sandbox', 'dry_run')", name="ck_validation_stage"),
        CheckConstraint("status IN ('QUEUED','RUNNING','WAITING_DRY_RUN','BLOCKED','FAILED','PASSED','WITHDRAWN','EXPIRED')", name="ck_validation_status"),
        CheckConstraint("attempts >= 0 AND control_revision >= 1", name="ck_validation_counts"),
        Index("ix_validation_queue", "status", "created_at"),
        Index("uq_validation_active_order", "work_order_id", unique=True,
              postgresql_where=text("status NOT IN ('WITHDRAWN','EXPIRED')"),
              sqlite_where=text("status NOT IN ('WITHDRAWN','EXPIRED')")),
    )


class ValidationReport(Base):
    """Append-only evidence, never a mutable success flag on a plan."""
    __tablename__ = "validation_reports"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    validation_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("validation_requests.id", ondelete="RESTRICT"), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    __table_args__ = (
        UniqueConstraint("validation_id", "attempt", name="uq_validation_report_attempt"),
        CheckConstraint("attempt >= 1", name="ck_validation_report_attempt"),
        CheckConstraint("stage IN ('sandbox','dry_run')", name="ck_validation_report_stage"),
        CheckConstraint("outcome IN ('passed','failed','unavailable')", name="ck_validation_report_outcome"),
    )
