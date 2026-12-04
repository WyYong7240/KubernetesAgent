-- Apply after 20261105_0015 as schema owner to control-plane and executor roles.
GRANT SELECT, INSERT ON TABLE :"schema_name".rollouts, :"schema_name".rollout_members TO :"runtime_role";
REVOKE UPDATE, DELETE, TRUNCATE, TRIGGER ON TABLE :"schema_name".rollouts, :"schema_name".rollout_members FROM :"runtime_role";
GRANT UPDATE(status, revision) ON TABLE :"schema_name".rollouts TO :"runtime_role";
GRANT UPDATE(execution_id) ON TABLE :"schema_name".rollout_members TO :"runtime_role";
