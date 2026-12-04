"""PR9 immutable approvals/events and restricted state projection."""
from alembic import op
import sqlalchemy as sa

revision = "20261030_0012"
down_revision = "20261027_0011"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("approval_requests",
        sa.Column("id",sa.Uuid(),primary_key=True),
        sa.Column("request_key",sa.Uuid(),unique=True,nullable=False),
        sa.Column("work_order_id",sa.Uuid(),sa.ForeignKey("work_orders.id",ondelete="RESTRICT"),nullable=False),
        sa.Column("plan_id",sa.Uuid(),sa.ForeignKey("command_plans.id",ondelete="RESTRICT"),nullable=False),
        sa.Column("validation_id",sa.Uuid(),sa.ForeignKey("validation_requests.id",ondelete="RESTRICT"),unique=True,nullable=False),
        sa.Column("binding",sa.JSON(),nullable=False),sa.Column("binding_hash",sa.String(64),nullable=False),
        sa.Column("requester",sa.JSON(),nullable=False),sa.Column("reason",sa.String(1000),nullable=False),
        sa.Column("input_hash",sa.String(64),nullable=False),sa.Column("expires_at",sa.DateTime(timezone=True),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()))
    op.create_table("approval_events",
        sa.Column("id",sa.Uuid(),primary_key=True),
        sa.Column("approval_id",sa.Uuid(),sa.ForeignKey("approval_requests.id",ondelete="RESTRICT"),nullable=False),
        sa.Column("sequence",sa.Integer(),nullable=False),sa.Column("request_key",sa.Uuid(),unique=True,nullable=False),
        sa.Column("action",sa.String(32),nullable=False),sa.Column("actor",sa.JSON(),nullable=False),
        sa.Column("reason",sa.String(1000),nullable=False),sa.Column("input_hash",sa.String(64),nullable=False),
        sa.Column("previous_state",sa.String(32),nullable=False),sa.Column("effective_state",sa.String(32),nullable=False),
        sa.Column("resulting_control_revision",sa.Integer(),nullable=False),sa.Column("observation",sa.JSON(),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.UniqueConstraint("approval_id","sequence",name="uq_approval_sequence"),
        sa.CheckConstraint("sequence >= 1 AND resulting_control_revision >= 1",name="ck_approval_event_counts"),
        sa.CheckConstraint("action IN ('REQUESTED','APPROVED','REJECTED','WITHDRAWN','REVOKED','EXPIRED','INVALIDATED')",name="ck_approval_event_action"))
    op.create_table("approval_states",
        sa.Column("approval_id",sa.Uuid(),sa.ForeignKey("approval_requests.id",ondelete="RESTRICT"),primary_key=True),
        sa.Column("work_order_id",sa.Uuid(),sa.ForeignKey("work_orders.id",ondelete="RESTRICT"),nullable=False),
        sa.Column("state",sa.String(32),nullable=False),sa.Column("last_sequence",sa.Integer(),nullable=False),
        sa.Column("closed_at",sa.DateTime(timezone=True)),
        sa.CheckConstraint("state IN ('PENDING','APPROVED','REJECTED','WITHDRAWN','REVOKED','EXPIRED','INVALIDATED')",name="ck_approval_state"),
        sa.CheckConstraint("last_sequence >= 1",name="ck_approval_state_sequence"))
    op.create_index("uq_approval_open_order","approval_states",["work_order_id"],unique=True,
        postgresql_where=sa.text("closed_at IS NULL"))
    for table in ("approval_requests","approval_events"):
        op.execute(f"CREATE TRIGGER pr9_{table}_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION pr7_reject_audit_mutation()")
    op.execute("""CREATE FUNCTION pr9_protect_state() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
        IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'Approval history is immutable'; END IF;
        IF ROW(NEW.approval_id, NEW.work_order_id) IS DISTINCT FROM ROW(OLD.approval_id, OLD.work_order_id)
        THEN RAISE EXCEPTION 'Approval identity is immutable'; END IF;
        RETURN NEW;
        END $$""")
    op.execute("CREATE TRIGGER pr9_state_identity BEFORE UPDATE OR DELETE ON approval_states FOR EACH ROW EXECUTE FUNCTION pr9_protect_state()")
    op.execute("CREATE TRIGGER pr9_state_no_truncate BEFORE TRUNCATE ON approval_states FOR EACH STATEMENT EXECUTE FUNCTION pr7_reject_audit_mutation()")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM approval_requests)")):
        raise RuntimeError("Approval history exists; explicit data migration required")
    op.drop_table("approval_states")
    op.drop_table("approval_events")
    op.drop_table("approval_requests")
    op.execute("DROP FUNCTION pr9_protect_state()")
