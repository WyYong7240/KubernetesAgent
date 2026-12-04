"""PR12 approval-preserving service batches."""
from alembic import op
import sqlalchemy as sa

revision = "20261105_0015"
down_revision = "20261031_0014"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("rollouts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("request_key", sa.Uuid(), unique=True, nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("binding", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('RUNNING','PAUSED','COMPLETE')", name="ck_rollout_status"),
        sa.CheckConstraint("revision >= 1", name="ck_rollout_revision"))
    op.create_table("rollout_members",
        sa.Column("work_order_id", sa.Uuid(), sa.ForeignKey("work_orders.id"), primary_key=True),
        sa.Column("rollout_id", sa.Uuid(), sa.ForeignKey("rollouts.id"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), sa.ForeignKey("execution_runs.id"), unique=True),
        sa.UniqueConstraint("rollout_id", "position", name="uq_rollout_position"),
        sa.CheckConstraint("position >= 0", name="ck_rollout_position"))
    op.execute("""CREATE FUNCTION pr12_protect_rollout() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
        IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'Rollout history is immutable'; END IF;
        IF TG_TABLE_NAME = 'rollouts' THEN
          IF ROW(NEW.id,NEW.request_key,NEW.input_hash,NEW.binding::text,NEW.created_at) IS DISTINCT FROM
             ROW(OLD.id,OLD.request_key,OLD.input_hash,OLD.binding::text,OLD.created_at)
             OR NEW.revision < OLD.revision THEN RAISE EXCEPTION 'Rollout binding is immutable'; END IF;
        ELSE
          IF ROW(NEW.work_order_id,NEW.rollout_id,NEW.position) IS DISTINCT FROM
             ROW(OLD.work_order_id,OLD.rollout_id,OLD.position)
             OR (OLD.execution_id IS NOT NULL AND NEW.execution_id IS DISTINCT FROM OLD.execution_id)
          THEN RAISE EXCEPTION 'Rollout membership is immutable'; END IF;
          IF NEW.execution_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM execution_runs WHERE id=NEW.execution_id AND work_order_id=NEW.work_order_id)
          THEN RAISE EXCEPTION 'Execution must belong to rollout member'; END IF;
        END IF;
        RETURN NEW; END $$""")
    for table in ("rollouts", "rollout_members"):
        op.execute(f"CREATE TRIGGER pr12_{table}_identity BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION pr12_protect_rollout()")
        op.execute(f"CREATE TRIGGER pr12_{table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION pr7_reject_audit_mutation()")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM rollouts)")):
        raise RuntimeError("Rollout history exists; explicit data migration required")
    op.drop_table("rollout_members")
    op.drop_table("rollouts")
    op.execute("DROP FUNCTION pr12_protect_rollout()")
