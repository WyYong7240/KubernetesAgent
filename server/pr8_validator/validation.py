"""Fixed operation validation; no arbitrary API paths or client-supplied safety facts."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import re

from app.operations.policy import STATIC_POLICY_VERSION, operation_binding
from app.operations.registry import build_dry_run, digest, resolve
from app.policy.schemas import CommandSpec
from app.operations.templates import expected_diff as operation_diff, template_guards, image_independent_hash, apply_request, patch_api
from server.pr8_validator.kube import Rejected

RESTART_KEY = "kubectl.kubernetes.io/restartedAt"
ADMISSION = "/apis/admissionregistration.k8s.io/v1/"
GUARD_NAMES = ("pr8-validator-dry-run-scope", "pr8-validator-deployment-fields")
BOOTSTRAP = "pr8-validator-bootstrap-lock"


def normalized_spec(document):
    spec = deepcopy(document["spec"])
    constraints = spec.get("matchConstraints", {})
    for key in ("namespaceSelector", "objectSelector"):
        if constraints.get(key) == {}:
            constraints.pop(key)
    return spec


def verify_guards(api, expected, deadline, *, bootstrap=BOOTSTRAP):
    evidence = {}
    for document in expected:
        plural = {"ValidatingAdmissionPolicy": "validatingadmissionpolicies",
                  "ValidatingAdmissionPolicyBinding": "validatingadmissionpolicybindings"}[document["kind"]]
        name = document["metadata"]["name"]
        live = api.get(ADMISSION + plural + "/" + name, deadline=deadline)
        if (live.get("metadata", {}).get("deletionTimestamp")
                or normalized_spec(live) != normalized_spec(document)):
            raise Rejected("admission_guard_drift", unavailable=True)
        if document["kind"] == "ValidatingAdmissionPolicy":
            generation = live["metadata"].get("generation")
            status = live.get("status", {})
            if (not generation or status.get("observedGeneration") != generation
                    or (status.get("typeChecking") or {}).get("expressionWarnings")):
                raise Rejected("admission_guard_not_ready", unavailable=True)
        # Exclude changing status/managedFields from drift comparison, retain the exact spec.
        evidence[plural + "/" + name] = {"uid": live["metadata"]["uid"],
                                       "spec_hash": digest(normalized_spec(live))}
    lock = api.get(ADMISSION + "validatingadmissionpolicybindings/" + bootstrap,
                   deadline=deadline, missing=True)
    if lock is not None:
        raise Rejected("bootstrap_lock_bound", unavailable=True)
    return evidence


def reviewed_request(binding, config, policy, *, now=None):
    now = now or datetime.now(timezone.utc)
    try:
        spec = CommandSpec.model_validate(binding["command_spec"])
        if binding["cluster"] != config["cluster_id"] or spec.namespace != "k8sagentsystem":
            raise Rejected("scope_denied")
        op = resolve(spec)
        if (binding["operation_binding"] != operation_binding(spec, policy)
                or binding.get("policy_version") != STATIC_POLICY_VERSION
                or not policy.permits(binding["cluster"], spec.namespace, op.operation_id)):
            raise Rejected("operation_policy_changed")
        for key in ("plan_hash", "context_hash"):
            if not re.fullmatch(r"[0-9a-f]{64}", binding[key]):
                raise Rejected("plan_binding_invalid")
        snapshot = binding["snapshot"]
        collected = datetime.fromisoformat(snapshot["policy_facts"]["collected_at"])
        age = (now - collected).total_seconds()
        if not -30 <= age <= 900:
            raise Rejected("snapshot_expired")
        supplied = binding["dry_run_request"]
        restart_at = datetime(2000, 1, 1, tzinfo=timezone.utc)
        if op.subcommand == "restart":
            text = supplied["body"]["spec"]["template"]["metadata"]["annotations"][RESTART_KEY]
            if not isinstance(text, str) or len(text) > 64:
                raise Rejected("restart_timestamp_invalid")
            restart_at = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if restart_at.tzinfo is None or restart_at <= datetime(1970, 1, 1, tzinfo=timezone.utc):
                raise Rejected("restart_timestamp_invalid")
        expected = build_dry_run(spec, snapshot["target"], restart_at=restart_at)
        # Canonical JSON distinguishes bool/int, missing fields and null; Python == does not.
        if digest(expected) != digest(supplied):
            raise Rejected("reviewed_patch_mismatch")
        expected_diff = operation_diff(spec, snapshot["target"])
        if digest(binding.get("expected_diff")) != digest(expected_diff):
            raise Rejected("expected_diff_mismatch")
        return spec, expected
    except Rejected:
        raise
    except (ValueError, TypeError, KeyError, OverflowError):
        raise Rejected("binding_schema_invalid") from None


def selector_matches(selector, labels):
    if selector is None:
        return False  # policy/v1 null selector selects nothing; {} selects all.
    if (not isinstance(selector, dict) or set(selector) - {"matchLabels", "matchExpressions"}
            or not isinstance(labels, dict)):
        raise Rejected("selector_unknown", unavailable=True)
    if any(labels.get(k) != v for k, v in selector.get("matchLabels", {}).items()):
        return False
    for item in selector.get("matchExpressions", []):
        key, op, values = item["key"], item["operator"], item.get("values", [])
        if op == "In":
            match = key in labels and labels[key] in values
        elif op == "NotIn":
            match = key not in labels or labels[key] not in values
        elif op == "Exists":
            match = key in labels
        elif op == "DoesNotExist":
            match = key not in labels
        else:
            raise Rejected("selector_unknown", unavailable=True)
        if not match:
            return False
    return True


def collect(api, spec, expected, deadline):
    ns = spec.namespace
    target = api.get(expected["path"], deadline=deadline)
    namespace = api.get("/api/v1/namespaces/" + ns, deadline=deadline)
    documents = {}
    for key, path in (
        ("hpa", f"/apis/autoscaling/v2/namespaces/{ns}/horizontalpodautoscalers"),
        ("pdb", f"/apis/policy/v1/namespaces/{ns}/poddisruptionbudgets"),
        ("quota", f"/api/v1/namespaces/{ns}/resourcequotas"),
        ("limitrange", f"/api/v1/namespaces/{ns}/limitranges"),
    ):
        documents[key] = api.listing(path, deadline=deadline)
        if any(item.get("metadata", {}).get("namespace") != ns for item in documents[key]):
            raise Rejected("facts_namespace_mismatch", unavailable=True)
    return {"target": target, "namespace": namespace, **documents}


def check_facts(facts, spec, binding, policy):
    target, namespace = facts["target"], facts["namespace"]
    meta, body = target["metadata"], target["spec"]
    expected_meta = binding["snapshot"]["target"]
    if (target.get("apiVersion") != "apps/v1" or target.get("kind") != "Deployment"
            or (meta.get("namespace"), meta.get("name"), meta.get("uid"), meta.get("resourceVersion"))
            != (spec.namespace, spec.resource_name, expected_meta["uid"], expected_meta["resource_version"])
            or type(expected_meta["spec"].get("replicas")) is not int
            or body.get("replicas") != expected_meta["spec"].get("replicas")):
        raise Rejected("target_identity_changed")
    if (namespace.get("metadata", {}).get("name") != spec.namespace
            or namespace.get("metadata", {}).get("deletionTimestamp")
            or namespace.get("metadata", {}).get("labels", {}).get("ops-agent.io/enrolled") != "true"):
        raise Rejected("namespace_not_enrolled")
    if (meta.get("deletionTimestamp") or body.get("paused", False) is not False
            or body.get("strategy", {}).get("type") != "RollingUpdate"):
        raise Rejected("target_not_active_rolling_update")
    replicas = body.get("replicas")
    if type(replicas) is not int or replicas < 1:
        raise Rejected("replicas_unknown")
    hpa = False
    for item in facts["hpa"]:
        ref = item["spec"]["scaleTargetRef"]
        if not all(isinstance(ref.get(k), str) and ref[k] for k in ("apiVersion", "kind", "name")):
            raise Rejected("hpa_facts_unknown", unavailable=True)
        if ref["kind"] == "Deployment" and ref["name"] == spec.resource_name:
            if ref["apiVersion"] != "apps/v1":
                raise Rejected("hpa_facts_unknown", unavailable=True)
            hpa = True
    if spec.subcommand == "scale":
        rule = policy.rule("deployment.scale_up")
        desired = spec.arguments["replicas"]
        if hpa:
            raise Rejected("hpa_managed")
        if not replicas < desired <= min(50, rule.max_replicas, replicas + rule.max_increment):
            raise Rejected("scale_bounds")
    elif spec.subcommand == "restart":
        if replicas < 2:
            raise Rejected("restart_requires_multiple_replicas")
        old = body["template"].get("metadata", {}).get("annotations", {}).get(RESTART_KEY)
        new = binding["dry_run_request"]["body"]["spec"]["template"]["metadata"]["annotations"][RESTART_KEY]
        if old == new:
            raise Rejected("restart_noop")
    elif spec.subcommand in {"resources", "rollback"}:
        if replicas < 2:
            raise Rejected("template_change_requires_multiple_replicas")
        if spec.subcommand == "resources" and hpa:
            raise Rejected("hpa_managed")
        trusted = {**expected_meta, "spec": {"containers": body["template"]["spec"]["containers"]},
                   "image_independent_hash": image_independent_hash(body["template"])}
        try:
            template_guards(spec, trusted, policy.rule(resolve(spec).operation_id))
        except (ValueError, KeyError, TypeError):
            raise Rejected("template_action_precheck_failed") from None
    else:
        raise Rejected("unsupported_change")
    allowances = []
    labels = body["template"].get("metadata", {}).get("labels", {})
    for item in facts["pdb"]:
        if selector_matches(item.get("spec", {}).get("selector"), labels):
            status, metadata = item.get("status", {}), item["metadata"]
            value = status.get("disruptionsAllowed")
            if (not metadata.get("generation") or status.get("observedGeneration") != metadata["generation"]
                    or type(value) is not int or value < 0 or metadata.get("deletionTimestamp")):
                raise Rejected("pdb_facts_unknown", unavailable=True)
            allowances.append(value)
    if spec.subcommand in {"restart", "resources", "rollback"} and allowances and min(allowances) <= 0:
        raise Rejected("pdb_blocks_restart")
    # Deployment dry-run does NOT create Pods. New template actions also need
    # conservative accounting; unsupported constraints still fail closed.
    if spec.subcommand in {"resources", "rollback"}:
        from app.operations.constraints import check_constraints
        try:
            check_constraints(facts, apply_request(target, binding["dry_run_request"]))
        except (ValueError, KeyError, TypeError):
            raise Rejected("quota_or_limitrange_rejected", unavailable=True) from None
    elif facts["quota"] or facts["limitrange"]:
        raise Rejected("quota_or_limitrange_requires_review", unavailable=True)


def merge_patch(document, patch):
    if not isinstance(patch, dict):
        return deepcopy(patch)
    result = deepcopy(document) if isinstance(document, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result


def comparable(document):
    result = deepcopy(document)
    for key in ("generation", "managedFields"):
        result.get("metadata", {}).pop(key, None)
    return result


def run_validation(api, binding, spec, expected, policy, guards, *, deadline):
    guard_before = verify_guards(api, guards, deadline)
    before = collect(api, spec, expected, deadline)
    check_facts(before, spec, binding, policy)
    response = patch_api(api, expected, deadline=deadline)
    if digest(comparable(response)) != digest(comparable(apply_request(before["target"], expected))):
        raise Rejected("dry_run_response_diff")
    after = collect(api, spec, expected, deadline)
    if digest(before["target"]) != digest(after["target"]):
        raise Rejected("target_changed_during_validation")
    if digest(before) != digest(after):
        raise Rejected("policy_facts_changed")
    guard_after = verify_guards(api, guards, deadline)
    if digest(guard_before) != digest(guard_after):
        raise Rejected("admission_guard_changed", unavailable=True)
    return {"request_hash": digest(expected), "target_before_hash": digest(before["target"]),
            "target_after_hash": digest(after["target"]), "response_hash": digest(response),
            "facts_hash": digest(before), "guard_hash": digest(guard_before),
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "plan_hash": binding["plan_hash"], "context_hash": binding["context_hash"],
            "quota_assessment": ("conservative_pod_resources_and_surge" if before["quota"] or before["limitrange"]
                                 else "no_resourcequota_or_limitrange"),
            "limitations": ["Deployment dry-run does not create Pods or prove scheduling/rollout health.",
                            "No capacity reservation, approval or repair execution."]}
