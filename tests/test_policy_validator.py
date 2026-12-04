"""PR6 fail-closed decisions, canonical parameters and independent candidates."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.policy.capabilities import PlanCapabilities
from app.policy.parser import CommandParseError, parse_command
from app.policy.schemas import CommandPlanDraft, canonical_plan_hash
from app.policy.validator import ScopePolicy, TargetFacts, validate_plan

NOW = datetime(2026, 10, 23, tzinfo=UTC)
SCOPE = ScopePolicy(frozenset({"social-network"}))
FACTS = TargetFacts(kind="Deployment", name="api", namespace="social-network", uid="uid-1",
                    resource_version="123", replicas=2, hpa_enabled=False, pdb_disruptions_allowed=1,
                    enrolled=True, collected_at=NOW, evidence_ids=frozenset({"ev-1"}), deployment_strategy="RollingUpdate", paused=False)


def candidate(*, restart=False, **overrides):
    command = "kubectl rollout restart deployment/api -n social-network" if restart else "kubectl scale deployment/api --replicas=3 -n social-network"
    data = dict(intent="change", display_command=command, command_spec=parse_command(command).model_dump(),
                preconditions=[dict(kind="Deployment", name="api", uid="uid-1", resource_version="123", replicas=2)],
                expected_change="restart pods" if restart else "replicas 2 -> 3", risk_level="low",
                rollback=None if restart else dict(description="restore snapshot replicas", command_spec=parse_command("kubectl scale deployment/api --replicas 2 -n social-network").model_dump()),
                failure_action="escalate_manual" if restart else "restore_replicas",
                verification=[dict(metric="deployment_available_replicas", operator=">=", threshold=2 if restart else 3, window_seconds=300)],
                evidence_refs=["ev-1"])
    data.update(overrides)
    return CommandPlanDraft.model_validate(data)


def decision(draft=None, facts=FACTS, scope=SCOPE):
    return validate_plan(draft or candidate(), scope=scope, facts=facts, now=NOW)


def test_scale_and_restart_are_reviewable_but_have_no_write_route():
    assert decision().accepted
    assert decision().risk_level == "medium"
    assert decision(candidate(restart=True)).accepted
    assert decision(candidate(restart=True)).requires_manual_rollback
    assert SCOPE.capabilities.route(candidate().command_spec) == "UNAVAILABLE"


@pytest.mark.parametrize("change,reason", [
    ({"uid": None}, "target_identity_required"),
    ({"resource_version": None}, "target_identity_required"),
    ({"uid": "replaced"}, "target_uid_mismatch"),
    ({"resource_version": "124"}, "target_resource_version_mismatch"),
    ({"namespace": "kube-system"}, "target_mismatch"),
    ({"name": "other"}, "target_mismatch"),
    ({"enrolled": False}, "target_not_enrolled"),
    ({"enrolled": None}, "target_not_enrolled"),
    ({"hpa_enabled": True}, "hpa_managed"),
    ({"hpa_enabled": None}, "safety_facts_unknown"),
    ({"pdb_disruptions_allowed": None}, "safety_facts_unknown"),
    ({"collected_at": None}, "snapshot_time_required"),
    ({"collected_at": NOW - timedelta(hours=1)}, "snapshot_expired"),
    ({"collected_at": NOW + timedelta(hours=1)}, "snapshot_expired"),
    ({"replicas": None}, "replica_snapshot_required"),
    ({"evidence_ids": frozenset()}, "evidence_missing_or_unknown"),
])
def test_unknown_or_changed_target_fails_closed(change, reason):
    verdict = decision(facts=replace(FACTS, **change))
    assert not verdict.accepted and reason in verdict.reasons


@pytest.mark.parametrize("changes,reason", [
    ({"preconditions": []}, "single_target_precondition_required"),
    ({"preconditions": [dict(kind="Deployment", name="api")]}, "target_uid_mismatch"),
    ({"rollback": None}, "rollback_mismatch"),
    ({"failure_action": None}, "scale_compensation_required"),
    ({"evidence_refs": []}, "evidence_missing_or_unknown"),
    ({"evidence_refs": ["forged"]}, "evidence_missing_or_unknown"),
    ({"verification": []}, "verification_required"),
    ({"expected_change": " "}, "expected_change_required"),
    ({"display_command": "kubectl scale deployment/api --replicas 4 -n social-network"}, "display_spec_mismatch"),
])
def test_incomplete_or_inconsistent_candidate_is_rejected(changes, reason):
    verdict = decision(candidate(**changes))
    assert not verdict.accepted and reason in verdict.reasons


def test_bounds_readiness_and_rollback_target():
    for replicas in (1, 2, 8, 50):
        command = f"kubectl scale deployment/api --replicas {replicas} -n social-network"
        verdict = decision(candidate(display_command=command, command_spec=parse_command(command).model_dump()))
        assert not verdict.accepted and "scale_up_bounds_exceeded" in verdict.reasons
    wrong = candidate().rollback.model_dump()
    wrong["command_spec"]["resource_kind"] = "StatefulSet"
    assert "rollback_mismatch" in decision(candidate(rollback=wrong)).reasons
    verification = [dict(metric="deployment_available_replicas", operator=">=", threshold=0)]
    assert "workload_readiness_verification_required" in decision(candidate(verification=verification)).reasons


def test_restart_respects_pdb_and_never_promises_rollback():
    for changes in ({"deployment_strategy": "Recreate"}, {"deployment_strategy": None}, {"paused": True}):
        assert "restart_requires_active_rolling_update" in decision(candidate(restart=True), facts=replace(FACTS, **changes)).reasons
    assert "pdb_blocks_restart" in decision(candidate(restart=True), facts=replace(FACTS, pdb_disruptions_allowed=0)).reasons
    assert "restart_requires_multiple_replicas" in decision(candidate(restart=True), facts=replace(FACTS, replicas=1)).reasons
    assert "restart_requires_manual_escalation" in decision(candidate(restart=True, rollback=candidate().rollback.model_dump())).reasons


def test_query_is_read_only_and_namespace_bounded():
    command = "kubectl get pods -n social-network"
    draft = CommandPlanDraft(intent="query", display_command=command, command_spec=parse_command(command), evidence_refs=["ev-1"])
    assert decision(draft).accepted
    assert "namespace_not_allowed" in decision(draft, scope=ScopePolicy(frozenset({"default"}))).reasons
    assert "capability_unavailable" in decision(scope=replace(SCOPE, capabilities=PlanCapabilities(actions=frozenset()))).reasons


def test_hash_ignores_display_spacing_and_dict_order_but_binds_semantics():
    a = candidate()
    b = candidate(display_command="kubectl scale deployment/api -n social-network --replicas 3", rationale="explanation")
    assert canonical_plan_hash(a) == canonical_plan_hash(b)
    assert canonical_plan_hash(a) != canonical_plan_hash(candidate(risk_level="high"))
    assert parse_command("kubectl top pod/api-0 -n social-network").resource_name == "api-0"
    with pytest.raises(CommandParseError):
        parse_command("kubectl get pods -n social-network -n default")
    with pytest.raises(ValidationError):
        candidate(verification=[dict(metric="error_rate", operator="<=", threshold=float("nan"))])
