"""Local mTLS acceptance test against the installed Runner; synthetic inputs only."""
import argparse
import http.client
import importlib.util
import json
from pathlib import Path
import sqlite3
import ssl
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.operations.registry import digest
from server.pr8_sandbox.runner import bounded_process

spec = importlib.util.spec_from_file_location("pr8_smoke_fixtures", Path(__file__).with_name("smoke.py"))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)

REQUIRED = {"no_credentials", "network_disabled", "non_root", "read_only_root",
            "capabilities_dropped", "no_privilege_escalation", "resource_limits", "fixed_tools", "seccomp", "apparmor"}


def reseal(request):
    b = request["binding"]
    b["binding_hash"] = digest({k: v for k, v in b.items() if k != "binding_hash"})
    return request


def request_for(action, cluster):
    r = fixtures.fixture(action)
    r["binding"]["cluster"] = cluster
    return reseal(r)


def post(port, context, request, expected_status=200, *, host="127.0.0.1"):
    # Direct HTTPSConnection does not consult shell proxy variables or follow redirects.
    connection = http.client.HTTPSConnection(host, port, context=context, timeout=65)
    try:
        connection.request("POST", "/v1/sandbox/validate", body=json.dumps(request).encode(),
                           headers={"Content-Type": "application/json", "Connection": "close"})
        response = connection.getresponse()
        raw = response.read(65537)
        if len(raw) > 65536:
            raise RuntimeError("Response exceeded report limit")
        if response.status != expected_status:
            raise RuntimeError("Unexpected HTTP status: " + str(response.status))
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise RuntimeError("Response must be an object")
        return value
    finally:
        connection.close()


def verify_report(result, request, image_digest, outcome):
    identity = ("validation_id", "attempt", "stage")
    if any(result.get(key) != request[key] for key in identity):
        raise RuntimeError("Report identity mismatch")
    if (result.get("binding_hash") != request["binding"]["binding_hash"]
        or result.get("image_digest") != image_digest or result.get("outcome") != outcome
        or result.get("evidence", {}).get("cleanup_confirmed") is not True):
        raise RuntimeError("Report binding, image, outcome or cleanup mismatch")
    if outcome == "passed":
        checks = result.get("checks", {})
        if not REQUIRED <= checks.keys() or not all(checks[key] is True for key in REQUIRED):
            raise RuntimeError("Required isolation evidence missing")
        if result.get("error_code") is not None or result.get("tool_version") != "pr8-offline-1":
            raise RuntimeError("Passed report contains error or wrong tool identity")
        if result["evidence"].get("request_hash") != digest(request["binding"]["dry_run_request"]):
            raise RuntimeError("Sandbox request reconstruction mismatch")
    elif not result.get("error_code"):
        raise RuntimeError("Failed report must contain a reason")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="/etc/pr8-sandbox/runner.json")
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    if config["listen"] != "127.0.0.1":
        raise RuntimeError("This test is for the loopback installation only")
    context = ssl.create_default_context(cafile="/root/pr8-sandbox-pki/ca.crt")
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain("/root/pr8-sandbox-pki/client.crt", "/root/pr8-sandbox-pki/client.key")
    image_digest = config["image"].split("@", 1)[1]
    accepted = []
    for action in ("scale", "restart"):
        request = request_for(action, config["cluster_id"])
        result = post(config["port"], context, request)
        verify_report(result, request, image_digest, "passed")
        accepted.append(request)
        print(action + ": PASS (HTTPS, sandbox, report binding, cleanup)", flush=True)
        request["attempt"] = 2
        cached = post(config["port"], context, request)
        verify_report(cached, request, image_digest, "passed")
        if {k: v for k, v in result.items() if k != "attempt"} != {k: v for k, v in cached.items() if k != "attempt"}:
            raise RuntimeError("Retry returned different stage evidence")
        print(action + "_idempotent_retry: PASS", flush=True)

    tampered = request_for("scale", config["cluster_id"])
    tampered["binding"]["command_spec"]["arguments"]["replicas"] = 4
    if post(config["port"], context, tampered, 400) != {"error": "request_rejected"}:
        raise RuntimeError("Tampered binding not rejected")
    print("tampered_hash_rejected: PASS", flush=True)

    extra = request_for("scale", config["cluster_id"])
    extra["binding"]["dry_run_request"]["body"]["spec"]["template"] = {"unexpected": "change"}
    reseal(extra)
    result = post(config["port"], context, extra)
    verify_report(result, extra, image_digest, "failed")
    accepted.append(extra)
    print("extra_patch_rejected_inside_sandbox: PASS", flush=True)

    conflict = json.loads(json.dumps(accepted[0]))
    conflict["binding"]["dry_run_request"]["body"]["spec"]["replicas"] = 4
    reseal(conflict)
    post(config["port"], context, conflict, 400)
    print("idempotency_conflict_rejected: PASS", flush=True)

    outside = request_for("scale", config["cluster_id"])
    outside["binding"]["command_spec"]["namespace"] = "outside-pr8-test-scope"
    reseal(outside)
    post(config["port"], context, outside, 400)
    print("out_of_scope_rejected: PASS", flush=True)

    # Read only: ensure rejected transport requests did not create validation jobs.
    database = Path(config["database"]).resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(database, uri=True) as db:
        for request in accepted:
            row = db.execute("SELECT binding,state FROM jobs WHERE id=?", (request["validation_id"],)).fetchone()
            if row != (request["binding"]["binding_hash"], "DONE"):
                raise RuntimeError("Persistent job binding or terminal state mismatch")
        for request in (tampered, outside):
            if db.execute("SELECT 1 FROM jobs WHERE id=?", (request["validation_id"],)).fetchone():
                raise RuntimeError("Rejected request unexpectedly created a job")
    print("durable_ledger: PASS", flush=True)

    commands = [
        ["/usr/local/bin/nerdctl", "--address", "/run/containerd/containerd.sock", "--namespace", "pr8-sandbox",
         "ps", "-a", "--format", "{{.Names}}"],
        ["/usr/local/bin/ctr", "--address", "/run/containerd/containerd.sock", "--namespace", "pr8-sandbox",
         "tasks", "list", "-q"],
    ]
    for command in commands:
        code, output = bounded_process(command, seconds=5)
        if code or output.strip():
            raise RuntimeError("Final container/task list is not empty")
    print("final_cleanup: PASS", flush=True)
    print("HTTPS_SMOKE_ALL_PASSED", flush=True)


if __name__ == "__main__":
    main()
