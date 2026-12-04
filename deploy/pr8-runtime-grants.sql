-- Run as schema owner after migration 20261027_0011. Same psql variables as PR7.
\set ON_ERROR_STOP on
BEGIN;
GRANT SELECT, INSERT, UPDATE ON :"schema_name".validation_requests TO :"runtime_role";
REVOKE DELETE, TRUNCATE, REFERENCES, TRIGGER ON :"schema_name".validation_requests FROM :"runtime_role";
GRANT SELECT, INSERT ON :"schema_name".validation_reports TO :"runtime_role";
REVOKE UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON :"schema_name".validation_reports FROM :"runtime_role";
COMMIT;
