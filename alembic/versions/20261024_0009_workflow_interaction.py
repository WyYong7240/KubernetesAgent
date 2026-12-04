"""PR6A workflow controls, stable Session binding and policy revisions."""
from alembic import op
import sqlalchemy as sa

revision = "20261024_0009"
down_revision = "20261023_0008"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("work_orders", sa.Column("control_mode", sa.String(16), nullable=False, server_default="manual"))
    op.add_column("work_orders", sa.Column("control_revision", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("work_orders", sa.Column("mode_source", sa.String(32), nullable=False, server_default="event"))
    op.add_column("work_orders", sa.Column("agent_session_id", sa.String(128), nullable=True))
    # Preserve existing automatic intake without promoting manual orders.
    op.execute("UPDATE work_orders SET control_mode='automatic' WHERE automation_mode='auto_triage'")
    op.create_check_constraint("ck_work_orders_control_mode", "work_orders", "control_mode IN ('manual', 'automatic')")
    op.create_check_constraint("ck_work_orders_control_revision", "work_orders", "control_revision >= 1")
    op.add_column("agent_analysis_requests", sa.Column("human_requested", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.drop_constraint("uq_analysis_requests_work_order_generation", "agent_analysis_requests", type_="unique")
    op.create_index("uq_analysis_requests_plan_generation", "agent_analysis_requests",
        ["work_order_id", "analysis_generation"], unique=True,
        postgresql_where=sa.text("coalesce(input_payload->>'task_type', 'diagnose_and_plan') <> 'discussion'"))
    op.create_table("workflow_policies",
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("default_mode", sa.String(32), nullable=False),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("reason", sa.String(1000), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))


def downgrade():
    connection = op.get_bind()
    used = connection.scalar(sa.text("""SELECT EXISTS (SELECT 1 FROM workflow_policies)
        OR EXISTS (SELECT 1 FROM agent_analysis_requests WHERE human_requested OR input_payload->>'task_type'='discussion')
        OR EXISTS (SELECT 1 FROM work_orders WHERE control_revision > 1 OR agent_session_id IS NOT NULL
            OR mode_source NOT IN ('event','system_default')
            OR (automation_mode='manual_only' AND status NOT IN ('WAITING_MANUAL','QUEUED','CANCELED','FAILED','ESCALATED')))
        """))
    if used:
        raise RuntimeError("PR6A interaction history exists; downgrade requires an explicit data migration")
    op.drop_table("workflow_policies")
    op.drop_index("uq_analysis_requests_plan_generation", table_name="agent_analysis_requests")
    op.create_unique_constraint("uq_analysis_requests_work_order_generation", "agent_analysis_requests", ["work_order_id", "analysis_generation"])
    op.drop_column("agent_analysis_requests", "human_requested")
    op.drop_constraint("ck_work_orders_control_mode", "work_orders", type_="check")
    op.drop_constraint("ck_work_orders_control_revision", "work_orders", type_="check")
    for name in ("agent_session_id", "mode_source", "control_revision", "control_mode"):
        op.drop_column("work_orders", name)
