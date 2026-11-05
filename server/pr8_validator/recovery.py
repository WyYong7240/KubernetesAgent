"""Linked inverse-scale validator. No CommandSpec or arbitrary shrink API."""
from copy import deepcopy
from app.operations.registry import digest
from app.policy.schemas import CommandSpec
from server.pr8_validator.validation import collect, selector_matches, merge_patch


def validate_inverse(api, execution, task, policy, *, deadline):
    b = execution.binding["approval_binding"]["validation_binding"]
    spec = CommandSpec.model_validate(b["command_spec"])
    request = b["dry_run_request"]
    facts = collect(api,spec,request,deadline)
    target, namespace = facts["target"],facts["namespace"]
    meta,body = target["metadata"],target["spec"]
    grant = execution.binding["approval_binding"]["compensation"]
    baseline = grant["baseline_replicas"]
    applied = task.binding["application"]["after"]
    if (meta.get("uid") != execution.target_uid or meta.get("deletionTimestamp")
        or digest(body) != applied["spec_hash"] or meta.get("generation") != applied["generation"]
        or namespace.get("metadata",{}).get("labels",{}).get("ops-agent.io/enrolled") != "true"
        or namespace.get("metadata",{}).get("deletionTimestamp")
        or body.get("paused",False) or body.get("strategy",{}).get("type") != "RollingUpdate"
        or type(baseline) is not int or baseline != b["snapshot"]["target"]["spec"]["replicas"]
        or not 1 <= baseline < body["replicas"] <= baseline+5
        or not policy.permits(execution.cluster,execution.namespace,"deployment.scale_up")
        or facts["quota"] or facts["limitrange"]):
        raise ValueError("inverse_target_or_scope_changed")
    for hpa in facts["hpa"]:
        ref = hpa["spec"]["scaleTargetRef"]
        if ref.get("name")==execution.target_name and ref.get("kind")=="Deployment":
            raise ValueError("inverse_hpa_managed")
        if not all(isinstance(ref.get(k),str) and ref[k] for k in ("name","kind","apiVersion")):
            raise ValueError("inverse_hpa_unknown")
    for pdb in facts["pdb"]:
        if selector_matches(pdb.get("spec",{}).get("selector"),body["template"].get("metadata",{}).get("labels",{})):
            status,metadata=pdb.get("status",{}),pdb["metadata"]
            if (not metadata.get("generation") or status.get("observedGeneration")!=metadata["generation"]
                or type(status.get("disruptionsAllowed")) is not int
                or status["disruptionsAllowed"] < body["replicas"]-baseline or metadata.get("deletionTimestamp")):
                raise ValueError("inverse_pdb_blocked_or_unknown")
    patch={"metadata":{"uid":execution.target_uid,"resourceVersion":meta["resourceVersion"]},"spec":{"replicas":baseline}}
    response=api.request("PATCH",request["path"],deadline=deadline,
                         query={"dryRun":"All","fieldValidation":"Strict"},body=patch)
    expected=merge_patch(target,patch)
    # Dry-run may omit generation/managedFields; compare spec and immutable identity.
    if response["metadata"]["uid"] != execution.target_uid or digest(response["spec"]) != digest(expected["spec"]):
        raise ValueError("inverse_dry_run_diff")
    after=collect(api,spec,request,deadline)
    if digest(facts)!=digest(after):
        raise ValueError("inverse_facts_changed")
    return deepcopy(target),patch
