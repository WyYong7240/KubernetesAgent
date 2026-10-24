"""PR7 local identities, sessions, replay receipts and append-only audits."""
from alembic import op
import sqlalchemy as sa

revision = "20261024_0010"
down_revision = "20261024_0009"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("auth_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("credential_version", sa.String(64), nullable=False),
        sa.Column("csrf_token", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False))
    op.create_table("login_throttles",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("blocked_until", sa.DateTime(timezone=True), nullable=True))
    op.execute("INSERT INTO login_throttles (id, failures) VALUES ('local', 0)")
    op.create_table("security_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=True),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_table("ingress_receipts",
        sa.Column("request_id", sa.String(64), primary_key=True),
        sa.Column("body_hash", sa.String(64), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.add_column("agent_sessions", sa.Column("owner_id", sa.String(128), nullable=True))
    op.add_column("agent_sessions", sa.Column("authorized_scope", sa.JSON(), nullable=True))
    op.drop_index("uq_agent_sessions_chat_thread", table_name="agent_sessions")
    op.create_index("uq_agent_sessions_chat_thread", "agent_sessions", ["owner_id", "external_thread_id"],
        unique=True, postgresql_where=sa.text("session_type = 'chat'"), sqlite_where=sa.text("session_type = 'chat'"))
    # Restore scope for existing work-order sessions from the newest accepted run.
    op.execute("""UPDATE agent_sessions s SET authorized_scope = (
        SELECT r.input_request->'authorized_scope' FROM analysis_runs r
        WHERE r.session_id=s.id ORDER BY r.created_at DESC, r.id DESC LIMIT 1)
        WHERE s.session_type='work_order'""")
    op.execute("""CREATE FUNCTION pr7_reject_audit_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'Audit records are append-only'; END $$""")
    for table in ("audit_events", "security_events", "workflow_policies"):
        op.execute(f"CREATE TRIGGER pr7_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON {table} "
                   "FOR EACH STATEMENT EXECUTE FUNCTION pr7_reject_audit_mutation()")


def downgrade():
    connection = op.get_bind()
    if connection.scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM security_events)
        OR EXISTS(SELECT 1 FROM auth_sessions) OR EXISTS(SELECT 1 FROM ingress_receipts)
        OR EXISTS(SELECT 1 FROM agent_sessions WHERE owner_id IS NOT NULL)""")):
        raise RuntimeError("PR7 identity history exists; downgrade requires an explicit data migration")
    for table in ("audit_events", "security_events", "workflow_policies"):
        op.execute(f"DROP TRIGGER pr7_append_only ON {table}")
    op.execute("DROP FUNCTION pr7_reject_audit_mutation()")
    op.drop_index("uq_agent_sessions_chat_thread", table_name="agent_sessions")
    op.create_index("uq_agent_sessions_chat_thread", "agent_sessions", ["external_thread_id"], unique=True,
                    postgresql_where=sa.text("session_type = 'chat'"), sqlite_where=sa.text("session_type = 'chat'"))
    op.drop_column("agent_sessions", "authorized_scope")
    op.drop_column("agent_sessions", "owner_id")
    for table in ("ingress_receipts", "security_events", "login_throttles", "auth_sessions"):
        op.drop_table(table)
