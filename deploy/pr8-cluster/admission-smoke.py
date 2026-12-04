"""Transition from the bootstrap lock to the permanent PR8 admission guards.

Requires the successful bootstrap smoke test and its namespace-wide PATCH grant.
Uses the administrator context with impersonation; never issues credentials.
All changing Deployment patches use server dry-run. The sole non-dry-run probe
sets replicas to their existing value and must be denied by the scope policy.
On transition/probe failure revoke the owned PATCH binding and restore the lock.
"""
from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import tempfile
import time


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("pr8_cluster_bootstrap", HERE / "bootstrap-smoke.py")
b = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(b)
LOCK = "pr8-validator-bootstrap-lock"
FIELDS = "pr8-validator-deployment-fields"
SCOPE = "pr8-validator-dry-run-scope"
RESTART_KEY = "kubectl.kubernetes.io/restartedAt"


def require_fixture(target):
    metadata, spec = target["metadata"], target["spec"]
    replicas = spec["replicas"]
    if (metadata["name"] != b.DEPLOYMENT or metadata["namespace"] != b.NAMESPACE
            or metadata.get("labels", {}).get("app") != b.DEPLOYMENT
            or metadata.get("deletionTimestamp")
            or type(replicas) is not int or not 2 <= replicas <= 44
            or spec.get("paused", False) or spec["strategy"]["type"] != "RollingUpdate"
            or target.get("status", {}).get("availableReplicas", 0) < 2):
        raise RuntimeError("Require the available, disposable pr8-test-web fixture with 2..44 replicas")


def merge_patch(value, patch):
    if not isinstance(patch, dict):
        return deepcopy(patch)
    result = deepcopy(value) if isinstance(value, dict) else {}
    for key, new_value in patch.items():
        if new_value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), new_value)
    return result


def comparable(target):
    result = deepcopy(target)
    # Only these root metadata fields may be managed by the API server here.
    result["metadata"].pop("generation", None)
    result["metadata"].pop("managedFields", None)
    return result


def assert_response(before, patch, output):
    response = json.loads(output)
    expected = merge_patch(before, patch)
    if comparable(response) != comparable(expected):
        raise RuntimeError("Dry-run response differs from the exact expected merged object")


def bound_patch(target, change):
    patch = deepcopy(change)
    patch.setdefault("metadata", {}).update({"uid": target["metadata"]["uid"],
                                             "resourceVersion": target["metadata"]["resourceVersion"]})
    return patch


def patch_arguments(path, patch, *, dry_run=True, subresource=None):
    # -f supplies the object locally. In kubectl 1.30 this sends PATCH directly,
    # avoiding a preceding GET that could mask the negative PATCH RBAC probes.
    args = ["patch", "-f", str(path), "--type=merge",
            "--field-manager=pr8-dry-run-validator", "-p",
            json.dumps(patch, separators=(",", ":")), "-o", "json"]
    if dry_run:
        args.append("--dry-run=server")
    if subresource:
        args.append("--subresource=" + subresource)
    return args


def error_detail(message, limit=16000):
    # Admission errors include the entire failed expression before the cause.
    # Keep the tail (where CEL reports its error), even for very long responses.
    if len(message) <= limit:
        return message
    marker = "\n... [middle of admission response omitted] ...\n"
    head = (limit - len(marker)) // 2
    return message[:head] + marker + message[-(limit - len(marker) - head):]


def require_denial(result, policy, marker):
    message = result.stderr + result.stdout
    if result.returncode == 0 or policy not in message or marker not in message:
        raise RuntimeError("Expected explicit rejection was not confirmed: " + error_detail(message))


