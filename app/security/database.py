from sqlalchemy import text

UNSAFE_IDENTITY_SQL = """current_user <> session_user OR
    EXISTS(SELECT 1 FROM pg_roles WHERE rolname=current_user
        AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls))
    OR has_schema_privilege(current_schema(), 'CREATE')
    OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=current_schema()
        AND c.relname IN ('audit_events','security_events','workflow_policies','command_plans','validation_reports')
        AND (pg_has_role(current_user,c.relowner,'MEMBER')
            OR has_table_privilege(c.oid,'UPDATE') OR has_table_privilege(c.oid,'DELETE')
            OR has_table_privilege(c.oid,'TRUNCATE') OR has_table_privilege(c.oid,'TRIGGER')))
    OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=current_schema() AND c.relname='validation_requests'
        AND (pg_has_role(current_user,c.relowner,'MEMBER') OR has_table_privilege(c.oid,'DELETE')
            OR has_table_privilege(c.oid,'TRUNCATE') OR has_table_privilege(c.oid,'TRIGGER')))"""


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
        """))
        if unsafe:
            raise ValueError("Unsafe runtime database role or missing PR7/PR8 migration; apply dedicated runtime grants")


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
