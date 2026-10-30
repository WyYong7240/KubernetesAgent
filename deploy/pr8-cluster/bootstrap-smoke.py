"""Install restricted PATCH RBAC and test the still-bound bootstrap lock.

Uses the administrator's existing kubectl context and impersonation. No token is
created. The only Deployment mutation request always uses --dry-run=server.
"""
import json
from pathlib import Path
import shutil
import subprocess


NAMESPACE = "k8sagentsystem"
IDENTITY = "system:serviceaccount:k8sagentsystem:pr8-dry-run-validator"
DEPLOYMENT = "pr8-test-web"  # Acceptance fixture only; authorization has no name restriction.
HERE = Path(__file__).resolve().parent
KUBECTL = "kubectl"


def call(arguments, *, impersonate=False):
    command = [KUBECTL, "--request-timeout=10s"]
    if impersonate:
        command.append("--as=" + IDENTITY)
    return subprocess.run(command + arguments, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=30, check=False)


def checked(arguments, *, impersonate=False):
    result = call(arguments, impersonate=impersonate)
    if result.returncode != 0:
        raise RuntimeError("kubectl failed: " + (result.stderr or result.stdout).strip()[:2000])
    return result.stdout


def get(kind, name, *, namespaced=False):
    args = ["get", kind, name, "-o", "json"]
    if namespaced:
        args.extend(["-n", NAMESPACE])
    return json.loads(checked(args))


def normalized_spec(document):
    # Default empty selectors are added by the API server. Reject all other drift,
    # including additional match conditions or narrowed binding selectors.
    spec = json.loads(json.dumps(document["spec"]))
    constraints = spec.get("matchConstraints", {})
    for name in ("namespaceSelector", "objectSelector"):
        if constraints.get(name) == {}:
            constraints.pop(name)
    return spec


def require_current_status(policy):
    status = policy.get("status", {})
    if status.get("observedGeneration") != policy["metadata"]["generation"]:
        raise RuntimeError("Policy generation not observed: " + policy["metadata"]["name"])
    # 1.30 status apply can omit empty typeChecking after warnings are cleared.
    if (status.get("typeChecking") or {}).get("expressionWarnings"):
        raise RuntimeError("Policy type warnings: " + policy["metadata"]["name"])


def manifest_documents(output):
    # kubectl can print one JSON object per YAML document rather than a List.
    # Decode the entire stream so malformed/trailing content cannot be ignored.
    decoder = json.JSONDecoder()
    documents = []
    offset = 0
    while offset < len(output):
        if output[offset].isspace():
            offset += 1
            continue
        value, offset = decoder.raw_decode(output, offset)
        if not isinstance(value, dict):
            raise RuntimeError("Expected manifest JSON object")
        items = value.get("items") if value.get("kind") == "List" else [value]
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise RuntimeError("Expected manifest List items to be JSON objects")
        documents.extend(items)
    return documents


def verify_installed_guards(*, include_bootstrap=True):
    filenames = ["20-dry-run-scope.yaml", "25-deployment-fields.yaml"]
    if include_bootstrap:
        filenames.insert(0, "10-bootstrap-lock.yaml")
    for filename in filenames:
        documents = manifest_documents(checked(["create", "--dry-run=client", "--validate=false",
                                                "-f", str(HERE / filename), "-o", "json"]))
        if len(documents) != 2:
            raise RuntimeError("Expected policy and binding in " + filename)
        for expected in documents:
            if expected["kind"] not in {"ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"}:
                raise RuntimeError("Unexpected guard manifest kind")
            actual = get(expected["kind"], expected["metadata"]["name"])
            if normalized_spec(actual) != normalized_spec(expected):
                raise RuntimeError("Installed guard differs from local manifest: " + expected["metadata"]["name"])
            if expected["kind"] == "ValidatingAdmissionPolicy":
                require_current_status(actual)
    print("installed_guards_and_generations: PASS", flush=True)


def can_i(verb, resource, expected, *, namespace=NAMESPACE, subresource=None):
    args = ["auth", "can-i", verb, resource]
    if namespace is not None:
        args.extend(["-n", namespace])
    if subresource is not None:
        args.append("--subresource=" + subresource)
    result = call(args, impersonate=True)
    answer = "yes" if expected else "no"
    if result.returncode != (0 if expected else 1) or result.stdout.strip() != answer:
        raise RuntimeError("Unexpected authorization: " + verb + " " + resource + " namespace="
                           + str(namespace) + " subresource=" + str(subresource) + ": "
                           + (result.stdout + result.stderr).strip()[:1000])


