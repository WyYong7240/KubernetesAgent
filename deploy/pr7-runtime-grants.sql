-- Run with psql as the database/schema owner AFTER migration 20261024_0010.
-- Required variables: schema_name and runtime_role. Create the runtime LOGIN role
-- separately using a private password; never put passwords in this file.
-- Example: psql ... -v schema_name=public -v runtime_role=k8s_agent_runtime -f deploy/pr7-runtime-grants.sql
\set ON_ERROR_STOP on
BEGIN;
-- A migration/owner/superuser role must never be used as runtime_role.
SELECT format('ALTER ROLE %I NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'runtime_role') \gexec
REVOKE CREATE ON SCHEMA :"schema_name" FROM PUBLIC;
GRANT USAGE ON SCHEMA :"schema_name" TO :"runtime_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA :"schema_name" TO :"runtime_role";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA :"schema_name" TO :"runtime_role";
REVOKE ALL ON :"schema_name".alembic_version FROM :"runtime_role";
REVOKE UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON
    :"schema_name".audit_events, :"schema_name".security_events,
    :"schema_name".command_plans, :"schema_name".workflow_policies FROM :"runtime_role";
COMMIT;
-- No ownership transfers or role memberships are granted. The application startup
-- check rejects owners, role inheritance bypasses, superusers and audit mutation rights.
