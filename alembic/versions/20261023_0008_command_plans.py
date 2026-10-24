"""PR6 immutable command plans and policy audit events.
Revision ID: 20261023_0008
Revises: 20261021_0007
"""
from alembic import op
import sqlalchemy as sa

revision = "20261023_0008"
down_revision = "20261021_0007"
branch_labels = None
depends_on = None
PREVIOUS = ('work_order.created', 'root_cause_event.received', 'work_order.status_changed', 'work_order.manual_triggered', 'work_order.retry_requested', 'work_order.cancellation_requested', 'worker.claimed', 'worker.lease_renewed', 'worker.lease_recovered', 'worker.retry_scheduled', 'worker.failed', 'worker.demo_completed', 'context.collected', 'analysis.submitted', 'analysis.completed', 'analysis.failed', 'analysis.canceled', 'analysis.reanalysis_requested')
CURRENT = PREVIOUS + ("plan.validated", "plan.ready")


def audit_check(values):
    return "event_type IN (" + ", ".join(repr(v) for v in values) + ")"


def upgrade():
    op.create_table("command_plans",
        sa.Column("id", sa.Uuid(), nullable=False, primary_key=True),
        sa.Column("work_order_id", sa.Uuid(), sa.ForeignKey("work_orders.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("candidate_index", sa.Integer(), nullable=False),
        sa.Column("analysis_generation", sa.Integer(), nullable=False),
        sa.Column("accepted", sa.Boolean(), nullable=False),
        sa.Column("intent", sa.String(16), nullable=False),
        sa.Column("plan_hash", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("work_order_id", "version", name="uq_command_plans_order_version"),
        sa.UniqueConstraint("run_id", "candidate_index", name="uq_command_plans_run_candidate"),
        sa.CheckConstraint("version >= 1 AND candidate_index >= 0 AND analysis_generation >= 1", name="ck_command_plans_positive"),
        sa.CheckConstraint("intent IN ('query', 'change', 'unknown')", name="ck_command_plans_intent"),
    )
    op.create_index("ix_command_plans_work_order_id", "command_plans", ["work_order_id"])
    op.drop_constraint("audit_event_type", "audit_events", type_="check")
    op.create_check_constraint("audit_event_type", "audit_events", audit_check(CURRENT))
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION reject_command_plan_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'command plans are immutable; append a new version'; END; $$""")
        op.execute("""CREATE TRIGGER command_plans_immutable BEFORE UPDATE OR DELETE ON command_plans
        FOR EACH ROW EXECUTE FUNCTION reject_command_plan_mutation()""")


def downgrade():
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM command_plans)")) or connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM audit_events WHERE event_type IN ('plan.validated', 'plan.ready'))")):
        raise RuntimeError("Plan history exists; archive data before an explicitly planned downgrade")
    if connection.dialect.name == "postgresql":
        op.execute("DROP TRIGGER command_plans_immutable ON command_plans")
        op.execute("DROP FUNCTION reject_command_plan_mutation()")
    op.drop_table("command_plans")
    op.drop_constraint("audit_event_type", "audit_events", type_="check")
    op.create_check_constraint("audit_event_type", "audit_events", audit_check(PREVIOUS))
