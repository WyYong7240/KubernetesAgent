"""PR8 durable validation requests and immutable reports."""
from alembic import op
import sqlalchemy as sa

revision = "20261027_0011"
down_revision = "20261024_0010"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("validation_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("request_key", sa.Uuid(), nullable=False, unique=True),
        sa.Column("work_order_id", sa.Uuid(), sa.ForeignKey("work_orders.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("plan_id", sa.Uuid(), sa.ForeignKey("command_plans.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("binding", sa.JSON(), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("reason", sa.String(1000), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("human_requested", sa.Boolean(), nullable=False),
        sa.Column("control_revision", sa.Integer(), nullable=False),
        sa.Column("start_key", sa.Uuid(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(128), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("stage IN ('sandbox', 'dry_run')", name="ck_validation_stage"),
        sa.CheckConstraint("status IN ('QUEUED','RUNNING','WAITING_DRY_RUN','BLOCKED','FAILED','PASSED','WITHDRAWN','EXPIRED')", name="ck_validation_status"),
        sa.CheckConstraint("attempts >= 0 AND control_revision >= 1", name="ck_validation_counts"))
    op.create_index("ix_validation_queue", "validation_requests", ["status", "created_at"])
    op.create_index("uq_validation_active_order", "validation_requests", ["work_order_id"], unique=True,
        postgresql_where=sa.text("status NOT IN ('WITHDRAWN','EXPIRED')"),
        sqlite_where=sa.text("status NOT IN ('WITHDRAWN','EXPIRED')"))
    op.create_table("validation_reports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("validation_id", sa.Uuid(), sa.ForeignKey("validation_requests.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("validation_id", "attempt", name="uq_validation_report_attempt"),
        sa.CheckConstraint("attempt >= 1", name="ck_validation_report_attempt"),
        sa.CheckConstraint("stage IN ('sandbox','dry_run')", name="ck_validation_report_stage"),
        sa.CheckConstraint("outcome IN ('passed','failed','unavailable')", name="ck_validation_report_outcome"))
    op.execute("CREATE TRIGGER pr8_reports_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON validation_reports "
        "FOR EACH STATEMENT EXECUTE FUNCTION pr7_reject_audit_mutation()")
    op.execute("""CREATE FUNCTION pr8_protect_validation_binding() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
        IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'Validation history is immutable'; END IF;
        IF ROW(NEW.id, NEW.request_key, NEW.work_order_id, NEW.plan_id, NEW.binding::jsonb,
               NEW.actor_id, NEW.reason, NEW.expires_at, NEW.created_at)
           IS DISTINCT FROM
           ROW(OLD.id, OLD.request_key, OLD.work_order_id, OLD.plan_id, OLD.binding::jsonb,
               OLD.actor_id, OLD.reason, OLD.expires_at, OLD.created_at)
        THEN RAISE EXCEPTION 'Validation binding is immutable'; END IF;
        RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER pr8_binding_immutable BEFORE UPDATE OR DELETE ON validation_requests "
        "FOR EACH ROW EXECUTE FUNCTION pr8_protect_validation_binding()")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM validation_requests)")):
        raise RuntimeError("Validation history exists; downgrade requires an explicit data migration")
    op.drop_table("validation_reports")
    op.drop_table("validation_requests")
    op.execute("DROP FUNCTION pr8_protect_validation_binding()")
