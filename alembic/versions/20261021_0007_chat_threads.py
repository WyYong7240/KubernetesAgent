"""Chat sessions keyed by the client thread id.

Revision ID: 20261021_0007
Revises: 20261021_0006
"""

from alembic import op
import sqlalchemy as sa


revision = "20261021_0007"
down_revision = "20261021_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_sessions", sa.Column("external_thread_id", sa.String(length=128), nullable=True))
    op.create_index(
        "uq_agent_sessions_chat_thread",
        "agent_sessions",
        ["external_thread_id"],
        unique=True,
        postgresql_where=sa.text("session_type = 'chat'"),
    )


def downgrade() -> None:
    op.drop_index("uq_agent_sessions_chat_thread", table_name="agent_sessions")
    op.drop_column("agent_sessions", "external_thread_id")
