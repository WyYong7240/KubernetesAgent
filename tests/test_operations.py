"""PR8-A policy boundaries, version invalidation and draft-only UI API."""
from dataclasses import replace
import json

import httpx
import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import CommandPlan, ValidationReport, WorkOrder
from app.main import create_app
from app.models.enums import WorkOrderStatus
from app.operations.policy import OperationPolicy, Rule, binding_current, load_policy, operation_binding, parse_policy
from app.operations.registry import REGISTRY, resolve
from app.policy.validator import ScopePolicy, validate_plan
from app.security.config import SecuritySettings
from app.validation.service import view
from app.work_orders.service import WorkOrderStateError
from test_policy_validator import candidate, FACTS, NOW
from test_validation import validation_db, prepared, enqueue, stored, PassingAdapter, ValidationWorker


def policy(**changes):
    return OperationPolicy(policy_version="test-v1", cluster_ids=("test-cluster",),
        namespaces=("social-network",), **changes)


@pytest.mark.parametrize("change", [
    {"unknown_action": {}}, {"execution_enabled": True}, {"execution_enabled": 0},
    {"schema_version": True}, {"schema_version": 2},
    {"scale_up": {"max_increment": 6}}, {"scale_up": {"max_replicas": 51}},
    {"scale_up": {"enabled": "true"}}, {"scale_up": {"max_increment": True}},
    {"restart": {"max_increment": 1}}, {"namespaces": ["*"]},
    {"namespaces": ["social-network", "social-network"]}, {"namespaces": ["a,b"]},
    {"cluster_ids": ["*"]}, {"scale_up": {"arbitrary_command": "sh"}},
])
def test_invalid_policy_cannot_expand_capabilities(change):
    with pytest.raises(ValueError):
        parse_policy(json.dumps({**policy().model_dump(mode="json"), **change}))


def test_duplicate_keys_nonfinite_and_oversize_are_rejected():
    for raw in ('{"policy_version":"a","policy_version":"b"}', '{"scale_up":{"enabled":true,"enabled":false}}',
                '{"scale_up":{"max_increment":NaN}}', ' ' * 65537):
        with pytest.raises(ValueError):
            parse_policy(raw)


def test_empty_scopes_deny_and_registry_is_closed():
    assert not policy().model_copy(update={"namespaces": ()}).permits("test-cluster", "social-network", "deployment.scale_up")
    with pytest.raises(TypeError):
        REGISTRY["arbitrary.shell"] = object()
    with pytest.raises(ValueError):
        resolve(candidate().command_spec.model_copy(update={"resource_kind": "StatefulSet"}))


@pytest.mark.parametrize("config,cluster,accepted", [
    (policy(), "test-cluster", True),
    (policy(scale_up=Rule(enabled=False)), "test-cluster", False),
    (policy(scale_up=Rule(max_replicas=2)), "test-cluster", False),
    (policy(), "other-cluster", False),
])
def test_policy_is_intersection_of_scope_and_fixed_guards(config, cluster, accepted):
    scope = ScopePolicy(frozenset({"social-network"}), operation_policy=config, cluster_id=cluster)
    assert validate_plan(candidate(), scope=scope, facts=FACTS, now=NOW).accepted is accepted
    # Even a permissive caller cannot relax the operation's hard increment ceiling.
    high = candidate(display_command="kubectl scale deployment/api --replicas=8 -n social-network",
        command_spec={**candidate().command_spec.model_dump(), "arguments": {"replicas": 8}})
    assert "scale_up_bounds_exceeded" in validate_plan(high, scope=replace(scope, max_scale_increment=50), facts=FACTS, now=NOW).reasons


def test_model_cannot_shorten_health_window_or_remove_recovery_contract():
    draft = candidate(verification=[dict(metric="deployment_available_replicas", operator=">=", threshold=3, window_seconds=30)])
    verdict = validate_plan(draft, scope=ScopePolicy(frozenset({"social-network"})), facts=FACTS, now=NOW)
    assert not verdict.accepted and "workload_readiness_verification_required" in verdict.reasons
    assert verdict.risk_level == "medium"
    assert resolve(candidate(restart=True).command_spec).recovery == "manual_escalation"


def test_policy_digest_and_binding_identity():
    a = policy()
    assert parse_policy(json.dumps(a.model_dump(mode="json"), sort_keys=True)).policy_digest == a.policy_digest
    bound = operation_binding(candidate().command_spec, a)
    assert binding_current(bound, candidate().command_spec, cluster="test-cluster", policy=a)
    assert not binding_current(bound, candidate().command_spec, cluster="test-cluster", policy=a.model_copy(update={"policy_version": "test-v2"}))
    assert not binding_current(None, candidate().command_spec, cluster="test-cluster", policy=a)


def install_policy(monkeypatch, tmp_path, config):
    path = tmp_path / 'policy.json'
    path.write_text(json.dumps(config.model_dump(mode="json")), encoding="utf-8")
    monkeypatch.setenv("OPERATION_POLICY_FILE", str(path))


