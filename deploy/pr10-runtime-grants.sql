-- Run as schema owner after migration; variables match PR7/PR9 psql grants.
GRANT SELECT, INSERT ON TABLE :"schema_name".execution_runs, :"schema_name".execution_events TO :"runtime_role";
REVOKE UPDATE, DELETE, TRUNCATE, TRIGGER ON TABLE :"schema_name".execution_runs, :"schema_name".execution_events FROM :"runtime_role";
GRANT UPDATE(status, active, generation, sequence, lease_token, lease_expires_at, error_code)
ON TABLE :"schema_name".execution_runs TO :"runtime_role";
