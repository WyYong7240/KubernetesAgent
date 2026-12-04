from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest


SPEC = importlib.util.spec_from_file_location("pr8_cluster_admission", Path(__file__).resolve().parents[1]
                                           / "deploy/pr8-cluster/admission-smoke.py")
admission = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(admission)


def target():
    return {"apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": "pr8-test-web", "namespace": "k8sagentsystem", "uid": "fixture-uid",
                         "resourceVersion": "17", "generation": 1,
                         "labels": {"app": "pr8-test-web"}, "annotations": {"keep": "root"}},
            "spec": {"replicas": 2, "strategy": {"type": "RollingUpdate"},
                     "template": {"metadata": {"annotations": {"keep": "template"}},
                                  "spec": {"containers": [{"name": "web", "image": "nginx:original"}]}}},
            "status": {"availableReplicas": 2}}


def completed(code=0, output="", error=""):
    return subprocess.CompletedProcess([], code, output, error)


def deny(policy, marker):
    return completed(1, error="Forbidden " + policy + ": " + marker)


def test_error_detail_keeps_cel_cause_after_a_long_expression():
    message = "ValidatingAdmissionPolicy failed: " + "expression " * 2500 + " resulted in error: no such key: example"
    detail = admission.error_detail(message)
    assert len(detail) == 16000
    assert detail.startswith("ValidatingAdmissionPolicy failed:")
    assert detail.endswith("resulted in error: no such key: example")
    assert "[middle of admission response omitted]" in detail


def test_untruncated_admission_error_is_preserved():
    message = "policy denied: " + "expression " * 300 + " resulted in error: example"
    assert admission.error_detail(message) == message


def test_allowed_response_preserves_everything_except_server_metadata():
    before = target()
    patch = admission.bound_patch(before, {"spec": {"replicas": 3}})
    response = admission.merge_patch(before, patch)
    response["metadata"].update(generation=2, managedFields=[{"manager": "server"}])
    admission.assert_response(before, patch, json.dumps(response))
    response["metadata"]["annotations"]["unexpected"] = "mutation"
    with pytest.raises(RuntimeError, match="exact expected"):
        admission.assert_response(before, patch, json.dumps(response))


@pytest.mark.parametrize("path,value", [("uid", "different"), ("resourceVersion", "18")])
def test_success_response_cannot_change_target_binding(path, value):
    before = target()
    patch = admission.bound_patch(before, {"spec": {"replicas": 3}})
    response = admission.merge_patch(before, patch)
    response["metadata"][path] = value
    with pytest.raises(RuntimeError):
        admission.assert_response(before, patch, json.dumps(response))


@pytest.mark.parametrize("change", [{"spec": {"replicas": 3}},
                                  {"spec": {"template": {"metadata": {"annotations": {"restart": "now"}}}}}])
def test_non_dry_run_harness_cannot_construct_workload_changes(monkeypatch, change):
    monkeypatch.setattr(admission.b, "call", lambda *args, **kwargs: pytest.fail("must not request"))
    with pytest.raises(RuntimeError, match="fixed no-op"):
        admission.probe("bad", target(), change, dry_run=False,
                        policy=admission.SCOPE, marker="PR8_DRY_RUN_REQUIRED:")


def setup_probe(monkeypatch, results, *, drift=False):
    before = target()
    reads = []
    requests = []

    def get(*args, **kwargs):
        value = deepcopy(before)
        if reads and drift:
            value["metadata"]["resourceVersion"] = "18"
        reads.append(True)
        return value

    def call(args, **kwargs):
        assert kwargs == {"impersonate": True}
        path = Path(args[args.index("-f") + 1])
        document = json.loads(path.read_text(encoding="utf-8"))
        requests.append((args, document))
        return results.pop(0)

    monkeypatch.setattr(admission.b, "get", get)
    monkeypatch.setattr(admission.b, "call", call)
    return before, requests


def test_only_specific_bootstrap_denial_is_retried_during_unlock(monkeypatch):
    before = target()
    change = {"spec": {"replicas": 3}}
    response = admission.merge_patch(before, admission.bound_patch(before, change))
    _, requests = setup_probe(monkeypatch, [deny(admission.LOCK, "PR8_BOOTSTRAP_LOCK:"),
                                          completed(output=json.dumps(response))])
    sleeps = []
    monkeypatch.setattr(admission.time, "sleep", lambda value: sleeps.append(value))
    admission.probe("scale", before, change, allowed=True, wait_for_unlock=True)
    assert sleeps == [1] and len(requests) == 2
    assert all("--dry-run=server" in args for args, _ in requests)


def test_permanent_rejection_is_not_treated_as_propagation_delay(monkeypatch):
    before, _ = setup_probe(monkeypatch, [deny(admission.FIELDS, "PR8_ACTION_REQUIRED:")])
    monkeypatch.setattr(admission.time, "sleep", lambda value: pytest.fail("must not retry"))
    with pytest.raises(RuntimeError, match="Expected dry-run acceptance"):
        admission.probe("scale", before, {"spec": {"replicas": 3}}, allowed=True, wait_for_unlock=True)


def test_noop_actual_write_requires_scope_policy_marker(monkeypatch):
    before, requests = setup_probe(monkeypatch, [deny(admission.FIELDS, "PR8_ACTION_REQUIRED:")])
    with pytest.raises(RuntimeError, match="explicit rejection"):
        admission.probe("actual_write", before, {"spec": {"replicas": 2}}, dry_run=False,
                        policy=admission.SCOPE, marker="PR8_DRY_RUN_REQUIRED:")
    args = requests[0][0]
    assert "--dry-run=server" not in args
    assert json.loads(args[args.index("-p") + 1]) == {
        "metadata": {"uid": "fixture-uid", "resourceVersion": "17"}, "spec": {"replicas": 2}}


