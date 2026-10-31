-- Run as schema owner after 20261030_0012. Variables match PR7/8.
\set ON_ERROR_STOP on
BEGIN;
GRANT SELECT, INSERT ON :"schema_name".approval_requests, :"schema_name".approval_events TO :"runtime_role";
REVOKE UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON :"schema_name".approval_requests, :"schema_name".approval_events FROM :"runtime_role";
GRANT SELECT, INSERT ON :"schema_name".approval_states TO :"runtime_role";
REVOKE UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON :"schema_name".approval_states FROM :"runtime_role";
GRANT UPDATE (state, last_sequence, closed_at) ON :"schema_name".approval_states TO :"runtime_role";
COMMIT;