async def test_legacy_plan_requires_new_generation(validation_db, prepared):
    from uuid import uuid4
    from app.validation.service import submit
    async with validation_db.begin() as session:
        plan = await session.get(CommandPlan, prepared[1])
        legacy_id = uuid4()
        session.add(CommandPlan(id=legacy_id, work_order_id=prepared[0], version=2,
            run_id=uuid4(), candidate_index=0, analysis_generation=1, accepted=True,
            intent="change", plan_hash="b" * 64,
            payload={k:v for k,v in plan.payload.items() if k != "operation_binding"}))
    with pytest.raises(WorkOrderStateError, match="generate a new candidate"):
        async with validation_db.begin() as session:
            order = await session.get(WorkOrder, prepared[0])
            await submit(session, order, legacy_id, request_key=uuid4(), version=2,
                plan_hash="b" * 64, revision=1, actor="test", reason="legacy candidate")


async def test_policy_change_before_submission_is_rejected(validation_db, prepared, monkeypatch, tmp_path):
    install_policy(monkeypatch, tmp_path, policy())
    with pytest.raises(WorkOrderStateError, match="version changed"):
        await enqueue(validation_db, prepared)


async def test_policy_change_fences_inflight_report(validation_db, prepared, monkeypatch, tmp_path):
    job = await enqueue(validation_db, prepared)
    worker = ValidationWorker(validation_db)
    request, token, order_id = await worker.claim()
    install_policy(monkeypatch, tmp_path, policy())
    assert not await worker.finish(request, token, order_id, await PassingAdapter().validate(request))
    assert (await stored(validation_db, job)).status == "EXPIRED"
    async with validation_db() as session:
        assert await session.scalar(select(ValidationReport.id)) is None


async def test_policy_change_invalidates_completed_validation(validation_db, prepared, monkeypatch, tmp_path):
    job = await enqueue(validation_db, prepared)
    # Explicitly automatic test order permits progression through both stages.
    from app.models.enums import AutomationMode
    async with validation_db.begin() as session:
        order = await session.get(WorkOrder, prepared[0])
        order.control_mode, order.automation_mode = "automatic", AutomationMode.AUTO_VALIDATE
    worker = ValidationWorker(validation_db, sandbox=PassingAdapter(), dry_run=PassingAdapter())
    await worker.run_once()
    await worker.run_once()
    assert (await stored(validation_db, job)).status == "PASSED"
    install_policy(monkeypatch, tmp_path, policy())
    async with validation_db() as session:
        assert (await view(session, prepared[0]))[0]["expired"]
    assert not await worker.run_once()
    assert (await stored(validation_db, job)).status == "EXPIRED"
    async with validation_db() as session:
        assert (await session.get(WorkOrder, prepared[0])).status == WorkOrderStatus.PLAN_READY


async def test_catalog_and_admin_preview_do_not_apply_policy(monkeypatch):
    monkeypatch.setenv("OPERATION_POLICY_FILE", "")
    monkeypatch.setenv("CONTEXT_CLUSTER_ID", "test-cluster")
    monkeypatch.setenv("CONTEXT_ALLOWED_NAMESPACES", "social-network")
    monkeypatch.setenv("VALIDATION_CLUSTER_ID", "test-cluster")
    monkeypatch.setenv("VALIDATION_ALLOWED_NAMESPACES", "social-network")
    for roles, status in [(("viewer",), 403), (("viewer", "operator"), 403), (("viewer", "operator", "admin"), 200)]:
        security = SecuritySettings(mode="development", roles=roles)
        app = create_app(Settings(), security=security)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            response = await client.get("/api/v1/operations")
            assert response.status_code == 200
            catalog = response.json()
            assert len(catalog["items"]) == 4 and catalog["execution_enabled"] is False
            assert bool(catalog["policy_draft"]) == ("admin" in roles)
            before = load_policy().policy_digest
            preview = await client.post("/api/v1/operation-policy/preview", json={"policy_text": json.dumps(policy().model_dump(mode="json"))})
            assert preview.status_code == status
            assert load_policy().policy_digest == before
            if status == 200:
                assert preview.json()["applied"] is False
                invalid = await client.post("/api/v1/operation-policy/preview", json={"policy_text": '{"shell":"whoami"}'})
                assert invalid.status_code == 422


def test_catalog_scope_never_inherits_other_user_grants(monkeypatch):
    from app.api.operations import effective_scope
    from app.security.identity import Principal
    monkeypatch.setenv("CONTEXT_CLUSTER_ID", "test-cluster")
    monkeypatch.setenv("CONTEXT_ALLOWED_NAMESPACES", "social-network")
    monkeypatch.setenv("VALIDATION_CLUSTER_ID", "test-cluster")
    monkeypatch.setenv("VALIDATION_ALLOWED_NAMESPACES", "social-network")
    identity = Principal("viewer", "human", ("viewer",), "other-cluster", ("social-network",))
    result = effective_scope(policy(), identity)
    assert result["cluster"] is None and result["namespaces"] == []
