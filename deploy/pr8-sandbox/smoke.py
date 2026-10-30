"""Run on Linux from a source checkout: synthetic sandbox tests, no Kubernetes access."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.operations.registry import digest, registry_digest
from server.pr8_sandbox.runner import Runner, bounded_process, parse_request


def fixture(action):
    target = {"namespace": "k8sagentsystem", "kind": "Deployment", "name": "pr8-test-web",
              "uid": "synthetic-not-a-real-uid", "resource_version": "synthetic-1", "spec": {"replicas": 2}}
    patch = {"replicas": 3} if action == "scale" else {"template": {"metadata": {"annotations": {
        "kubectl.kubernetes.io/restartedAt": "2026-10-28T00:00:00+00:00"}}}}
    binding = {"cluster": "pr8-offline-smoke", "command_spec": {"tool": "kubectl", "subcommand": action,
        "namespace": target["namespace"], "resource_kind": "Deployment", "resource_name": target["name"],
        "arguments": {"replicas": 3} if action == "scale" else {"action": "restart"}},
        "snapshot": {"target": target}, "operation_binding": {"registry_digest": registry_digest()},
        "dry_run_request": {"method": "PATCH",
            "path": "/apis/apps/v1/namespaces/k8sagentsystem/deployments/pr8-test-web",
            "content_type": "application/merge-patch+json", "query": {"dryRun": "All", "fieldValidation": "Strict"},
            "body": {"metadata": {"uid": target["uid"], "resourceVersion": target["resource_version"]}, "spec": patch}}}
    binding["binding_hash"] = digest(binding)
    return {"validation_id": str(uuid4()), "attempt": 1, "stage": "sandbox", "binding": binding}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="pr8-smoke-") as directory:
        runner = Runner({"image": args.image, "database": str(Path(directory) / "jobs.sqlite3"),
                         "cluster_id": "pr8-offline-smoke", "namespaces": ["k8sagentsystem"]})
        # Resolve through containerd's actual manifest digest, not nerdctl RepoDigest matching.
        image = runner.runtime_image()
        code, _ = bounded_process(runner.ctl + ["image", "inspect", image], seconds=5)
        if code:
            raise RuntimeError("Digest-verified local runtime reference is not usable")
        code, tasks = bounded_process(["/usr/local/bin/ctr", "--address", "/run/containerd/containerd.sock",
            "--namespace", "pr8-sandbox", "tasks", "list", "-q"], seconds=5)
        if code or tasks.strip():
            raise RuntimeError("Sandbox namespace must have no running tasks before test")
        for action in ("scale", "restart"):
            request = parse_request(json.dumps(fixture(action)))
            result = runner.execute(request)
            print(action, json.dumps(result, ensure_ascii=False), flush=True)
            if result["outcome"] != "passed" or not result["evidence"]["cleanup_confirmed"]:
                raise RuntimeError(action + " did not pass")
            request["attempt"] = 2
            cached = runner.execute(request)
            if cached["outcome"] != "passed" or cached["attempt"] != 2:
                raise RuntimeError("Idempotent retry failed")
            print(action + "_idempotent_retry: PASS", flush=True)

        tampered = fixture("scale")
        tampered["binding"]["cluster"] = "tampered"
        try:
            parse_request(json.dumps(tampered))
        except ValueError:
            print("tampered_hash_rejected: PASS", flush=True)
        else:
            raise RuntimeError("Invalid hash accepted")

        extra = fixture("scale")
        b = extra["binding"]
        b["dry_run_request"]["body"]["spec"]["template"] = {"unexpected": "change"}
        b["binding_hash"] = digest({key: value for key, value in b.items() if key != "binding_hash"})
        result = runner.execute(parse_request(json.dumps(extra)))
        print("extra_patch", json.dumps(result), flush=True)
        if result["outcome"] != "failed" or not result["evidence"]["cleanup_confirmed"]:
            raise RuntimeError("Extra patch not rejected cleanly")
        if not runner.cleanup("pr8-smoke-final-check"):
            raise RuntimeError("Final task cleanup unconfirmed")
        print("SMOKE_ALL_PASSED", flush=True)
        runner.db.close()


if __name__ == "__main__":
    main()