def test_rbac_probe_supplies_local_target_and_actual_subresource(monkeypatch):
    before, requests = setup_probe(monkeypatch, [deny("RBAC", 'cannot patch resource "deployments/scale"')])
    admission.probe("scale_subresource", before, {"spec": {"replicas": 2}}, subresource="scale",
                    policy="Forbidden", marker='cannot patch resource "deployments/scale"')
    args, document = requests[0]
    assert "--subresource=scale" in args and "--dry-run=server" in args
    assert args[0:2] == ["patch", "-f"]
    assert document["metadata"]["name"] == "pr8-test-web"


def test_probe_fails_on_object_drift_even_after_an_expected_denial(monkeypatch):
    before, _ = setup_probe(monkeypatch, [deny(admission.FIELDS, "PR8_ACTION_REQUIRED:")], drift=True)
    with pytest.raises(RuntimeError, match="Fixture changed during"):
        admission.probe("down", before, {"spec": {"replicas": 1}})


def setup_transition(monkeypatch, *, fail_label=None, fail_delete=False):
    events = []
    monkeypatch.setattr(admission.b, "verify_installed_guards",
                        lambda **kwargs: events.append(("guards", kwargs)))
    monkeypatch.setattr(admission.b, "verify_authorization", lambda: events.append(("authorization",)))
    monkeypatch.setattr(admission.b, "get", lambda kind, *args, **kwargs:
                        {"metadata": {"labels": {"ops-agent.io/enrolled": "true"}}}
                        if kind == "namespace" else target())
    monkeypatch.setattr(admission, "require_unbound_lock", lambda: events.append(("unbound",)))
    monkeypatch.setattr(admission.b, "can_i", lambda *args, **kwargs: events.append(("can_i", args)))

    def checked(args):
        events.append(("kubectl", args))
        if fail_delete and args[:2] == ["delete", "validatingadmissionpolicybinding"]:
            raise TimeoutError("delete outcome unknown")
        return ""

    def probe(label, baseline, change, **kwargs):
        events.append(("probe", label, change, kwargs))
        if label == fail_label:
            raise RuntimeError("probe failed")

    monkeypatch.setattr(admission.b, "checked", checked)
    monkeypatch.setattr(admission, "probe", probe)
    return events


def test_success_removes_only_bootstrap_binding_and_preserves_patch_grant(monkeypatch):
    events = setup_transition(monkeypatch)
    admission.run_acceptance()
    commands = [event[1] for event in events if event[0] == "kubectl"]
    assert commands == [["delete", "validatingadmissionpolicybinding", admission.LOCK, "--wait=true"]]
    probes = [event for event in events if event[0] == "probe"]
    assert probes[0][1] == "bootstrap_lock_reconfirmed"
    actual = [event for event in probes if event[3].get("dry_run") is False]
    assert len(actual) == 1
    assert actual[0][2] == {"spec": {"replicas": 2}}
    assert actual[0][3]["marker"] == "PR8_DRY_RUN_REQUIRED:"
    assert any(event[1] == "restart_server_dry_run" and event[3]["allowed"] for event in probes)
    assert ("guards", {"include_bootstrap": False}) in events


@pytest.mark.parametrize("label", ["scale_server_dry_run", "actual_write_rejected", "scale_subresource_patch_rejected"])
def test_post_unlock_failure_revokes_patch_before_restoring_lock(monkeypatch, label):
    events = setup_transition(monkeypatch, fail_label=label)
    with pytest.raises(RuntimeError, match="probe failed"):
        admission.run_acceptance()
    commands = [event[1] for event in events if event[0] == "kubectl"]
    assert commands[1][:3] == ["delete", "rolebinding", "pr8-validator-patch"]
    assert commands[2][:2] == ["apply", "--server-side"]
    assert commands[2][-1].endswith("10-bootstrap-lock.yaml")
    assert ("can_i", ("patch", "deployments", False)) in events


def test_uncertain_binding_delete_still_recovers_protection(monkeypatch):
    events = setup_transition(monkeypatch, fail_delete=True)
    with pytest.raises(TimeoutError):
        admission.run_acceptance()
    assert any(event[0] == "kubectl" and event[1][:2] == ["apply", "--server-side"] for event in events)


def test_failed_lock_reconfirmation_does_not_remove_any_binding(monkeypatch):
    events = setup_transition(monkeypatch, fail_label="bootstrap_lock_reconfirmed")
    with pytest.raises(RuntimeError):
        admission.run_acceptance()
    assert not any(event[0] == "kubectl" for event in events)


@pytest.mark.parametrize("fail_action", ["delete", "apply"])
def test_recovery_attempts_both_actions_and_reports_unconfirmed_protection(monkeypatch, fail_action):
    commands = []

    def checked(args):
        commands.append(args)
        if args[0] == fail_action:
            raise RuntimeError("API unavailable")
        return ""

    monkeypatch.setattr(admission.b, "checked", checked)
    monkeypatch.setattr(admission.b, "can_i", lambda *args: None)
    monkeypatch.setattr(admission.b, "verify_installed_guards", lambda: None)
    with pytest.raises(RuntimeError, match="PROTECTION_RECOVERY_UNCONFIRMED"):
        admission.recover_protection()
    assert [args[0] for args in commands] == ["delete", "apply"]
