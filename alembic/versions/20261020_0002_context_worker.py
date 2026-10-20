"""Context Worker lease fencing and bounded retry metadata.

Revision ID: 20261020_0002
Revises: 20261019_0001
"""

from alembic import op
import sqlalchemy as sa


revision = "20261020_0002"
down_revision = "20261019_0001"
branch_labels = None
depends_on = None

OLD_AUDIT_TYPES = (
    "work_order.created", "root_cause_event.received", "work_order.status_changed",
    "work_order.manual_triggered", "work_order.retry_requested", "work_order.cancellation_requested",
)
NEW_AUDIT_TYPES = (
    "worker.claimed", "worker.lease_renewed", "worker.lease_recovered",
    "worker.retry_scheduled", "worker.failed", "worker.demo_completed",
)


def audit_constraint(values: tuple[str, ...]) -> str:
    return "event_type IN (" + ", ".join(repr(value) for value in values) + ")"


def upgrade() -> None:
    op.add_column("work_orders", sa.Column("auto_retry_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("work_orders", sa.Column("queue_name", sa.String(64), nullable=False, server_default="context"))
    op.add_column("work_orders", sa.Column("lease_generation", sa.BigInteger(), nullable=False, server_default="0"))
    op.add_column("work_orders", sa.Column("lease_handler", sa.String(128), nullable=True))
    op.add_column("work_orders", sa.Column("lease_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("work_orders", sa.Column("processing_deadline_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("work_orders", sa.Column("last_error_code", sa.String(128), nullable=True))
    op.create_check_constraint("ck_work_orders_auto_retry_nonnegative", "work_orders", "auto_retry_count >= 0")
    op.create_check_constraint("ck_work_orders_generation_nonnegative", "work_orders", "lease_generation >= 0")
    op.create_index("ix_work_orders_queue_due", "work_orders", ["queue_name", "status", "next_run_at"])
    op.drop_constraint("audit_event_type", "audit_events", type_="check")
    op.create_check_constraint("audit_event_type", "audit_events", audit_constraint(OLD_AUDIT_TYPES + NEW_AUDIT_TYPES))


def downgrade() -> None:
    # Never delete/rewrite immutable Worker audits merely to satisfy the old enum.
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM audit_events WHERE event_type LIKE 'worker.%')")):
        raise RuntimeError("PR2 Worker audits exist; archive data before an explicitly planned downgrade")
    op.drop_constraint("audit_event_type", "audit_events", type_="check")
    op.create_check_constraint("audit_event_type", "audit_events", audit_constraint(OLD_AUDIT_TYPES))
    op.drop_index("ix_work_orders_queue_due", table_name="work_orders")
    op.drop_constraint("ck_work_orders_generation_nonnegative", "work_orders", type_="check")
    op.drop_constraint("ck_work_orders_auto_retry_nonnegative", "work_orders", type_="check")
    for name in ("last_error_code", "processing_deadline_at", "lease_started_at", "lease_handler",
                 "lease_generation", "queue_name", "auto_retry_count"):
        op.drop_column("work_orders", name)
