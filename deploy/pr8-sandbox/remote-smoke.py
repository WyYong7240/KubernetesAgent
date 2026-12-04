"""Run on the control-plane host: mTLS LAN test, no Kubernetes credentials required."""
import argparse
import importlib.util
import json
from pathlib import Path
import ssl

spec = importlib.util.spec_from_file_location("pr8_https_helpers", Path(__file__).with_name("https-smoke.py"))
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)


def run(host, port, context, cluster, image_digest):
    def post(request, status=200):
        return helpers.post(port, context, request, status, host=host)

    if post({}, 400) != {"error": "request_rejected"}:
        raise RuntimeError("Authenticated empty request not rejected")
    print("mtls_and_request_gate: PASS", flush=True)
    accepted = []
    for action in ("scale", "restart"):
        request = helpers.request_for(action, cluster)
        report = post(request)
        helpers.verify_report(report, request, image_digest, "passed")
        accepted.append(request)
        print(action + ": PASS (LAN HTTPS, sandbox, binding, cleanup)", flush=True)
        request["attempt"] = 2
        cached = post(request)
        helpers.verify_report(cached, request, image_digest, "passed")
        if {k: v for k, v in report.items() if k != "attempt"} != {k: v for k, v in cached.items() if k != "attempt"}:
            raise RuntimeError("Cached stage evidence changed")
        print(action + "_idempotent_retry: PASS", flush=True)

    tampered = helpers.request_for("scale", cluster)
    tampered["binding"]["command_spec"]["arguments"]["replicas"] = 4
    post(tampered, 400)
    print("tampered_hash_rejected: PASS", flush=True)

    extra = helpers.request_for("scale", cluster)
    extra["binding"]["dry_run_request"]["body"]["spec"]["template"] = {"unexpected": "change"}
    helpers.reseal(extra)
    helpers.verify_report(post(extra), extra, image_digest, "failed")
    print("extra_patch_rejected_inside_sandbox: PASS", flush=True)

    conflict = json.loads(json.dumps(accepted[0]))
    conflict["binding"]["dry_run_request"]["body"]["spec"]["replicas"] = 4
    helpers.reseal(conflict)
    post(conflict, 400)
    print("idempotency_conflict_rejected: PASS", flush=True)

    outside = helpers.request_for("scale", cluster)
    outside["binding"]["command_spec"]["namespace"] = "outside-pr8-test-scope"
    helpers.reseal(outside)
    post(outside, 400)
    print("out_of_scope_rejected: PASS", flush=True)
    print("REMOTE_HTTPS_SMOKE_ALL_PASSED", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="192.168.3.221")
    parser.add_argument("--port", type=int, default=9443)
    parser.add_argument("--cert-dir", type=Path, default=Path.home() / ".k8sagent" / "pr8-sandbox")
    parser.add_argument("--cluster-id", required=True)
    parser.add_argument("--image-digest", required=True)
    args = parser.parse_args()
    context = ssl.create_default_context(cafile=str(args.cert_dir / "ca.crt"))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(args.cert_dir / "client.crt"), str(args.cert_dir / "client.key"))
    run(args.host, args.port, context, args.cluster_id, args.image_digest)


if __name__ == "__main__":
    main()
