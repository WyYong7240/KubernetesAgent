"""PR11 durable health observation and single-attempt linked compensation."""
from alembic import op
import sqlalchemy as sa

revision="20261031_0014"
down_revision="20261031_0013"
branch_labels=None
depends_on=None


def upgrade():
    op.create_table("verification_runs",
        sa.Column("id",sa.Uuid(),primary_key=True),
        sa.Column("execution_id",sa.Uuid(),sa.ForeignKey("execution_runs.id"),unique=True,nullable=False),
        sa.Column("binding",sa.JSON(),nullable=False),sa.Column("status",sa.String(32),nullable=False),
        sa.Column("next_sample_at",sa.DateTime(timezone=True),nullable=False),
        sa.Column("deadline",sa.DateTime(timezone=True),nullable=False),
        sa.Column("started_at",sa.DateTime(timezone=True),nullable=False),
        sa.Column("lease_token",sa.Uuid()),sa.Column("lease_expires_at",sa.DateTime(timezone=True)),
        sa.Column("generation",sa.Integer(),nullable=False),sa.Column("compensation_attempts",sa.Integer(),nullable=False),
        sa.Column("recovery",sa.JSON(),nullable=False),sa.Column("result",sa.JSON(),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.CheckConstraint("status IN ('OBSERVING','COMPENSATING','SUBMITTING','ROLLBACK_OBSERVING','COMPLETE','ESCALATED')",name="ck_verification_status"),
        sa.CheckConstraint("compensation_attempts BETWEEN 0 AND 1 AND generation >= 0",name="ck_verification_counts"))
    op.create_index("ix_verification_runs_next_sample_at","verification_runs",["next_sample_at"])
    op.execute("""CREATE FUNCTION pr11_protect_verification() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
        IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'Verification history is immutable'; END IF;
        IF ROW(NEW.id,NEW.execution_id,NEW.binding::text,NEW.created_at) IS DISTINCT FROM
           ROW(OLD.id,OLD.execution_id,OLD.binding::text,OLD.created_at)
        THEN RAISE EXCEPTION 'Verification binding is immutable'; END IF;
        IF NEW.compensation_attempts < OLD.compensation_attempts THEN
            RAISE EXCEPTION 'Compensation budget cannot be reset'; END IF;
        RETURN NEW; END $$""")
    op.execute("CREATE TRIGGER pr11_verification_identity BEFORE UPDATE OR DELETE ON verification_runs FOR EACH ROW EXECUTE FUNCTION pr11_protect_verification()")
    op.execute("CREATE TRIGGER pr11_verification_no_truncate BEFORE TRUNCATE ON verification_runs FOR EACH STATEMENT EXECUTE FUNCTION pr7_reject_audit_mutation()")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM verification_runs)")):
        raise RuntimeError("Verification history exists; explicit data migration required")
    op.drop_table("verification_runs")
    op.execute("DROP FUNCTION pr11_protect_verification()")