def probe(label, baseline, change, *, allowed=False, policy=FIELDS, marker="PR8_ACTION_REQUIRED:",
          dry_run=True, namespace=None, subresource=None, kind=None, wait_for_unlock=False):
    patch = bound_patch(baseline, change)
    # This is the only non-dry-run request we permit the harness to construct.
    # A broken guard could affect server-managed metadata, but cannot scale or
    # restart the workload through this request. Any success still fails closed.
    if not dry_run and (allowed or namespace or subresource or kind
                        or change != {"spec": {"replicas": baseline["spec"]["replicas"]}}
                        or policy != SCOPE or marker != "PR8_DRY_RUN_REQUIRED:"):
        raise RuntimeError("Non-dry-run probe must be the fixed no-op rejection test")
    deadline = time.monotonic() + 20
    while True:
        current = b.get("deployment", b.DEPLOYMENT, namespaced=True)
        if not b.same_target(baseline, current):
            raise RuntimeError("Fixture changed before probe: " + label)
        document = deepcopy(baseline)
        if namespace:
            document["metadata"]["namespace"] = namespace
        if kind:
            document = {"apiVersion": "v1", "kind": kind,
                        "metadata": {"name": "pr8-guard-probe", "namespace": b.NAMESPACE}}
        with tempfile.TemporaryDirectory(prefix="pr8-admission-") as directory:
            path = Path(directory) / "target.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            result = b.call(patch_arguments(path, patch, dry_run=dry_run, subresource=subresource),
                            impersonate=True)
        after = b.get("deployment", b.DEPLOYMENT, namespaced=True)
        if not b.same_target(baseline, after):
            raise RuntimeError("Fixture changed during probe: " + label)
        message = result.stderr + result.stdout
        if (wait_for_unlock and result.returncode != 0 and LOCK in message
                and "PR8_BOOTSTRAP_LOCK:" in message and time.monotonic() < deadline):
            time.sleep(1)
            continue
        if allowed:
            if result.returncode != 0:
                raise RuntimeError("Expected dry-run acceptance: " + label + ": " + error_detail(message))
            assert_response(baseline, patch, result.stdout)
        else:
            require_denial(result, policy, marker)
        print(label + ": PASS", flush=True)
        return


def require_unbound_lock():
    output = b.checked(["get", "validatingadmissionpolicybinding", LOCK,
                        "--ignore-not-found=true", "-o", "json"])
    if output.strip():
        raise RuntimeError("Bootstrap lock binding still exists")


def recover_protection():
    errors = []
    # Attempt both actions even if one fails. Do not remove permanent policies.
    try:
        b.checked(["delete", "rolebinding", "pr8-validator-patch", "-n", b.NAMESPACE,
                   "--ignore-not-found=true", "--wait=true"])
        b.can_i("patch", "deployments", False)
        print("PATCH_AUTH_REVOKED_AFTER_FAILURE", flush=True)
    except Exception as error:
        errors.append("PATCH revocation: " + str(error))
    try:
        b.checked(["apply", "--server-side", "--field-manager=pr8-cluster-bootstrap",
                   "-f", str(HERE / "10-bootstrap-lock.yaml")])
        b.verify_installed_guards()
        print("BOOTSTRAP_LOCK_RESTORED_AFTER_FAILURE", flush=True)
    except Exception as error:
        errors.append("lock restoration: " + str(error))
    if errors:
        raise RuntimeError("PROTECTION_RECOVERY_UNCONFIRMED: " + "; ".join(errors))


