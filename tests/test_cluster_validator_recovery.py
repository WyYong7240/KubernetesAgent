"""Exercise the recovery probe with real child processes, SQLite, and a fake API."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from test_cluster_validator import API, ROOT, service

SCRIPT = ROOT / "deploy/pr8-validator/recovery-smoke.py"
spec = importlib.util.spec_from_file_location("validator_recovery_probe", SCRIPT)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

# Run the same worker body in a fresh interpreter on Windows and Linux. The API
# is fake; durable ledger and kill/restart behavior use real OS processes/files.
CHILD = """
import importlib.util, json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, str(Path(sys.argv[1]) / 'tests'))
from test_cluster_validator import API
spec = importlib.util.spec_from_file_location('recovery_probe_child', sys.argv[2])
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
config, request, state, phase, hold = json.loads(sys.argv[3])
api = API()
api.target['metadata']['name'] = 'pr8-test-web'
probe.worker(config, request, state, phase, hold_after_patch=hold, api=api)
"""


def spawn(config, request, state, phase, hold=False):
    return subprocess.Popen([sys.executable, "-c", CHILD, str(ROOT), str(SCRIPT),
        json.dumps([config, request, str(state), phase, hold])], stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def finish(child):
    try:
        stdout, stderr = child.communicate(timeout=25)
        assert child.returncode == 0, (stdout, stderr)
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=5)


def test_probe_persists_completed_and_interrupted_jobs_across_real_processes(tmp_path):
    validator = service(tmp_path)
    live_database = Path(validator.config["database"])
    config = dict(validator.config)
    policy = validator.policy()
    validator.db.close()
    original_live_bytes = live_database.read_bytes()
    state = tmp_path / "recovery-probe-test"
    state.mkdir()
    config["database"] = str(state / "jobs.sqlite3")
    api = API()
    api.target["metadata"]["name"] = "pr8-test-web"
    request = probe.fixture(api.target, policy, config["cluster_id"])
    finish(spawn(config, request, state, "completed"))
    result = json.loads((state / "completed-report.json").read_text())
    probe.require_pass(result, request)
    assert probe.ledger_state(config["database"], request["validation_id"]) == "DONE"
    retry = deepcopy(request)
    retry["attempt"] = 2
    finish(spawn(config, retry, state, "completed-retry"))
    recovered = json.loads((state / "completed-retry-report.json").read_text())
    probe.require_pass(recovered, retry)
    assert recovered == {**result, "attempt": 2}
    assert probe.patch_attempts(state) == 1

    interrupted = probe.fixture(api.target, policy, config["cluster_id"])
    child = spawn(config, interrupted, state, "interrupted", hold=True)
    try:
        until = time.monotonic() + 20
        while not (state / "interrupted-patch-returned.json").exists():
            assert child.poll() is None, child.communicate(timeout=5)
            assert time.monotonic() < until, "Worker did not reach the crash boundary"
            time.sleep(.05)
        assert probe.ledger_state(config["database"], interrupted["validation_id"]) == "RUNNING"
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=5)
    assert child.returncode != 0
    assert not (state / "interrupted-report.json").exists()
    interrupted["attempt"] = 2
    finish(spawn(config, interrupted, state, "interrupted-retry"))
    recovered = json.loads((state / "interrupted-retry-report.json").read_text())
    assert recovered["outcome"] == "unavailable"
    assert recovered["error_code"] == "previous_attempt_interrupted"
    assert recovered["binding_hash"] == interrupted["binding"]["binding_hash"]
    assert probe.ledger_state(config["database"], interrupted["validation_id"]) == "INTERRUPTED"
    assert probe.patch_attempts(state) == 2
    assert live_database.read_bytes() == original_live_bytes


@pytest.mark.parametrize("method,path,query", [
    ("PATCH", probe.TARGET, {}),
    ("PATCH", "/apis/apps/v1/namespaces/default/deployments/pr8-test-web", {"dryRun": "All", "fieldValidation": "Strict"}),
    ("POST", probe.TARGET, {"dryRun": "All", "fieldValidation": "Strict"}),
])
def test_probe_api_does_not_dispatch_unbounded_requests(tmp_path, method, path, query):
    api = API()
    with pytest.raises(ValueError, match="only the fixed fixture"):
        probe.CountingAPI(api, tmp_path, "phase").request(method, path,
            deadline=time.monotonic() + 5, query=query, body={})
    assert not api.calls
    assert probe.patch_attempts(tmp_path) == 0


def test_probe_does_not_accept_failed_report_as_success():
    with pytest.raises(RuntimeError, match="did not pass"):
        probe.require_pass({"outcome": "unavailable", "stage": "dry_run", "error_code": "api_forbidden"}, {})
