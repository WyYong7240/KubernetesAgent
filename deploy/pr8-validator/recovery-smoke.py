"""Run via kubectl exec -i ... python - < this file, inside the Linux validator Pod.

Uses an isolated ledger on the existing PVC and owned child processes. Never
signals the live server or opens its ledger. All workload PATCHes are dry-run.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import sys
import tempfile
import time
from uuid import uuid4

from app.operations.policy import operation_binding, STATIC_POLICY_VERSION
from app.operations.registry import build_dry_run, digest
from app.policy.schemas import CommandSpec
from app.validation.contracts import StageResult, require_pass_evidence
from server.pr8_validator.kube import KubeClient, json_object
from server.pr8_validator.service import Validator, load_config

TARGET = "/apis/apps/v1/namespaces/k8sagentsystem/deployments/pr8-test-web"


def write_state(path, value):
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(value, stream, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())


class CountingAPI:
    def __init__(self, api, state, phase, *, hold_after_patch=False):
        self.api, self.state, self.phase = api, Path(state), phase
        self.hold_after_patch = hold_after_patch

    def get(self, *args, **kwargs):
        return self.api.get(*args, **kwargs)

    def listing(self, *args, **kwargs):
        return self.api.listing(*args, **kwargs)

    def request(self, method, path, *, deadline, query, body):
        if method != "PATCH" or path != TARGET or query != {"dryRun": "All", "fieldValidation": "Strict"}:
            raise ValueError("Probe permits only the fixed fixture server dry-run")
        # Count attempts before dispatch, including attempts whose response is lost.
        with (self.state / "patch-attempts.log").open("a", encoding="ascii") as stream:
            stream.write("PATCH\n")
            stream.flush()
            os.fsync(stream.fileno())
        result = self.api.request(method, path, deadline=deadline, query=query, body=body)
        if self.hold_after_patch:
            # Fault boundary: API returned success but the job is still RUNNING.
            write_state(self.state / (self.phase + "-patch-returned.json"), {"api_returned": True})
            time.sleep(120)  # Parent kills only this owned child; bounded if parent disappears.
            raise RuntimeError("Fault injection was not interrupted")
        return result


def api_client(config):
    return KubeClient(endpoint=config["api_server"], ca_file=config["api_ca"], token_file=config["token_file"])


def fixture(target, policy, cluster_id):
    replicas = target.get("spec", {}).get("replicas")
    if type(replicas) is not int or not 2 <= replicas <= 44:
        raise ValueError("Disposable pr8-test-web fixture requires 2..44 replicas")
    spec = CommandSpec(tool="kubectl", subcommand="scale", namespace="k8sagentsystem",
        resource_kind="Deployment", resource_name="pr8-test-web", arguments={"replicas": replicas + 1})
    metadata = target["metadata"]
    summary = {"kind": "Deployment", "namespace": spec.namespace, "name": spec.resource_name,
        "uid": metadata["uid"], "resource_version": metadata["resourceVersion"], "spec": {"replicas": replicas}}
    binding = {"cluster": cluster_id, "command_spec": spec.model_dump(mode="json"),
        "operation_binding": operation_binding(spec, policy), "policy_version": STATIC_POLICY_VERSION,
        "plan_hash": digest({"recovery_acceptance": str(uuid4())}), "context_hash": digest(summary),
        "snapshot": {"target": summary, "policy_facts": {"collected_at": datetime.now(timezone.utc).isoformat()}},
        "dry_run_request": build_dry_run(spec, summary, restart_at=datetime.now(timezone.utc)),
        "expected_diff": {"spec.replicas": {"before": replicas, "after": replicas + 1}}}
    binding["binding_hash"] = digest(binding)
    return {"validation_id": str(uuid4()), "attempt": 1, "stage": "dry_run", "binding": binding}


def worker(config, request, state, phase, *, hold_after_patch=False, api=None):
    validator = None
    try:
        counted = CountingAPI(api if api is not None else api_client(config), state, phase,
                              hold_after_patch=hold_after_patch)
        validator = Validator(config, api=counted)
        result = validator.execute(request)
        write_state(Path(state) / (phase + "-report.json"), result)
    finally:
        if validator is not None:
            validator.db.close()


def start_worker(config, request, state, phase, *, hold_after_patch=False):
    child = multiprocessing.get_context("fork").Process(target=worker,
        args=(config, request, state, phase), kwargs={"hold_after_patch": hold_after_patch})
    child.start()
    return child


def stop_owned_child(child):
    if child is not None:
        if child.is_alive():
            child.kill()
        child.join(timeout=5)
        if child.is_alive():
            raise RuntimeError("Owned probe process could not be stopped")


def run_worker(config, request, state, phase):
    child = start_worker(config, request, state, phase)
    try:
        child.join(timeout=55)
        if child.is_alive() or child.exitcode != 0:
            raise RuntimeError("Probe worker did not finish successfully: " + phase)
        return json_object((state / (phase + "-report.json")).read_bytes())
    finally:
        stop_owned_child(child)


def ledger_state(database, validation_id):
    connection = sqlite3.connect(database)
    try:
        row = connection.execute("SELECT state FROM jobs WHERE id=?", (validation_id,)).fetchone()
    finally:
        connection.close()
    return row[0] if row else None


def patch_attempts(state):
    path = state / "patch-attempts.log"
    return path.read_text(encoding="ascii").splitlines().count("PATCH") if path.exists() else 0


def require_pass(result, request):
    if result.get("outcome") != "passed" or result.get("stage") != "dry_run":
        raise RuntimeError("Recovery dry-run did not pass: " + str(result.get("error_code")))
    require_pass_evidence(StageResult.model_validate(result))
    if (result["validation_id"], result["attempt"], result["binding_hash"]) != (
            request["validation_id"], request["attempt"], request["binding"]["binding_hash"]):
        raise RuntimeError("Recovered report binding mismatch")
    evidence = result["evidence"]
    if (evidence.get("request_hash") != digest(request["binding"]["dry_run_request"])
            or not evidence.get("target_before_hash")
            or evidence["target_before_hash"] != evidence.get("target_after_hash")):
        raise RuntimeError("Recovery report missing exact request or unchanged-target evidence")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="/etc/pr8-validator/config.json")
    args = parser.parse_args()
    if sys.platform != "linux":
        raise RuntimeError("Run this probe inside the Linux validator Pod")
    os.umask(0o077)
    live = load_config(args.config)
    parent = Path(live["database"]).parent.resolve(strict=True)
    state = Path(tempfile.mkdtemp(prefix="recovery-probe-", dir=parent)).resolve(strict=True)
    config = {**live, "database": str(state / "jobs.sqlite3")}
    print("VALIDATOR_RECOVERY_PROBE_STATE=" + str(state), flush=True)
    child = None
    complete = False
    try:
        api = api_client(config)
        baseline = api.get(TARGET, deadline=time.monotonic() + 10)
        # Only a separate test ledger is opened, never the live service database.
        checker = Validator(config, api=api)
        try:
            policy = checker.policy()
        finally:
            checker.db.close()
        request = fixture(baseline, policy, config["cluster_id"])
        result = run_worker(config, request, state, "completed")
        require_pass(result, request)
        if patch_attempts(state) != 1:
            raise RuntimeError("Unexpected initial PATCH count")
        print("completed_job_persisted: PASS", flush=True)
        retry = deepcopy(request)
        retry["attempt"] = 2
        recovered = run_worker(config, retry, state, "completed-retry")
        require_pass(recovered, retry)
        if recovered != {**result, "attempt": 2} or patch_attempts(state) != 1:
            raise RuntimeError("Completed job was repeated or recovered evidence changed")
        print("completed_job_reused_after_process_restart: PASS", flush=True)

        interrupted = fixture(baseline, policy, config["cluster_id"])
        child = start_worker(config, interrupted, state, "interrupted", hold_after_patch=True)
        marker = state / "interrupted-patch-returned.json"
        until = time.monotonic() + 55
        while not marker.exists():
            if not child.is_alive() or time.monotonic() >= until:
                raise RuntimeError("Probe did not reach the post-PATCH crash boundary")
            time.sleep(.1)
        if ledger_state(config["database"], interrupted["validation_id"]) != "RUNNING":
            raise RuntimeError("No durable RUNNING job at crash boundary")
        print("dry_run_returned_before_ledger_completion: PASS", flush=True)
        stop_owned_child(child)
        if child.exitcode != -signal.SIGKILL:
            raise RuntimeError("Owned worker did not terminate with SIGKILL")
        print("isolated_worker_sigkilled: PASS", flush=True)
        interrupted["attempt"] = 2
        recovered = run_worker(config, interrupted, state, "interrupted-retry")
        if (recovered.get("outcome") != "unavailable"
                or recovered.get("error_code") != "previous_attempt_interrupted"
                or recovered.get("validation_id") != interrupted["validation_id"]
                or recovered.get("binding_hash") != interrupted["binding"]["binding_hash"]
                or recovered.get("attempt") != 2
                or ledger_state(config["database"], interrupted["validation_id"]) != "INTERRUPTED"
                or patch_attempts(state) != 2):
            raise RuntimeError("Interrupted job was repeated, passed, or not durably marked")
        print("startup_recovery_and_no_repeat_patch: PASS", flush=True)
        after = api.get(TARGET, deadline=time.monotonic() + 10)
        if digest(after) != digest(baseline):
            raise RuntimeError("Fixture changed during recovery acceptance")
        print("final_target_unchanged: PASS", flush=True)
        complete = True
    finally:
        stop_owned_child(child)
        if complete:
            # Delete only the unique directory created above, after all children stop.
            if state.parent != parent or not state.name.startswith("recovery-probe-") or state.is_symlink():
                raise RuntimeError("Unexpected probe cleanup path")
            shutil.rmtree(state)
            print("isolated_probe_cleanup: PASS", flush=True)
        else:
            print("FAILED_PROBE_STATE_RETAINED=" + str(state), flush=True)
    print("VALIDATOR_RECOVERY_SMOKE_ALL_PASSED", flush=True)


if __name__ == "__main__":
    main()