def run_acceptance():
    transitioned = False
    success = False
    try:
        b.verify_installed_guards()
        b.verify_authorization()
        baseline = b.get("deployment", b.DEPLOYMENT, namespaced=True)
        require_fixture(baseline)
        namespace = b.get("namespace", b.NAMESPACE)
        if namespace.get("metadata", {}).get("labels", {}).get("ops-agent.io/enrolled") != "true":
            raise RuntimeError("Namespace is not enrolled")
        # Confirm the existing lock really denies before touching its binding.
        probe("bootstrap_lock_reconfirmed", baseline, {"spec": {"replicas": baseline["spec"]["replicas"] + 1}},
              policy=LOCK, marker="PR8_BOOTSTRAP_LOCK:")
        transitioned = True  # Set before delete: timeout can hide a successful delete.
        b.checked(["delete", "validatingadmissionpolicybinding", LOCK, "--wait=true"])
        require_unbound_lock()
        b.verify_installed_guards(include_bootstrap=False)
        replicas = baseline["spec"]["replicas"]
        stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        if baseline["spec"]["template"]["metadata"].get("annotations", {}).get(RESTART_KEY) == stamp:
            raise RuntimeError("Restart probe timestamp must differ from the live annotation")
        restart = {"spec": {"template": {"metadata": {"annotations": {RESTART_KEY: stamp}}}}}
        probe("scale_server_dry_run", baseline, {"spec": {"replicas": replicas + 1}},
              allowed=True, wait_for_unlock=True)
        probe("restart_server_dry_run", baseline, restart, allowed=True)
        probe("scale_increment_limit_rejected", baseline, {"spec": {"replicas": replicas + 6}})
        probe("scale_down_rejected", baseline, {"spec": {"replicas": replicas - 1}})
        probe("noop_dry_run_rejected", baseline, {"spec": {"replicas": replicas}})
        mixed = deepcopy(restart)
        mixed["spec"]["replicas"] = replicas + 1
        probe("mixed_actions_rejected", baseline, mixed)
        probe("extra_deployment_field_rejected", baseline,
              {"spec": {"replicas": replicas + 1,
                        "minReadySeconds": baseline["spec"].get("minReadySeconds", 0) + 1}},
              marker="PR8_DEPLOYMENT_FIELDS:")
        annotation = "ops-agent.io/pr8-admission-probe"
        root_value = baseline["metadata"].get("annotations", {}).get(annotation, "") + "x"
        probe("root_metadata_change_rejected", baseline,
              {"metadata": {"annotations": {annotation: root_value}},
               "spec": {"replicas": replicas + 1}}, marker="PR8_METADATA_CHANGE:")
        containers = deepcopy(baseline["spec"]["template"]["spec"]["containers"])
        containers[0]["image"] = "example.invalid/pr8-forbidden:1"
        probe("pod_image_change_rejected", baseline,
              {"spec": {"replicas": replicas + 1, "template": {"spec": {"containers": containers}}}},
              marker="PR8_POD_TEMPLATE:")
        extra_annotation = deepcopy(restart)
        template_value = baseline["spec"]["template"]["metadata"].get("annotations", {}).get(annotation, "") + "x"
        extra_annotation["spec"]["template"]["metadata"]["annotations"][annotation] = template_value
        probe("extra_restart_annotation_rejected", baseline, extra_annotation)
        # No-op actual PATCH still traverses admission. Require the dry-run guard's
        # marker rather than accepting the action policy's simultaneous rejection.
        probe("actual_write_rejected", baseline, {"spec": {"replicas": replicas}},
              dry_run=False, policy=SCOPE, marker="PR8_DRY_RUN_REQUIRED:")
        for other_namespace in ("default", "social-network"):
            probe("namespace_" + other_namespace + "_patch_rejected", baseline,
                  {"spec": {"replicas": replicas + 1}}, namespace=other_namespace,
                  policy="Forbidden", marker='cannot patch resource "deployments"')
        for subresource in ("scale", "status"):
            probe(subresource + "_subresource_patch_rejected", baseline,
                  {"spec": {"replicas": replicas}}, subresource=subresource,
                  policy="Forbidden", marker='cannot patch resource "deployments/' + subresource + '"')
        probe("non_whitelist_resource_patch_rejected", baseline, {"data": {"probe": "blocked"}},
              kind="ConfigMap", policy="Forbidden", marker='cannot patch resource "configmaps"')
        b.verify_authorization()
        b.verify_installed_guards(include_bootstrap=False)
        require_unbound_lock()
        if not b.same_target(baseline, b.get("deployment", b.DEPLOYMENT, namespaced=True)):
            raise RuntimeError("Fixture changed during acceptance")
        print("final_target_unchanged: PASS", flush=True)
        success = True
    finally:
        # Before deletion the verified bootstrap lock remains. After an attempted
        # deletion, any exception (including Ctrl-C) revokes PATCH and restores it.
        if transitioned and not success:
            recover_protection()
    print("ADMISSION_SMOKE_ALL_PASSED", flush=True)
    print("Permanent guards active; bootstrap binding removed; PATCH remains namespace-wide. No credentials issued.",
          flush=True)


def main():
    b.prepare_context()
    run_acceptance()


if __name__ == "__main__":
    main()
