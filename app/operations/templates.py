"""PR12 fixed Pod-template operations. No caller-provided patch documents."""
from copy import deepcopy
import re

from app.operations.registry import digest
from app.operations.resource_advice import quantity

RESOURCE_KEYS = ("requests_cpu", "requests_memory", "limits_cpu", "limits_memory")
IMAGE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,220}@sha256:[0-9a-f]{64}$")


def resources(arguments):
    if set(arguments) != {"container", *RESOURCE_KEYS} or not re.fullmatch(
        r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", arguments.get("container", "")
    ):
        raise ValueError("resource_arguments_invalid")
    values = {}
    for key in RESOURCE_KEYS:
        suffix = "m" if key.endswith("cpu") else "Mi"
        text = arguments[key]
        if not isinstance(text, str) or not re.fullmatch(r"[1-9][0-9]{0,5}" + suffix, text):
            raise ValueError("resource_quantity_not_canonical")
        values[key] = int(text[:-len(suffix)])
    if not (10 <= values["requests_cpu"] <= 250 and 16 <= values["requests_memory"] <= 128
            and values["requests_cpu"] <= values["limits_cpu"] <= 500
            and values["requests_memory"] <= values["limits_memory"] <= 256):
        raise ValueError("resource_bounds_exceeded")
    return {section: {kind: arguments[f"{section}_{kind}"] for kind in ("cpu", "memory")}
            for section in ("requests", "limits")}


def baseline_resources(target, container):
    matches = [c for c in target["spec"].get("containers", []) if c.get("name") == container]
    if len(matches) != 1:
        raise ValueError("container_snapshot_required")
    result = {"container": container}
    for section in ("requests", "limits"):
        for kind, multiplier, suffix in (("cpu", 1000, "m"), ("memory", 1 / 2**20, "Mi")):
            value = quantity(matches[0].get("resources", {}).get(section, {}).get(kind), kind)
            if value is None or value * multiplier != int(value * multiplier):
                raise ValueError("complete_reversible_resource_snapshot_required")
            result[f"{section}_{kind}"] = f"{int(value * multiplier)}{suffix}"
    resources(result)  # The inverse must fit the same hard bounds.
    return result


def image_independent_hash(template):
    result = deepcopy(template)
    for container in result.get("spec", {}).get("containers", []):
        container.pop("image", None)
    annotations = result.get("metadata", {}).get("annotations", {})
    annotations.pop("kubectl.kubernetes.io/restartedAt", None)
    if not annotations:
        result.get("metadata", {}).pop("annotations", None)
    return digest(result)


def revision_record(target, revision):
    if type(revision) is not int or not 1 <= revision <= 2**31 - 1:
        raise ValueError("revision_invalid")
    matches = [r for r in target.get("verified_revisions", []) if r.get("revision") == revision]
    if len(matches) != 1:
        raise ValueError("verified_revision_required")
    row = matches[0]
    images = row.get("images", {})
    names = {c["name"] for c in target["spec"].get("containers", [])}
    if (row.get("target_uid") != target.get("uid") or not row.get("verification_id")
        or row.get("image_independent_hash") != target.get("image_independent_hash")
        or not images or set(images) != names
        or any(not isinstance(v, str) or not IMAGE.fullmatch(v) for v in images.values())):
        raise ValueError("verified_revision_incompatible")
    if images == {c["name"]: c.get("image") for c in target["spec"]["containers"]}:
        raise ValueError("revision_rollback_noop")
    return row


def expected_diff(spec, target):
    if spec.subcommand == "scale":
        return {"spec.replicas": {"before": target["spec"]["replicas"], "after": spec.arguments["replicas"]}}
    if spec.subcommand == "restart":
        return {"spec.template.metadata.annotations.kubectl.kubernetes.io/restartedAt": "planned rolling restart"}
    if spec.subcommand == "resources":
        before = baseline_resources(target, spec.arguments["container"])
        resources(spec.arguments)
        return {f"spec.template.spec.containers[{spec.arguments['container']}].resources.{key.replace('_', '.')}":
                {"before": before[key], "after": spec.arguments[key]} for key in RESOURCE_KEYS}
    if spec.subcommand == "rollback":
        row = revision_record(target, spec.arguments["revision"])
        current = {c["name"]: c.get("image") for c in target["spec"]["containers"]}
        return {"verified_revision": row, "images": {n: {"before": current[n], "after": image}
                for n, image in row["images"].items()}}
    return {}


def template_guards(spec, target, rule=None):
    if spec.subcommand == "resources":
        values = resources(spec.arguments)
        before = baseline_resources(target, spec.arguments["container"])
        if all(before[k] == spec.arguments[k] for k in RESOURCE_KEYS):
            raise ValueError("resource_change_noop")
        if rule:
            for key in RESOURCE_KEYS:
                suffix = "m" if key.endswith("cpu") else "Mi"
                if max(int(spec.arguments[key][:-len(suffix)]), int(before[key][:-len(suffix)])) > getattr(rule, "max_" + key):
                    raise ValueError("resource_policy_bounds_exceeded")
        return {"template": {"spec": {"containers": [{"name": spec.arguments["container"], "resources": values}]}}}
    row = revision_record(target, spec.arguments.get("revision"))
    if set(spec.arguments) != {"revision"}:
        raise ValueError("revision_arguments_invalid")
    # Strategic merge uses patch order when all list members are present.
    # Keep the reviewed container order instead of sorting names.
    return {"template": {"spec": {"containers": [{"name": c["name"], "image": row["images"][c["name"]]}
            for c in target["spec"]["containers"]]}}}


def apply_request(document, request):
    """Model Kubernetes strategic merge for our fixed containers-by-name patches only."""
    from server.pr8_validator.validation import merge_patch
    body = deepcopy(request["body"])
    if request.get("content_type") != "application/strategic-merge-patch+json":
        return merge_patch(document, body)
    changes = body["spec"]["template"]["spec"].pop("containers")
    containers = deepcopy(document["spec"]["template"]["spec"]["containers"])
    for change in changes:
        matches = [i for i, c in enumerate(containers) if c["name"] == change["name"]]
        if len(matches) != 1:
            raise ValueError("container_identity_changed")
        index = matches[0]
        containers[index] = merge_patch(containers[index], change)
    result = merge_patch(document, body)
    result["spec"]["template"]["spec"]["containers"] = containers
    return result


def patch_api(api, request, *, deadline):
    kwargs = {"query": request["query"], "body": request["body"], "deadline": deadline}
    if request.get("content_type") == "application/strategic-merge-patch+json":
        kwargs["content_type"] = request["content_type"]
    return api.request("PATCH", request["path"], **kwargs)
