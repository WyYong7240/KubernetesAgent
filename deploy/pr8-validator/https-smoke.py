"""Real dedicated-identity acceptance via local kubectl port-forward and mTLS.

Administrator kubectl only READS the fixture/config; validator performs every
Deployment PATCH using its own projected ServiceAccount credential and dry-run.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import ssl
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.operations.registry import REGISTRY, build_dry_run, digest, registry_digest

# This host-side probe runs on Python 3.10 without installing the control plane.
# These are wire-contract identifiers, tested against the actual control-plane models.
STATIC_POLICY_VERSION = "pr8-static-1"
REQUIRED_CHECKS = frozenset({"server_side_dry_run", "admission_enforced", "target_unchanged",
    "target_identity_matches", "fresh_policy_facts", "rbac", "admission", "object_valid", "hpa", "pdb",
    "quota", "allowed_diff"})


def parse_policy(raw):
    value = json.loads(raw)
    defaults = {"schema_version": 1, "scale_up": {}, "restart": {}, "resources": {}, "rollback": {}, "execution_enabled": False}
    policy = {**defaults, **value}
    if (set(policy) != {"schema_version", "policy_version", "cluster_ids", "namespaces", "scale_up", "restart", "resources", "rollback", "execution_enabled"}
            or type(policy["schema_version"]) is not int or policy["schema_version"] != 1
            or policy["execution_enabled"] is not False
            or not isinstance(policy["policy_version"], str)
            or policy["cluster_ids"] != ["cluster-192-168-3-221"]
            or policy["namespaces"] != ["k8sagentsystem"]):
        raise ValueError("Unexpected public validator policy")
    for name in ("scale_up", "restart"):
        rule = {"enabled": True, "max_replicas": 50, "max_increment": 5, **policy[name]}
        if (set(rule) != {"enabled", "max_replicas", "max_increment"} or type(rule["enabled"]) is not bool
                or type(rule["max_replicas"]) is not int or not 1 <= rule["max_replicas"] <= 50
                or type(rule["max_increment"]) is not int or not 1 <= rule["max_increment"] <= 5):
            raise ValueError("Unexpected public operation rule")
        if name == "restart" and (rule["max_replicas"], rule["max_increment"]) != (50, 5):
            raise ValueError("Unexpected restart limits")
        policy[name] = rule
    rule = {"enabled": False, "max_requests_cpu": 250, "max_requests_memory": 128,
            "max_limits_cpu": 500, "max_limits_memory": 256, **policy["resources"]}
    if (set(rule) != {"enabled", "max_requests_cpu", "max_requests_memory", "max_limits_cpu", "max_limits_memory"}
        or type(rule["enabled"]) is not bool or any(type(rule[k]) is not int or not low <= rule[k] <= high
            for k,low,high in (("max_requests_cpu",10,250),("max_requests_memory",16,128),
                              ("max_limits_cpu",10,500),("max_limits_memory",16,256)))):
        raise ValueError("Unexpected resource operation rule")
    policy["resources"] = rule
    rule = {"enabled": False, **policy["rollback"]}
    if set(rule) != {"enabled"} or type(rule["enabled"]) is not bool:
        raise ValueError("Unexpected revision rule")
    policy["rollback"] = rule
    return policy


def operation_binding(action, policy):
    op = REGISTRY["deployment.scale_up" if action == "scale" else "deployment.restart"]
    return {"schema": "pr8-operations-1", "static_policy_version": STATIC_POLICY_VERSION,
        "registry_digest": registry_digest(), "operation_id": op.operation_id,
        "operation_version": op.version, "operation_digest": digest(op.public()),
        "policy_version": policy["policy_version"], "policy_digest": digest(policy),
        "risk_floor": op.risk_floor, "recovery": op.recovery,
        "min_verification_window_seconds": op.min_verification_window_seconds}


def kubectl(context, *args):
    result = subprocess.run(["kubectl", "--context", context, "--request-timeout=10s", "-n", "k8sagentsystem",
                             *args], capture_output=True, timeout=20, check=False)
    if result.returncode:
        raise RuntimeError("Read-only fixture/config kubectl request failed")
    return json.loads(result.stdout)


def reseal(request):
    binding = request["binding"]
    binding["binding_hash"] = digest({k: v for k, v in binding.items() if k != "binding_hash"})
    return request


def fixture(target, policy, action):
    metadata = target["metadata"]
    spec = SimpleNamespace(tool="kubectl", subcommand=action, namespace="k8sagentsystem", resource_kind="Deployment",
        resource_name="pr8-test-web", arguments={"replicas": target["spec"]["replicas"] + 1}
        if action == "scale" else {"action": "restart"})
    summary = {"kind": "Deployment", "namespace": spec.namespace, "name": spec.resource_name,
               "uid": metadata["uid"], "resource_version": metadata["resourceVersion"],
               "spec": {"replicas": target["spec"]["replicas"]}}
    binding = {"cluster": "cluster-192-168-3-221", "command_spec": vars(spec),
               "plan_hash": digest({"synthetic_acceptance": str(uuid4())}),
               "context_hash": digest({"target_uid": metadata["uid"], "rv": metadata["resourceVersion"]}),
               "operation_binding": operation_binding(action, policy), "policy_version": STATIC_POLICY_VERSION,
               "snapshot": {"target": summary, "policy_facts": {"collected_at": datetime.now(timezone.utc).isoformat()}},
               "dry_run_request": build_dry_run(spec, summary, restart_at=datetime.now(timezone.utc))}
    binding["expected_diff"] = ({"spec.replicas": {"before": target["spec"]["replicas"],
                                                  "after": spec.arguments["replicas"]}} if action == "scale" else
        {"spec.template.metadata.annotations.kubectl.kubernetes.io/restartedAt": "planned rolling restart"})
    return reseal({"validation_id": str(uuid4()), "attempt": 1, "stage": "dry_run", "binding": binding})


def post(port, context, request, status=200, *, host="127.0.0.1"):
    connection = http.client.HTTPSConnection(host, port, context=context, timeout=55)
    try:
        connection.request("POST", "/v1/dry-run/validate", body=json.dumps(request).encode(),
                           headers={"Content-Type": "application/json", "Connection": "close"})
        response = connection.getresponse()
        raw = response.read(65537)
        if response.status != status or len(raw) > 65536:
            raise RuntimeError("Unexpected validator HTTP status or report size: " + str(response.status))
        return json.loads(raw)
    finally:
        connection.close()


def check_client_certificate_required(port, cert_dir, *, host="127.0.0.1"):
    context = ssl.create_default_context(cafile=str(cert_dir / "ca.crt"))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    connection = http.client.HTTPSConnection(host, port, context=context, timeout=10)
    try:
        connection.connect()
        # TLS 1.3 can deliver the certificate-required alert after connect returns.
        # Read it before sending HTTP data, which can otherwise cause a TCP reset
        # and discard the alert on the temporary forwarding channel.
        connection.sock.recv(1)
    except ssl.SSLError as error:
        # EOF/reset/verification errors do not prove client authentication is required.
        if getattr(error, "reason", "") != "TLSV13_ALERT_CERTIFICATE_REQUIRED":
            raise RuntimeError("No-client-certificate probe inconclusive; inspect TLS/port-forward logs") from None
        print("mtls_client_certificate_required: PASS", flush=True)
    except (OSError, http.client.HTTPException):
        raise RuntimeError("No-client-certificate probe inconclusive; inspect port-forward logs") from None
    else:
        raise RuntimeError("No-client-certificate probe inconclusive; no explicit certificate-required alert")
    finally:
        connection.close()


def verify(result, request, outcome):
    if not isinstance(result, dict):
        raise RuntimeError("Validator report must be an object")
    if (result.get("validation_id"), result.get("attempt"), result.get("stage"), result.get("binding_hash"), result.get("outcome")) != (
        request["validation_id"], request["attempt"], "dry_run", request["binding"]["binding_hash"], outcome):
        raise RuntimeError("Validator report binding/outcome mismatch: " + str(result.get("error_code")))
    if (type(result.get("attempt")) is not int or result.get("capability_version") != "pr8-cluster-validator-1"
            or result.get("tool_version") != "pr8-fixed-dry-run-1"
            or not isinstance(result.get("checks"), dict) or not isinstance(result.get("evidence"), dict)
            or any(type(value) is not bool for value in result["checks"].values())):
        raise RuntimeError("Validator report protocol/tool identity mismatch")
    if outcome == "passed":
        if result.get("error_code") is not None or not all(result["checks"].get(k) is True for k in REQUIRED_CHECKS):
            raise RuntimeError("Mandatory successful validation evidence missing")
        evidence = result["evidence"]
        if (evidence.get("request_hash") != digest(request["binding"]["dry_run_request"])
                or not evidence.get("target_before_hash")
                or evidence["target_before_hash"] != evidence.get("target_after_hash")):
            raise RuntimeError("Missing exact request or unchanged-target evidence")
    elif not isinstance(result.get("error_code"), str) or not result["error_code"]:
        raise RuntimeError("Missing validator rejection reason")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cert-dir", default="/root/pr8-validator-pki")
    parser.add_argument("--context", default="kubernetes-admin@kubernetes")
    parser.add_argument("--port", type=int, default=19444)
    parser.add_argument("--host", choices=["127.0.0.1", "192.168.3.221"], default="127.0.0.1")
    args = parser.parse_args()
    source = kubectl(args.context, "get", "configmap", "pr8-validator-config", "-o", "json")
    policy = parse_policy(source["data"]["policy.json"])
    cert_dir = Path(args.cert_dir)
    context = ssl.create_default_context(cafile=str(cert_dir / "ca.crt"))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(cert_dir / "client.crt"), str(cert_dir / "client.key"))
    baseline = kubectl(args.context, "get", "deployment", "pr8-test-web", "-o", "json")
    replicas = baseline["spec"]["replicas"]
    if type(replicas) is not int or not 2 <= replicas <= 44:
        raise RuntimeError("Disposable fixture requires 2..44 replicas")
    def send(request, status=200):
        return post(args.port, context, request, status, host=args.host)
    send({}, 400)
    print("authenticated_tls_and_request_gate: PASS", flush=True)
    for action in ("scale", "restart"):
        request = fixture(baseline, policy, action)
        result = send(request)
        verify(result, request, "passed")
        print(action + "_real_identity_server_dry_run: PASS", flush=True)
        request["attempt"] = 2
        cached = send(request)
        verify(cached, request, "passed")
        if cached != {**result, "attempt": 2}:
            raise RuntimeError("Idempotent report evidence changed")
        print(action + "_idempotent_retry: PASS", flush=True)
    malformed = fixture(baseline, policy, "scale")
    malformed["binding"]["cluster"] = "tampered"
    send(malformed, 400)
    print("tampered_binding_hash_rejected: PASS", flush=True)
    for label, change, expected_code in (
        ("extra_patch", lambda b: b["dry_run_request"]["body"]["spec"].update(template={}), "reviewed_patch_mismatch"),
        ("missing_dryrun", lambda b: b["dry_run_request"]["query"].pop("dryRun"), "reviewed_patch_mismatch"),
        ("stale_target", lambda b: (b["snapshot"]["target"].update(resource_version="stale"),
                                    b["dry_run_request"]["body"]["metadata"].update(resourceVersion="stale")), "target_identity_changed"),
        ("policy_digest", lambda b: b["operation_binding"].update(policy_digest="0" * 64), "operation_policy_changed"),
    ):
        request = fixture(baseline, policy, "scale")
        change(request["binding"])
        reseal(request)
        result = send(request)
        verify(result, request, "failed")
        if result["error_code"] != expected_code:
            raise RuntimeError("Unexpected rejection reason: " + str(result["error_code"]))
        print(label + "_rejected: PASS", flush=True)
    conflict = deepcopy(request)
    conflict["binding"]["plan_hash"] = "c" * 64
    send(reseal(conflict), 400)
    print("idempotency_conflict_rejected: PASS", flush=True)
    outside = fixture(baseline, policy, "scale")
    outside["binding"]["command_spec"]["namespace"] = "default"
    send(reseal(outside), 400)
    print("out_of_scope_rejected: PASS", flush=True)
    after = kubectl(args.context, "get", "deployment", "pr8-test-web", "-o", "json")
    if digest(baseline) != digest(after):
        raise RuntimeError("Fixture changed during acceptance; stop and investigate")
    print("final_target_unchanged: PASS", flush=True)
    # A deliberate TLS rejection can affect the temporary forwarding channel.
    # Run it after all authenticated work, and require an explicit certificate alert.
    check_client_certificate_required(args.port, cert_dir, host=args.host)
    print("VALIDATOR_HTTPS_SMOKE_ALL_PASSED", flush=True)


if __name__ == "__main__":
    main()
