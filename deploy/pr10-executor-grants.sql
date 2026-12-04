-- Dedicated executor LOGIN role must already exist, with no ownership/superuser/role memberships.
-- Apply as schema owner. Do NOT apply PR7's broader application grants to this role.
GRANT USAGE ON SCHEMA :"schema_name" TO :"runtime_role";
GRANT SELECT ON TABLE :"schema_name".work_orders, :"schema_name".command_plans,
  :"schema_name".fault_contexts, :"schema_name".validation_requests,
  :"schema_name".validation_reports, :"schema_name".approval_requests,
  :"schema_name".approval_states, :"schema_name".approval_events,
  :"schema_name".execution_runs, :"schema_name".execution_events TO :"runtime_role";
GRANT INSERT ON TABLE :"schema_name".audit_events, :"schema_name".execution_events TO :"runtime_role";
-- SQLAlchemy retrieves the server-generated timestamp with INSERT ... RETURNING.
GRANT SELECT(created_at) ON TABLE :"schema_name".audit_events TO :"runtime_role";
GRANT UPDATE(status, row_version, updated_at) ON TABLE :"schema_name".work_orders TO :"runtime_role";
GRANT UPDATE(status, active, generation, sequence, lease_token, lease_expires_at, error_code)
  ON TABLE :"schema_name".execution_runs TO :"runtime_role";
