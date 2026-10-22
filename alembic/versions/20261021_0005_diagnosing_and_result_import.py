"""DIAGNOSING state, analysis audit events and Outbox result columns.

Revision ID: 20261021_0005
Revises: 20261021_0004
"""

from alembic import op
import sqlalchemy as sa


revision = "20261021_0005"
down_revision = "20261021_0004"
branch_labels = None
depends_on = None


OLD_STATUSES = (
    "RECEIVED", "WAITING_MANUAL", "QUEUED", "PROCESSING", "CONTEXT_READY",
    "DIAGNOSED", "PLAN_READY", "SANDBOX_PASSED", "DRY_RUN_PASSED", "PENDING_APPROVAL",
    "EXECUTING", "VERIFYING", "CANCEL_REQUESTED", "RESOLVED", "ROLLED_BACK",
    "ESCALATED", "FAILED", "CANCELED",
)
NEW_STATUSES = (
    "RECEIVED", "WAITING_MANUAL", "QUEUED", "PROCESSING", "CONTEXT_READY", "DIAGNOSING",
    "DIAGNOSED", "PLAN_READY", "SANDBOX_PASSED", "DRY_RUN_PASSED", "PENDING_APPROVAL",
    "EXECUTING", "VERIFYING", "CANCEL_REQUESTED", "RESOLVED", "ROLLED_BACK",
    "ESCALATED", "FAILED", "CANCELED",
)
OLD_AUDIT_TYPES = (
    "work_order.created", "root_cause_event.received", "work_order.status_changed",
    "work_order.manual_triggered", "work_order.retry_requested", "work_order.cancellation_requested",
    "worker.claimed", "worker.lease_renewed", "worker.lease_recovered",
    "worker.retry_scheduled", "worker.failed", "worker.demo_completed",
    "context.collected",
)
NEW_AUDIT_TYPES = OLD_AUDIT_TYPES + (
    "analysis.submitted", "analysis.completed", "analysis.failed", "analysis.canceled",
)


def values_constraint(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(repr(value) for value in values) + ")"


def replace_status_constraints(values: tuple[str, ...]) -> None:
    for name, column in (
        ("work_order_status", "status"),
        ("audit_from_status", "from_status"),
        ("audit_to_status", "to_status"),
    ):
        table = "work_orders" if name == "work_order_status" else "audit_events"
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, values_constraint(column, values))


def upgrade() -> None:
    replace_status_constraints(NEW_STATUSES)
    op.drop_constraint("audit_event_type", "audit_events", type_="check")
    op.create_check_constraint(
        "audit_event_type", "audit_events", values_constraint("event_type", NEW_AUDIT_TYPES)
    )
    op.add_column("agent_analysis_requests", sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("agent_analysis_requests", sa.Column("cancel_sent_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("agent_analysis_requests", sa.Column("result", sa.JSON(), nullable=True))
    op.add_column("agent_analysis_requests", sa.Column("result_version", sa.Integer(), nullable=True))
    op.add_column("agent_analysis_requests", sa.Column("imported_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM work_orders WHERE status = 'DIAGNOSING')")
    ):
        raise RuntimeError("DIAGNOSING work orders exist; finish or archive them before downgrading")
    if connection.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM audit_events WHERE event_type LIKE 'analysis.%')")
    ):
        raise RuntimeError("Analysis audits exist; archive data before an explicitly planned downgrade")
    for name in ("imported_at", "result_version", "result", "cancel_sent_at", "last_attempt_at"):
        op.drop_column("agent_analysis_requests", name)
    op.drop_constraint("audit_event_type", "audit_events", type_="check")
    op.create_check_constraint(
        "audit_event_type", "audit_events", values_constraint("event_type", OLD_AUDIT_TYPES)
    )
    for name, column, table in (
        ("work_order_status", "status", "work_orders"),
        ("audit_from_status", "from_status", "audit_events"),
        ("audit_to_status", "to_status", "audit_events"),
    ):
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, values_constraint(column, OLD_STATUSES))
