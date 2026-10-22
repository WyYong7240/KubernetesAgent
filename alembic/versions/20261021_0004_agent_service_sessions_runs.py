"""Agent-service sessions, messages and durable analysis runs.

Revision ID: 20261021_0004
Revises: 20261021_0003
"""

from alembic import op
import sqlalchemy as sa


revision = "20261021_0004"
down_revision = "20261021_0003"
branch_labels = None
depends_on = None


agent_session_type = sa.Enum(
    "chat", "work_order", name="agent_session_type", native_enum=False, create_constraint=True
)
agent_message_role = sa.Enum(
    "system", "user", "assistant", "tool", name="agent_message_role", native_enum=False, create_constraint=True
)
analysis_run_status = sa.Enum(
    "QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELED",
    name="analysis_run_status", native_enum=False, create_constraint=True,
)


def upgrade() -> None:
    # PR4 wrote analysis_generation=0 for the first round; the PR2 gateway contract
    # requires >= 1, so align existing rows before the agent service starts reading them.
    op.execute(
        "UPDATE agent_analysis_requests SET analysis_generation = 1 WHERE analysis_generation = 0"
    )
    op.execute(
        "UPDATE work_orders SET analysis_generation = 1 "
        "WHERE analysis_generation = 0 AND EXISTS ("
        "SELECT 1 FROM agent_analysis_requests r WHERE r.work_order_id = work_orders.id)"
    )

    op.create_table(
        "agent_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_type", agent_session_type, nullable=False),
        sa.Column("work_order_id", sa.Uuid(), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint(
            "(session_type = 'work_order' AND work_order_id IS NOT NULL) OR "
            "(session_type = 'chat' AND work_order_id IS NULL)",
            name="ck_agent_sessions_type_binding",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_agent_sessions_work_order",
        "agent_sessions",
        ["work_order_id"],
        unique=True,
        postgresql_where=sa.text("work_order_id IS NOT NULL"),
    )

    op.create_table(
        "agent_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("role", agent_message_role, nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("sequence >= 1", name="ck_agent_messages_sequence_positive"),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id", "sequence", name="uq_agent_messages_session_sequence"),
    )
    op.create_index("ix_agent_messages_session_created", "agent_messages", ["session_id", "created_at"])

    op.create_table(
        "analysis_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("work_order_id", sa.Uuid(), nullable=False),
        sa.Column("status", analysis_run_status, server_default="QUEUED", nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("analysis_generation", sa.Integer(), nullable=False),
        sa.Column("context_version", sa.Integer(), nullable=False),
        sa.Column("context_hash", sa.String(length=64), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("input_request", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("output_version", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("attempts >= 0", name="ck_analysis_runs_attempts_nonnegative"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_analysis_runs_attempt_nonnegative"),
        sa.CheckConstraint("analysis_generation >= 1", name="ck_analysis_runs_generation_positive"),
        sa.CheckConstraint("context_version >= 1", name="ck_analysis_runs_context_version_positive"),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_analysis_runs_running_session",
        "analysis_runs",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("status = 'RUNNING'"),
    )
    op.create_index("ix_analysis_runs_status_created", "analysis_runs", ["status", "created_at"])
    op.create_index("ix_analysis_runs_lease_expires", "analysis_runs", ["lease_expires_at"])


def downgrade() -> None:
    op.drop_index("ix_analysis_runs_lease_expires", table_name="analysis_runs")
    op.drop_index("ix_analysis_runs_status_created", table_name="analysis_runs")
    op.drop_index("uq_analysis_runs_running_session", table_name="analysis_runs")
    op.drop_table("analysis_runs")
    op.drop_index("ix_agent_messages_session_created", table_name="agent_messages")
    op.drop_table("agent_messages")
    op.drop_index("uq_agent_sessions_work_order", table_name="agent_sessions")
    op.drop_table("agent_sessions")
    # The generation data fix is intentionally not reverted: generation 1 is the
    # correct first round for PR4 outbox rows and downgrading cannot restore 0 safely.
