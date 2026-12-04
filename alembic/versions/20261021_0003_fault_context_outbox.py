"""Add immutable fault contexts and the analysis handover Outbox.

Revision ID: 20261021_0003
Revises: 20261020_0002
"""

from alembic import op
import sqlalchemy as sa


revision = "20261021_0003"
down_revision = "20261020_0002"
branch_labels = None
depends_on = None


PR2_AUDIT_TYPES = (
    "work_order.created", "root_cause_event.received", "work_order.status_changed",
    "work_order.manual_triggered", "work_order.retry_requested", "work_order.cancellation_requested",
    "worker.claimed", "worker.lease_renewed", "worker.lease_recovered",
    "worker.retry_scheduled", "worker.failed", "worker.demo_completed",
)
PR4_AUDIT_TYPES = ("context.collected",)

context_completeness = sa.Enum(
    "complete",
    "partial",
    name="context_completeness",
    native_enum=False,
    create_constraint=True,
)
analysis_request_status = sa.Enum(
    "PENDING",
    "SUBMITTED",
    "CONFIRMED",
    "FAILED",
    "CANCELED",
    name="analysis_request_status",
    native_enum=False,
    create_constraint=True,
)


def audit_constraint(values: tuple[str, ...]) -> str:
    return "event_type IN (" + ", ".join(repr(value) for value in values) + ")"


def upgrade() -> None:
    op.add_column(
        "work_orders",
        sa.Column("analysis_generation", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_work_orders_analysis_generation_nonnegative", "work_orders", "analysis_generation >= 0"
    )

    op.create_table(
        "fault_contexts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("work_order_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("completeness", context_completeness, nullable=False),
        sa.Column("collector_version", sa.String(length=32), nullable=False),
        sa.Column("lease_generation", sa.BigInteger(), nullable=False),
        sa.Column("cluster", sa.String(length=253), nullable=False),
        sa.Column("namespace", sa.String(length=63), nullable=False),
        sa.Column("workload_kind", sa.String(length=64), nullable=False),
        sa.Column("workload_name", sa.String(length=253), nullable=False),
        sa.Column("workload_uid", sa.String(length=256), nullable=True),
        sa.Column("workload_resource_version", sa.String(length=64), nullable=True),
        sa.Column("context_hash", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("errors", sa.JSON(), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_fault_contexts_version_positive"),
        sa.CheckConstraint("lease_generation >= 1", name="ck_fault_contexts_generation_positive"),
        sa.ForeignKeyConstraint(["work_order_id"], ["work_orders.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("work_order_id", "version", name="uq_fault_contexts_work_order_version"),
    )
    op.create_index("ix_fault_contexts_work_order_id", "fault_contexts", ["work_order_id"])

    op.create_table(
        "agent_analysis_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("work_order_id", sa.Uuid(), nullable=False),
        sa.Column("fault_context_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("analysis_generation", sa.Integer(), nullable=False),
        sa.Column("context_version", sa.Integer(), nullable=False),
        sa.Column("context_hash", sa.String(length=64), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("input_payload", sa.JSON(), nullable=False),
        sa.Column("status", analysis_request_status, server_default="PENDING", nullable=False),
        sa.Column("dispatch_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=128), nullable=True),
        sa.Column("agent_session_id", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("dispatch_attempts >= 0", name="ck_analysis_requests_dispatch_nonnegative"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_analysis_requests_attempt_nonnegative"),
        sa.ForeignKeyConstraint(["fault_context_id"], ["fault_contexts.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["work_order_id"], ["work_orders.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", name="uq_analysis_requests_run_id"),
        sa.UniqueConstraint(
            "work_order_id", "analysis_generation", name="uq_analysis_requests_work_order_generation"
        ),
    )
    op.create_index("ix_agent_analysis_requests_work_order_id", "agent_analysis_requests", ["work_order_id"])
    op.create_index("ix_agent_analysis_requests_fault_context_id", "agent_analysis_requests", ["fault_context_id"])
    op.create_index(
        "ix_analysis_requests_status_due", "agent_analysis_requests", ["status", "next_attempt_at"]
    )

    op.drop_constraint("audit_event_type", "audit_events", type_="check")
    op.create_check_constraint(
        "audit_event_type", "audit_events", audit_constraint(PR2_AUDIT_TYPES + PR4_AUDIT_TYPES)
    )


def downgrade() -> None:
    # Immutable context evidence must not disappear silently; require an explicit archive.
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM audit_events WHERE event_type = 'context.collected')")):
        raise RuntimeError("PR4 context audits exist; archive data before an explicitly planned downgrade")
    op.drop_constraint("audit_event_type", "audit_events", type_="check")
    op.create_check_constraint("audit_event_type", "audit_events", audit_constraint(PR2_AUDIT_TYPES))
    op.drop_index("ix_analysis_requests_status_due", table_name="agent_analysis_requests")
    op.drop_index("ix_agent_analysis_requests_fault_context_id", table_name="agent_analysis_requests")
    op.drop_index("ix_agent_analysis_requests_work_order_id", table_name="agent_analysis_requests")
    op.drop_table("agent_analysis_requests")
    op.drop_index("ix_fault_contexts_work_order_id", table_name="fault_contexts")
    op.drop_table("fault_contexts")
    op.drop_constraint("ck_work_orders_analysis_generation_nonnegative", "work_orders", type_="check")
    op.drop_column("work_orders", "analysis_generation")
