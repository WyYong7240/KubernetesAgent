-- Apply as schema owner after 20261031_0014, for runtime AND dedicated executor roles.
GRANT SELECT, INSERT ON TABLE :"schema_name".verification_runs TO :"runtime_role";
REVOKE UPDATE, DELETE, TRUNCATE, TRIGGER ON TABLE :"schema_name".verification_runs FROM :"runtime_role";
GRANT UPDATE(status, next_sample_at, deadline, started_at, lease_token, lease_expires_at,
             generation, compensation_attempts, recovery, result)
ON TABLE :"schema_name".verification_runs TO :"runtime_role";
