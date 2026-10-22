"""Explicit re-analysis audit event.

Revision ID: 20261021_0006
Revises: 20261021_0005
"""

from alembic import op
import sqlalchemy as sa


revision = "20261021_0006"
down_revision = "20261021_0005"
branch_labels = None
depends_on = None


PREVIOUS_AUDIT_TYPES = (
    "work_order.created", "root_cause_event.received", "work_order.status_changed",
    "work_order.manual_triggered", "work_order.retry_requested", "work_order.cancellation_requested",
    "worker.claimed", "worker.lease_renewed", "worker.lease_recovered",
    "worker.retry_scheduled", "worker.failed", "worker.demo_completed",
    "context.collected",
    "analysis.submitted", "analysis.completed", "analysis.failed", "analysis.canceled",
)
NEW_AUDIT_TYPES = PREVIOUS_AUDIT_TYPES + ("analysis.reanalysis_requested",)


def audit_constraint(values: tuple[str, ...]) -> str:
    return "event_type IN (" + ", ".join(repr(value) for value in values) + ")"


def upgrade() -> None:
    op.drop_constraint("audit_event_type", "audit_events", type_="check")
    op.create_check_constraint("audit_event_type", "audit_events", audit_constraint(NEW_AUDIT_TYPES))


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM audit_events WHERE event_type = 'analysis.reanalysis_requested')")
    ):
        raise RuntimeError("Re-analysis audits exist; archive data before an explicitly planned downgrade")
    op.drop_constraint("audit_event_type", "audit_events", type_="check")
    op.create_check_constraint("audit_event_type", "audit_events", audit_constraint(PREVIOUS_AUDIT_TYPES))
