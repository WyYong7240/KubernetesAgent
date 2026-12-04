from sqlalchemy import text

UNSAFE_IDENTITY_SQL = """current_user <> session_user OR
    EXISTS(SELECT 1 FROM pg_roles WHERE rolname=current_user
        AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls))
    OR has_schema_privilege(current_schema(), 'CREATE')
    OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=current_schema()
        AND c.relname IN ('audit_events','security_events','workflow_policies','command_plans','validation_reports','approval_requests','approval_events','execution_events')
        AND (pg_has_role(current_user,c.relowner,'MEMBER')
            OR has_table_privilege(c.oid,'UPDATE') OR has_table_privilege(c.oid,'DELETE')
            OR has_table_privilege(c.oid,'TRUNCATE') OR has_table_privilege(c.oid,'TRIGGER')))
    OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=current_schema() AND c.relname IN ('validation_requests','approval_states','execution_runs','verification_runs','rollouts','rollout_members')
        AND (pg_has_role(current_user,c.relowner,'MEMBER') OR has_table_privilege(c.oid,'DELETE')
            OR has_table_privilege(c.oid,'TRUNCATE') OR has_table_privilege(c.oid,'TRIGGER')))
    OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=current_schema() AND c.relname='approval_states'
        AND (has_column_privilege(c.oid,'approval_id','UPDATE') OR has_column_privilege(c.oid,'work_order_id','UPDATE')))"""


async def validate_runtime_database(engine):
    """Reject runtime credentials that can bypass append-only audit grants."""
    if engine.dialect.name != "postgresql":
        raise ValueError("Local authenticated deployment requires PostgreSQL")
    async with engine.connect() as connection:
        unsafe = await connection.scalar(text("SELECT " + UNSAFE_IDENTITY_SQL + """
            OR to_regclass('auth_sessions') IS NULL
            OR to_regclass('security_events') IS NULL
            OR to_regclass('ingress_receipts') IS NULL
            OR to_regclass('validation_requests') IS NULL
            OR to_regclass('validation_reports') IS NULL
            OR to_regclass('approval_requests') IS NULL
            OR to_regclass('approval_events') IS NULL
            OR to_regclass('approval_states') IS NULL
            OR to_regclass('execution_runs') IS NULL
            OR to_regclass('execution_events') IS NULL
            OR to_regclass('verification_runs') IS NULL
            OR to_regclass('rollouts') IS NULL
            OR to_regclass('rollout_members') IS NULL
            OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=current_schema() AND c.relname='rollouts'
                AND (has_column_privilege(c.oid,'binding','UPDATE') OR has_column_privilege(c.oid,'input_hash','UPDATE')))
            OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=current_schema() AND c.relname='rollout_members'
                AND (has_column_privilege(c.oid,'work_order_id','UPDATE') OR has_column_privilege(c.oid,'rollout_id','UPDATE')
                     OR has_column_privilege(c.oid,'position','UPDATE')))
            OR (SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=current_schema()
                AND t.tgenabled='O' AND t.tgname IN ('pr12_rollouts_identity','pr12_rollouts_no_truncate',
                    'pr12_rollout_members_identity','pr12_rollout_members_no_truncate')) <> 4
            OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=current_schema() AND c.relname='verification_runs'
                AND (has_column_privilege(c.oid,'binding','UPDATE') OR has_column_privilege(c.oid,'execution_id','UPDATE')))
            OR (SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=current_schema()
                AND t.tgenabled='O' AND t.tgname IN ('pr11_verification_identity','pr11_verification_no_truncate')) <> 2
            OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=current_schema() AND c.relname='execution_runs'
                AND (has_column_privilege(c.oid,'binding','UPDATE') OR has_column_privilege(c.oid,'approval_id','UPDATE')
                     OR has_column_privilege(c.oid,'target_uid','UPDATE')))
            OR (SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=current_schema()
                AND t.tgenabled='O' AND t.tgname IN ('pr10_execution_events_append_only',
                    'pr10_execution_identity','pr10_execution_no_truncate')) <> 3
            OR (SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=current_schema()
                AND t.tgenabled='O' AND t.tgname IN ('pr9_approval_requests_append_only',
                    'pr9_approval_events_append_only','pr9_state_identity','pr9_state_no_truncate')) <> 4
        """))
        if unsafe:
            raise ValueError("Unsafe runtime database role or missing PR7/PR8/PR9/PR10/PR11/PR12 migration; apply dedicated runtime grants")


async def validate_checkpoint_connection(connection):
    cursor = await connection.execute("SELECT " + UNSAFE_IDENTITY_SQL + " AS unsafe")
    row = await cursor.fetchone()
    if row["unsafe"]:
        raise ValueError("Checkpoint connection must use a restricted runtime account")


async def validate_runtime_if_required(engine):
    from app.security.config import SecuritySettings
    config = SecuritySettings.from_environment()
    try:
        config.validate()
        if config.mode == "local":
            await validate_runtime_database(engine)
    except Exception:
        await engine.dispose()
        raise