def verify_authorization():
    can_i("patch", "deployments", True)
    can_i("patch", "deployments/" + DEPLOYMENT, True)
    for verb, resource, namespace, subresource in (
        ("patch", "deployments", "default", None),
        ("patch", "deployments", "social-network", None),
        ("patch", "deployments", NAMESPACE, "scale"),
        ("patch", "deployments", NAMESPACE, "status"),
        ("update", "deployments", NAMESPACE, None),
        ("create", "deployments", NAMESPACE, None),
        ("delete", "deployments", NAMESPACE, None),
        ("get", "secrets", NAMESPACE, None),
        ("list", "secrets", NAMESPACE, None),
        ("create", "pods", NAMESPACE, "exec"),
        ("patch", "roles.rbac.authorization.k8s.io", NAMESPACE, None),
        ("create", "serviceaccounts", NAMESPACE, "token"),
        ("impersonate", "users", None, None),
    ):
        can_i(verb, resource, False, namespace=namespace, subresource=subresource)
    print("namespace_patch_and_negative_rbac: PASS", flush=True)


def probe_arguments(target):
    replicas = target["spec"]["replicas"]
    if type(replicas) is not int or not 1 <= replicas < 50:
        raise RuntimeError("Probe requires a disposable fixture with 1..49 replicas")
    body = {"metadata": {"uid": target["metadata"]["uid"],
                          "resourceVersion": target["metadata"]["resourceVersion"]},
            "spec": {"replicas": replicas + 1}}
    return ["patch", "deployment", DEPLOYMENT, "-n", NAMESPACE,
            "--type=merge", "--dry-run=server", "--field-manager=pr8-dry-run-validator",
            "-p", json.dumps(body, separators=(",", ":")), "-o", "json"]


def same_target(before, after):
    return (before["metadata"]["uid"] == after["metadata"]["uid"]
            and before["metadata"]["resourceVersion"] == after["metadata"]["resourceVersion"]
            and before == after)


def install_and_probe():
    verify_installed_guards()
    attempted_grant = False
    success = False
    try:
        # Set before apply: multi-document apply can succeed only partially.
        attempted_grant = True
        checked(["apply", "--server-side", "--field-manager=pr8-cluster-bootstrap",
                 "-f", str(HERE / "40-patch-rbac.yaml")])
        verify_authorization()
        before = get("deployment", DEPLOYMENT, namespaced=True)
        result = call(probe_arguments(before), impersonate=True)
        after = get("deployment", DEPLOYMENT, namespaced=True)
        if not same_target(before, after):
            raise RuntimeError("Fixture changed during probe; inspect concurrent changes before retrying")
        message = result.stderr + result.stdout
        if (result.returncode == 0 or "PR8_BOOTSTRAP_LOCK:" not in message
                or "pr8-validator-bootstrap-lock" not in message):
            raise RuntimeError("Expected bootstrap-lock admission denial was not confirmed: " + message[:2000])
        print("server_dry_run_denied_by_bootstrap_lock: PASS", flush=True)
        print("target_unchanged: PASS", flush=True)
        # Recheck all guards after the request; leave the bootstrap binding intact.
        verify_installed_guards()
        success = True
        print("BOOTSTRAP_LOCK_SMOKE_ALL_PASSED", flush=True)
        print("PATCH RBAC installed; bootstrap lock remains bound. No credentials issued.", flush=True)
    finally:
        if attempted_grant and not success:
            try:
                checked(["delete", "rolebinding", "pr8-validator-patch", "-n", NAMESPACE,
                         "--ignore-not-found=true", "--wait=true"])
                can_i("patch", "deployments", False)
            except Exception as error:
                raise RuntimeError("PATCH_AUTH_REVOKE_UNCONFIRMED: inspect pr8-validator-patch RoleBinding") from error
            print("PATCH_AUTH_REVOKED_AFTER_FAILURE", flush=True)


def prepare_context():
    global KUBECTL
    KUBECTL = shutil.which("kubectl")
    if not KUBECTL:
        raise RuntimeError("kubectl not found on PATH")
    if checked(["config", "current-context"]).strip() != "kubernetes-admin@kubernetes":
        raise RuntimeError("Run in the previously verified kubernetes-admin@kubernetes context")
    version = json.loads(checked(["version", "-o", "json"]))["serverVersion"]["gitVersion"]
    if not version.startswith("v1.30."):
        raise RuntimeError("Re-review guards for this Kubernetes version before granting PATCH")


def main():
    prepare_context()
    install_and_probe()


if __name__ == "__main__":
    main()
