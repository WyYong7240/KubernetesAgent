import importlib.util
import json
from pathlib import Path
import subprocess

import pytest


SPEC = importlib.util.spec_from_file_location("pr8_cluster_bootstrap", Path(__file__).resolve().parents[1]
                                           / "deploy/pr8-cluster/bootstrap-smoke.py")
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)


def target():
    return {"metadata": {"uid": "fixture-uid", "resourceVersion": "7"}, "spec": {"replicas": 2}}


@pytest.mark.parametrize("format", ["stream", "list"])
@pytest.mark.parametrize("include_bootstrap", [True, False])
def test_guard_verification_reads_all_rendered_documents(monkeypatch, format, include_bootstrap):
    reads = []
    expected = {}

    def render(args):
        assert args[:3] == ["create", "--dry-run=client", "--validate=false"]
        name = Path(args[args.index("-f") + 1]).stem
        documents = [
            {"kind": "ValidatingAdmissionPolicy", "metadata": {"name": name},
             "spec": {"failurePolicy": "Fail"}},
            {"kind": "ValidatingAdmissionPolicyBinding", "metadata": {"name": name},
             "spec": {"policyName": name, "validationActions": ["Deny"]}},
        ]
        for document in documents:
            expected[(document["kind"], name)] = document
        if format == "list":
            return json.dumps({"kind": "List", "items": documents})
        return "\n\n".join(json.dumps(document, indent=2) for document in documents) + "\n"

    def get(kind, name):
        reads.append((kind, name))
        value = json.loads(json.dumps(expected[(kind, name)]))
        value["metadata"]["generation"] = 2
        value["status"] = {"observedGeneration": 2}
        return value

    monkeypatch.setattr(bootstrap, "checked", render)
    monkeypatch.setattr(bootstrap, "get", get)
    bootstrap.verify_installed_guards(include_bootstrap=include_bootstrap)
    expected_pairs = 3 if include_bootstrap else 2
    assert len(reads) == expected_pairs * 2
    assert sum(kind == "ValidatingAdmissionPolicyBinding" for kind, _ in reads) == expected_pairs
    assert any(name == "10-bootstrap-lock" for _, name in reads) == include_bootstrap


@pytest.mark.parametrize("output", [
    '{}\n{"kind":', '{}\nwarning: unexpected text', '{}\nnull',
    '{"kind":"List","items":null}', '{"kind":"List","items":[null]}',
])
def test_manifest_stream_rejects_bad_or_trailing_content(output):
    with pytest.raises((ValueError, RuntimeError)):
        bootstrap.manifest_documents(output)


def test_empty_manifest_output_cannot_grant_patch(monkeypatch):
    monkeypatch.setattr(bootstrap, "checked", lambda args: " \n\t")
    monkeypatch.setattr(bootstrap, "get", lambda *args: pytest.fail("must not read or grant"))
    with pytest.raises(RuntimeError, match="Expected policy and binding"):
        bootstrap.install_and_probe()


def test_probe_cannot_persist_and_binds_uid_version():
    args = bootstrap.probe_arguments(target())
    assert "--dry-run=server" in args
    assert "--type=merge" in args
    assert args[args.index("-n") + 1] == "k8sagentsystem"
    assert json.loads(args[args.index("-p") + 1]) == {
        "metadata": {"uid": "fixture-uid", "resourceVersion": "7"}, "spec": {"replicas": 3}}


@pytest.mark.parametrize("replicas", [0, 50, True])
def test_probe_rejects_unusable_fixture(replicas):
    value = target()
    value["spec"]["replicas"] = replicas
    with pytest.raises(RuntimeError, match="disposable fixture"):
        bootstrap.probe_arguments(value)


def test_current_observed_generation_without_empty_typechecking_is_accepted():
    bootstrap.require_current_status({"metadata": {"name": "policy", "generation": 2},
                                      "status": {"observedGeneration": 2}})


@pytest.mark.parametrize("status", [{"observedGeneration": 1},
    {"observedGeneration": 2, "typeChecking": {"expressionWarnings": [{"warning": "bad"}]}}])
