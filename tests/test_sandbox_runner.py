from datetime import datetime, timezone
import json
from uuid import uuid4
from pathlib import Path
from unittest.mock import patch

import pytest

from app.operations.registry import build_dry_run, digest, registry_digest
from app.policy.schemas import CommandSpec
from server.pr8_sandbox.offline import validate_binding, credential_path_state
from server.pr8_sandbox.runner import Runner, parse_request


def request(subcommand="scale"):
    spec = CommandSpec(subcommand=subcommand, namespace="k8sagentsystem", resource_kind="Deployment",
        resource_name="pr8-test-web", arguments={"replicas": 3} if subcommand == "scale" else {"action": "restart"})
    target = {"namespace": spec.namespace, "name": spec.resource_name, "kind": "Deployment",
              "uid": "test-uid", "resource_version": "10", "spec": {"replicas": 2}}
    binding = {"cluster": "test", "command_spec": spec.model_dump(mode="json"),
        "snapshot": {"target": target}, "operation_binding": {"registry_digest": registry_digest()},
        "dry_run_request": build_dry_run(spec, target, restart_at=datetime(2026, 10, 28, tzinfo=timezone.utc))}
    binding["binding_hash"] = digest(binding)
    return {"validation_id": str(uuid4()), "attempt": 1, "stage": "sandbox", "binding": binding}


def test_credential_path_distinguishes_missing_present_and_denied(tmp_path):
    assert credential_path_state(tmp_path) == "present"
    assert credential_path_state(tmp_path / "missing") == "absent"
    with patch.object(Path, "stat", side_effect=PermissionError(13, "denied")):
        assert credential_path_state("/root/.kube") == "inaccessible"


def test_credential_path_unexpected_io_failure_is_not_success():
    with patch.object(Path, "stat", side_effect=OSError(5, "I/O error")):
        with pytest.raises(OSError):
            credential_path_state("/etc/kubernetes")


