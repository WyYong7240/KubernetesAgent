"""PR10 durable execution queue, target mutex and append-only execution ledger."""
from alembic import op
import sqlalchemy as sa

revision = "20261031_0013"
down_revision = "20261030_0012"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("execution_runs",
        sa.Column("id",sa.Uuid(),primary_key=True),
        sa.Column("request_key",sa.Uuid(),unique=True,nullable=False),
        sa.Column("work_order_id",sa.Uuid(),sa.ForeignKey("work_orders.id"),nullable=False),
        sa.Column("approval_id",sa.Uuid(),sa.ForeignKey("approval_requests.id"),unique=True,nullable=False),
        sa.Column("binding",sa.JSON(),nullable=False),sa.Column("input_hash",sa.String(64),nullable=False),
        sa.Column("cluster",sa.String(128),nullable=False),sa.Column("namespace",sa.String(63),nullable=False),
        sa.Column("target_name",sa.String(253),nullable=False),sa.Column("target_uid",sa.String(128),nullable=False),
        sa.Column("status",sa.String(32),nullable=False),sa.Column("active",sa.Boolean(),nullable=False),
        sa.Column("generation",sa.Integer(),nullable=False),sa.Column("sequence",sa.Integer(),nullable=False),
        sa.Column("lease_token",sa.Uuid()),sa.Column("lease_expires_at",sa.DateTime(timezone=True)),
        sa.Column("error_code",sa.String(128)),
        sa.Column("created_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.CheckConstraint("status IN ('QUEUED','PRECHECK','SUBMITTING','APPLIED','REJECTED','CANCELED','UNKNOWN','ESCALATED')",name="ck_execution_status"),
        sa.CheckConstraint("generation >= 0 AND sequence >= 0",name="ck_execution_counts"))
    op.create_index("uq_execution_target_name","execution_runs",["cluster","namespace","target_name"],unique=True,postgresql_where=sa.text("active"))
    op.create_index("uq_execution_target_uid","execution_runs",["cluster","target_uid"],unique=True,postgresql_where=sa.text("active"))
    op.create_table("execution_events",
        sa.Column("id",sa.Uuid(),primary_key=True),
        sa.Column("execution_id",sa.Uuid(),sa.ForeignKey("execution_runs.id"),nullable=False),
        sa.Column("sequence",sa.Integer(),nullable=False),sa.Column("action",sa.String(32),nullable=False),
        sa.Column("payload",sa.JSON(),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.UniqueConstraint("execution_id","sequence",name="uq_execution_event_sequence"))
    op.execute("CREATE TRIGGER pr10_execution_events_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON execution_events FOR EACH STATEMENT EXECUTE FUNCTION pr7_reject_audit_mutation()")
    op.execute("""CREATE FUNCTION pr10_protect_execution() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
        IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'Execution history is immutable'; END IF;
        IF ROW(NEW.id,NEW.request_key,NEW.work_order_id,NEW.approval_id,NEW.binding::text,NEW.input_hash,
               NEW.cluster,NEW.namespace,NEW.target_name,NEW.target_uid,NEW.created_at)
           IS DISTINCT FROM
           ROW(OLD.id,OLD.request_key,OLD.work_order_id,OLD.approval_id,OLD.binding::text,OLD.input_hash,
               OLD.cluster,OLD.namespace,OLD.target_name,OLD.target_uid,OLD.created_at)
        THEN RAISE EXCEPTION 'Execution binding is immutable'; END IF;
        RETURN NEW; END $$""")
    op.execute("CREATE TRIGGER pr10_execution_identity BEFORE UPDATE OR DELETE ON execution_runs FOR EACH ROW EXECUTE FUNCTION pr10_protect_execution()")
    op.execute("CREATE TRIGGER pr10_execution_no_truncate BEFORE TRUNCATE ON execution_runs FOR EACH STATEMENT EXECUTE FUNCTION pr7_reject_audit_mutation()")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM execution_runs)")):
        raise RuntimeError("Execution history exists; explicit data migration required")
    op.drop_table("execution_events")
    op.drop_table("execution_runs")
    op.execute("DROP FUNCTION pr10_protect_execution()")