def test_stale_or_warned_policies_block_grant(status):
    with pytest.raises(RuntimeError):
        bootstrap.require_current_status({"metadata": {"name": "policy", "generation": 2}, "status": status})


def test_real_selector_drift_is_not_ignored():
    base = {"spec": {"matchConstraints": {"resourceRules": ["rule"]}}}
    defaulted = {"spec": {"matchConstraints": {"resourceRules": ["rule"], "namespaceSelector": {}}}}
    drift = {"spec": {"matchConstraints": {"resourceRules": ["rule"],
                      "namespaceSelector": {"matchLabels": {"skip": "yes"}}}}}
    assert bootstrap.normalized_spec(base) == bootstrap.normalized_spec(defaulted)
    assert bootstrap.normalized_spec(base) != bootstrap.normalized_spec(drift)


def test_authorization_checks_use_actual_subresource_flag(monkeypatch):
    seen = []
    monkeypatch.setattr(bootstrap, "can_i", lambda *args, **kwargs: seen.append((args, kwargs)))
    bootstrap.verify_authorization()
    for resource, subresource in [("deployments", "scale"), ("deployments", "status"),
                                  ("pods", "exec"), ("serviceaccounts", "token")]:
        assert any(args[1] == resource and kwargs.get("subresource") == subresource
                   and args[2] is False for args, kwargs in seen)


def fake_flow(monkeypatch, result, *, changed=False):
    calls = []
    monkeypatch.setattr(bootstrap, "verify_installed_guards", lambda: calls.append(["guards"]))
    monkeypatch.setattr(bootstrap, "verify_authorization", lambda: calls.append(["authorization"]))
    reads = []

    def get(*args, **kwargs):
        value = target()
        if reads and changed:
            value["metadata"]["resourceVersion"] = "8"
        reads.append(value)
        return value

    monkeypatch.setattr(bootstrap, "get", get)
    monkeypatch.setattr(bootstrap, "checked", lambda args: calls.append(args) or "")
    monkeypatch.setattr(bootstrap, "call", lambda args, **kwargs: calls.append(args) or result)
    monkeypatch.setattr(bootstrap, "can_i", lambda *args, **kwargs: calls.append(["revocation-confirmed", *args]))
    return calls


def test_only_explicit_lock_denial_completes_and_keeps_binding(monkeypatch):
    result = subprocess.CompletedProcess([], 1, "", "pr8-validator-bootstrap-lock: PR8_BOOTSTRAP_LOCK: denied")
    calls = fake_flow(monkeypatch, result)
    bootstrap.install_and_probe()
    assert not any(args[0] == "delete" for args in calls)
    assert calls[0] == ["guards"]
    assert calls[-1] == ["guards"]
    assert any("--dry-run=server" in args for args in calls)


@pytest.mark.parametrize("result,changed", [
    (subprocess.CompletedProcess([], 0, "{}", ""), False),
    (subprocess.CompletedProcess([], 1, "", "RBAC forbidden"), False),
    (subprocess.CompletedProcess([], 1, "", "pr8-validator-bootstrap-lock: PR8_BOOTSTRAP_LOCK: denied"), True),
])
def test_unexpected_allow_denial_or_drift_revokes_only_patch_binding(monkeypatch, result, changed):
    calls = fake_flow(monkeypatch, result, changed=changed)
    with pytest.raises(RuntimeError):
        bootstrap.install_and_probe()
    deletes = [args for args in calls if args[0] == "delete"]
    assert len(deletes) == 1
    assert deletes[0][1:3] == ["rolebinding", "pr8-validator-patch"]
    assert "k8sagentsystem" in deletes[0]
    assert any(args[0] == "revocation-confirmed" for args in calls)


def test_guard_failure_never_attempts_grant(monkeypatch):
    def reject():
        raise RuntimeError("guards not ready")

    monkeypatch.setattr(bootstrap, "verify_installed_guards", reject)
    monkeypatch.setattr(bootstrap, "checked", lambda args: pytest.fail("must not change RBAC"))
    with pytest.raises(RuntimeError, match="guards not ready"):
        bootstrap.install_and_probe()
