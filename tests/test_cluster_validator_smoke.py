"""Host probe stays dependency-free while emitting the actual PR8 wire contract."""
from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
import json
import http.client
from pathlib import Path
import ssl
import subprocess
import sys

import pytest

from app.operations.policy import OperationPolicy, operation_binding
from app.operations.registry import build_dry_run
from app.policy.schemas import CommandSpec
from app.validation.contracts import DRY_RUN_CHECKS
from test_cluster_validator import API, service

SCRIPT = Path(__file__).resolve().parents[1] / "deploy/pr8-validator/https-smoke.py"
spec = importlib.util.spec_from_file_location("validator_host_probe", SCRIPT)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


@pytest.mark.parametrize("action", ["scale", "restart"])
@pytest.mark.parametrize("custom", [False, True])
def test_probe_fixtures_match_real_policy_models_and_fixed_builder(action, custom):
    policy = OperationPolicy(policy_version="test-policy" if custom else "pr8-default-v1",
        cluster_ids=("cluster-192-168-3-221",), namespaces=("k8sagentsystem",),
        **({"scale_up": {"max_replicas": 10, "max_increment": 2}} if custom else {}))
    raw = probe.parse_policy(policy.model_dump_json(exclude_unset=True))
    assert raw == policy.model_dump(mode="json")
    target = {"metadata": {"uid": "uid", "resourceVersion": "123"}, "spec": {"replicas": 2}}
    request = probe.fixture(target, raw, action)
    binding = request["binding"]
    command = CommandSpec.model_validate(binding["command_spec"])
    assert binding["operation_binding"] == operation_binding(command, policy)
    timestamp = datetime.now(timezone.utc)
    if action == "restart":
        timestamp = datetime.fromisoformat(binding["dry_run_request"]["body"]["spec"]["template"]
                                           ["metadata"]["annotations"]["kubectl.kubernetes.io/restartedAt"])
    assert binding["dry_run_request"] == build_dry_run(command, binding["snapshot"]["target"], restart_at=timestamp)
    assert probe.REQUIRED_CHECKS == DRY_RUN_CHECKS


def test_host_probe_imports_without_control_plane_packages():
    code = """
import builtins, runpy, sys
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in {'pydantic', 'dotenv', 'sqlalchemy', 'fastapi', 'yaml'}:
        raise ImportError('Host probe must not import third-party application packages: ' + name)
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
sys.argv = [sys.argv[1], '--help']
runpy.run_path(sys.argv[0], run_name='__main__')
"""
    result = subprocess.run([sys.executable, "-I", "-c", code, str(SCRIPT)],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "--cert-dir" in result.stdout


@pytest.mark.parametrize("action", ["scale", "restart"])
def test_generated_probe_request_is_accepted_by_independent_validator(tmp_path, action):
    api = API()
    api.target["metadata"]["name"] = "pr8-test-web"
    validator = service(tmp_path, api)
    policy = validator.policy()
    request = probe.fixture(api.target, probe.parse_policy(policy.model_dump_json()), action)
    try:
        result = validator.execute(request)
        assert result["outcome"] == "passed", result["error_code"]
        probe.verify(result, request, "passed")
    finally:
        validator.db.close()


def test_host_probe_rejects_missing_checks_and_bool_attempt():
    policy = OperationPolicy(policy_version="pr8-default-v1", cluster_ids=("cluster-192-168-3-221",),
                             namespaces=("k8sagentsystem",))
    request = probe.fixture({"metadata": {"uid": "uid", "resourceVersion": "123"}, "spec": {"replicas": 2}},
                            probe.parse_policy(policy.model_dump_json()), "scale")
    result = {"validation_id": request["validation_id"], "attempt": 1, "stage": "dry_run",
        "binding_hash": request["binding"]["binding_hash"], "outcome": "passed", "error_code": None,
        "capability_version": "pr8-cluster-validator-1", "tool_version": "pr8-fixed-dry-run-1",
        "checks": {k: True for k in DRY_RUN_CHECKS}, "evidence": {
            "request_hash": probe.digest(request["binding"]["dry_run_request"]),
            "target_before_hash": "a" * 64, "target_after_hash": "a" * 64}}
    probe.verify(result, request, "passed")
    bad = deepcopy(result)
    bad["checks"].pop("admission_enforced")
    with pytest.raises(RuntimeError, match="evidence missing"):
        probe.verify(bad, request, "passed")
    bad = deepcopy(result)
    bad["attempt"] = True
    with pytest.raises(RuntimeError, match="protocol"):
        probe.verify(bad, request, "passed")


@pytest.mark.parametrize("failure", [ConnectionResetError(), ConnectionRefusedError(),
    ssl.SSLEOFError(), ssl.SSLCertVerificationError(), http.client.RemoteDisconnected()])
def test_mtls_probe_does_not_count_transport_errors_as_authentication_rejection(monkeypatch, failure, capsys):
    monkeypatch.setattr(probe.ssl, "create_default_context", lambda **_: type("Context", (), {})())
    class Connection:
        def connect(self):
            raise failure
        def close(self):
            pass
    monkeypatch.setattr(probe.http.client, "HTTPSConnection", lambda *args, **kwargs: Connection())
    with pytest.raises(RuntimeError, match="inconclusive"):
        probe.check_client_certificate_required(19444, Path("unused"))
    assert "PASS" not in capsys.readouterr().out


def test_mtls_probe_requires_explicit_certificate_required_alert(monkeypatch, capsys):
    monkeypatch.setattr(probe.ssl, "create_default_context", lambda **_: type("Context", (), {})())
    error = ssl.SSLError(1, "certificate required")
    error.reason = "TLSV13_ALERT_CERTIFICATE_REQUIRED"
    class Connection:
        def connect(self):
            self.sock = self
        def recv(self, size):
            raise error
        def close(self):
            pass
    monkeypatch.setattr(probe.http.client, "HTTPSConnection", lambda *args, **kwargs: Connection())
    probe.check_client_certificate_required(19444, Path("unused"))
    assert capsys.readouterr().out.strip() == "mtls_client_certificate_required: PASS"
    monkeypatch.setattr(Connection, "recv", lambda *args: b"")
    with pytest.raises(RuntimeError, match="no explicit"):
        probe.check_client_certificate_required(19444, Path("unused"))