def test_server_smoke_fixtures_match_current_offline_builder():
    import importlib.util
    script = Path(__file__).resolve().parents[1] / "deploy/pr8-sandbox/smoke.py"
    spec = importlib.util.spec_from_file_location("pr8_smoke", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for action in ("scale", "restart"):
        r = parse_request(json.dumps(module.fixture(action)))
        assert validate_binding(r)["request_hash"] == digest(r["binding"]["dry_run_request"])


@pytest.mark.parametrize("action", ["scale", "restart"])
def test_offline_rebuilds_reviewed_request(action):
    r = request(action)
    assert validate_binding(r)["request_hash"] == digest(r["binding"]["dry_run_request"])


def test_offline_rejects_extra_patch_even_with_valid_hash():
    r = request()
    b = r["binding"]
    b["dry_run_request"]["body"]["spec"]["template"] = {"arbitrary": "change"}
    b["binding_hash"] = digest({k: v for k, v in b.items() if k != "binding_hash"})
    with pytest.raises(ValueError, match="request_mismatch"):
        validate_binding(r)


def test_transport_rejects_duplicate_keys_wrong_stage_and_mutated_binding():
    with pytest.raises(ValueError):
        parse_request(b'{"attempt":1,"attempt":2}')
    for key, value in (("stage", "dry_run"), ("attempt", True)):
        r = request()
        r[key] = value
        with pytest.raises(ValueError):
            parse_request(json.dumps(r))
    r = request()
    r["binding"]["cluster"] = "other"
    with pytest.raises(ValueError):
        parse_request(json.dumps(r))


def runner(tmp_path):
    return Runner({"database": str(tmp_path / "jobs.sqlite3"), "image": "local/pr8@sha256:" + "a" * 64,
                   "cluster_id": "test", "namespaces": ["k8sagentsystem"]})


def test_idempotency_attempt_cache_and_conflict(tmp_path, monkeypatch):
    import server.pr8_sandbox.runner as module
    service = runner(tmp_path)
    monkeypatch.setattr(service, "runtime_image", lambda: service.config["image"])
    calls = []
    def fake(argv, **kwargs):
        calls.append(argv)
        return 0, json.dumps({"checks": {key: True for key in ("no_credentials", "network_disabled", "non_root",
            "read_only_root", "capabilities_dropped", "no_privilege_escalation", "resource_limits", "fixed_tools",
            "seccomp", "apparmor")}, "evidence": {}, "tool_version": "pr8-offline-1"}).encode()
    monkeypatch.setattr(module, "bounded_process", fake)
    monkeypatch.setattr(service, "cleanup", lambda _: True)
    r = request()
    assert service.execute(r)["outcome"] == "passed"
    r["attempt"] = 2
    assert service.execute(r)["attempt"] == 2
    assert len(calls) == 1
    changed = request()
    changed["validation_id"] = r["validation_id"]
    changed["binding"]["binding_hash"] = "b" * 64
    with pytest.raises(ValueError, match="idempotency_conflict"):
        service.execute(changed)


def test_timeout_cleanup_failure_blocks_further_jobs(tmp_path, monkeypatch):
    import server.pr8_sandbox.runner as module
    service = runner(tmp_path)
    monkeypatch.setattr(service, "runtime_image", lambda: service.config["image"])
    def timeout(*_, **__):
        raise TimeoutError()
    monkeypatch.setattr(module, "bounded_process", timeout)
    monkeypatch.setattr(service, "cleanup", lambda _: False)
    result = service.execute(request())
    assert result["outcome"] == "unavailable"
    assert result["error_code"] == "cleanup_unconfirmed"
    assert result["evidence"]["cleanup_confirmed"] is False
    with pytest.raises(RuntimeError):
        service.execute(request())


def test_restart_reconciles_interrupted_job_without_reexecuting(tmp_path, monkeypatch):
    service = runner(tmp_path)
    r = request()
    service.db.execute("INSERT INTO jobs VALUES (?,?,?,'RUNNING',NULL)",
        (r["validation_id"], r["binding"]["binding_hash"], "pr8-job-test"))
    service.db.commit()
    monkeypatch.setattr(Runner, "cleanup", lambda *_: True)
    recovered = runner(tmp_path)
    assert recovered.execute(r)["error_code"] == "previous_attempt_interrupted"


def test_scope_rejection_does_not_start_container(tmp_path):
    service = runner(tmp_path)
    r = request()
    r["binding"]["cluster"] = "other"
    with pytest.raises(ValueError, match="scope_denied"):
        service.execute(r)
    assert service.db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0


def test_cached_pass_cannot_bypass_revoked_scope(tmp_path):
    service = runner(tmp_path)
    r = request()
    service.db.execute("INSERT INTO jobs VALUES (?,?,?,'DONE',?)", (r["validation_id"],
        r["binding"]["binding_hash"], "old-job", json.dumps({"outcome": "passed"})))
    service.db.commit()
    service.config["namespaces"] = []
    with pytest.raises(ValueError, match="scope_denied"):
        service.execute(r)


def test_cleanup_detects_task_without_container_metadata(tmp_path, monkeypatch):
    import server.pr8_sandbox.runner as module
    service = runner(tmp_path)
    monkeypatch.setattr(module, "bounded_process", lambda argv, **_: (0, b"orphan-task\n")
        if argv[0].endswith("ctr") else (0, b""))
    assert not service.cleanup("pr8-job-missing")


def test_cleanup_never_deletes_unrelated_container(tmp_path, monkeypatch):
    import server.pr8_sandbox.runner as module
    service = runner(tmp_path)
    calls = []
    def fake(argv, **_):
        calls.append(argv)
        return 0, b"" if argv[0].endswith("ctr") else b"other-container\n"
    monkeypatch.setattr(module, "bounded_process", fake)
    assert service.cleanup("pr8-job-missing")
    assert not any("rm" in argv for argv in calls)


def test_runtime_reference_checks_actual_digest_before_local_alias_use(tmp_path, monkeypatch):
    import server.pr8_sandbox.runner as module
    service = runner(tmp_path)
    expected = "sha256:" + "a" * 64
    alias = "docker.io/library/pr8-offline-pinned:sha256-" + "a" * 64
    tagged = False
    calls = []
    def fake(argv, **_):
        nonlocal tagged
        calls.append(argv)
        if "tag" in argv:
            tagged = True
            return 0, b""
        output = f"REF TYPE DIGEST SIZE\n{service.config['image']} manifest {expected} 1MiB\n"
        if tagged:
            output += f"{alias} manifest {expected} 1MiB\n"
        return 0, output.encode()
    monkeypatch.setattr(module, "bounded_process", fake)
    assert service.runtime_image() == alias
    assert sum("tag" in call for call in calls) == 1
    assert service.runtime_image() == alias
    assert sum("tag" in call for call in calls) == 1


@pytest.mark.parametrize("mismatch", ["source", "alias"])
def test_runtime_reference_rejects_manifest_mismatch(tmp_path, monkeypatch, mismatch):
    import server.pr8_sandbox.runner as module
    service = runner(tmp_path)
    alias = "docker.io/library/pr8-offline-pinned:sha256-" + "a" * 64
    source_digest = ("b" if mismatch == "source" else "a") * 64
    output = (f"{service.config['image']} manifest sha256:{source_digest} 1MiB\n"
              f"{alias} manifest sha256:{'b' * 64} 1MiB\n").encode()
    monkeypatch.setattr(module, "bounded_process", lambda *_, **__: (0, output))
    with pytest.raises(RuntimeError):
        service.runtime_image()


def https_smoke_module():
    import importlib.util
    script = Path(__file__).resolve().parents[1] / "deploy/pr8-sandbox/https-smoke.py"
    spec = importlib.util.spec_from_file_location("pr8_https_smoke", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_https_smoke_fixture_matches_installed_cluster_and_offline_contract():
    module = https_smoke_module()
    for action in ("scale", "restart"):
        r = module.request_for(action, "cluster-192-168-3-221")
        assert r["binding"]["cluster"] == "cluster-192-168-3-221"
        assert validate_binding(parse_request(json.dumps(r)))["request_hash"] == digest(r["binding"]["dry_run_request"])


@pytest.mark.parametrize("mutation", ["attempt", "image_digest", "binding_hash", "cleanup", "check", "request_hash"])
def test_https_acceptance_rejects_misbound_or_incomplete_reports(mutation):
    module = https_smoke_module()
    r = module.request_for("scale", "test")
    image = "sha256:" + "a" * 64
    result = {**{key: r[key] for key in ("validation_id", "attempt", "stage")},
        "binding_hash": r["binding"]["binding_hash"], "image_digest": image, "outcome": "passed",
        "tool_version": "pr8-offline-1", "error_code": None, "checks": {key: True for key in module.REQUIRED},
        "evidence": {"cleanup_confirmed": True, "request_hash": digest(r["binding"]["dry_run_request"])}}
    module.verify_report(result, r, image, "passed")
    if mutation == "cleanup":
        result["evidence"]["cleanup_confirmed"] = False
    elif mutation == "check":
        result["checks"]["network_disabled"] = "true"
    elif mutation == "request_hash":
        result["evidence"]["request_hash"] = "bad"
    else:
        result[mutation] = "bad"
    with pytest.raises(RuntimeError):
        module.verify_report(result, r, image, "passed")


def test_remote_smoke_sends_to_selected_host_and_verifies_all_cases(monkeypatch, capsys):
    import importlib.util
    script = Path(__file__).resolve().parents[1] / "deploy/pr8-sandbox/remote-smoke.py"
    spec = importlib.util.spec_from_file_location("pr8_remote_smoke", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    image = "sha256:" + "a" * 64
    outcomes = []
    def post(port, context, r, expected_status=200, *, host):
        assert host == "192.168.3.221" and port == 9443
        if expected_status == 400:
            outcomes.append("rejected")
            return {"error": "request_rejected"}
        bad = "template" in r["binding"]["dry_run_request"]["body"]["spec"] and r["binding"]["command_spec"]["subcommand"] == "scale"
        outcome = "failed" if bad else "passed"
        outcomes.append(outcome)
        return {**{key: r[key] for key in ("validation_id", "attempt", "stage")},
            "binding_hash": r["binding"]["binding_hash"], "image_digest": image, "outcome": outcome,
            "tool_version": "pr8-offline-1", "error_code": "sandbox_failed" if bad else None,
            "checks": {key: True for key in module.helpers.REQUIRED},
            "evidence": {"cleanup_confirmed": True, "request_hash": digest(r["binding"]["dry_run_request"])}}
    monkeypatch.setattr(module.helpers, "post", post)
    module.run("192.168.3.221", 9443, object(), "test", image)
    assert outcomes.count("passed") == 4
    assert outcomes.count("failed") == 1
    assert outcomes.count("rejected") == 4
    assert "REMOTE_HTTPS_SMOKE_ALL_PASSED" in capsys.readouterr().out


def test_recovery_fault_injection_preserves_launch_security_flags():
    import importlib.util
    script = Path(__file__).resolve().parents[1] / "deploy/pr8-sandbox/recovery-smoke.py"
    spec = importlib.util.spec_from_file_location("pr8_recovery_smoke", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    prefix = ["nerdctl", "run", "--network", "none", "--user", "65534:65534", "--read-only",
              "--cap-drop", "ALL", "--cpus", "0.5", "--memory", "128m", "--pids-limit", "32",
              "--entrypoint", "/usr/local/bin/python", "pinned-image", "-I"]
    changed = module.delayed_command(prefix + ["/opt/pr8/offline.py"])
    assert changed[:len(prefix)] == prefix
    assert changed[len(prefix):] == ["-c", "import time; time.sleep(60)"]
    with pytest.raises(RuntimeError):
        module.delayed_command(["unexpected", "command"])
