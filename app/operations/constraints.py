"""Conservative Pod admission estimates. Deployment dry-run alone is insufficient."""
import math
from app.operations.resource_advice import quantity


def pod_resources(template):
    spec = template["spec"]
    # Restartable init/sidecars and Pod-level resources need separate accounting.
    if spec.get("resources") or any(c.get("restartPolicy") for c in spec.get("initContainers", [])):
        raise ValueError("pod_resource_accounting_requires_review")
    result = {}
    for section in ("requests", "limits"):
        for resource in ("cpu", "memory"):
            def amount(c):
                value = quantity(c.get("resources", {}).get(section, {}).get(resource), resource)
                if value is None:
                    raise ValueError("complete_pod_resources_required")
                return value
            regular = sum(amount(c) for c in spec["containers"])
            initial = max((amount(c) for c in spec.get("initContainers", [])), default=0)
            overhead = quantity(spec.get("overhead", {}).get(resource, "0"), resource)
            result[f"{section}.{resource}"] = max(regular, initial) + overhead
    return result


def check_constraints(facts, proposed):
    """Reject unknown scopes/types; reserve worst-case rollout surge in estimates."""
    if not facts["quota"] and not facts["limitrange"]:
        return
    old, new = facts["target"]["spec"], proposed["spec"]
    values, previous = pod_resources(new["template"]), pod_resources(old["template"])
    for limit in facts["limitrange"]:
        for row in limit.get("spec", {}).get("limits", []):
            kind = row.get("type")
            if kind == "PersistentVolumeClaim":
                continue
            if kind not in {"Container", "Pod"}:
                raise ValueError("limitrange_type_requires_review")
            candidates = new["template"]["spec"]["containers"] + new["template"]["spec"].get("initContainers", [])
            for resource in ("cpu", "memory"):
                pairs = ([(values[f"requests.{resource}"], values[f"limits.{resource}"])] if kind == "Pod" else
                    [(quantity(c.get("resources", {}).get("requests", {}).get(resource), resource),
                      quantity(c.get("resources", {}).get("limits", {}).get(resource), resource)) for c in candidates])
                for request, ceiling in pairs:
                    if request is None or ceiling is None:
                        raise ValueError("limitrange_resources_unknown")
                    minimum = row.get("min", {}).get(resource)
                    maximum = row.get("max", {}).get(resource)
                    ratio = row.get("maxLimitRequestRatio", {}).get(resource)
                    if ((minimum is not None and min(request, ceiling) < quantity(minimum, resource))
                        or (maximum is not None and max(request, ceiling) > quantity(maximum, resource))
                        or (ratio is not None and (request <= 0 or ceiling / request > quantity(ratio, "cpu")))):
                        raise ValueError("limitrange_bounds_exceeded")
    surge = new.get("strategy", {}).get("rollingUpdate", {}).get("maxSurge", "25%")
    replicas = new["replicas"]
    if type(surge) is int and surge >= 0:
        extra = surge
    elif isinstance(surge, str) and surge.endswith("%") and surge[:-1].isdigit() and int(surge[:-1]) <= 100:
        extra = math.ceil(replicas * int(surge[:-1]) / 100)
    else:
        raise ValueError("rollout_surge_unknown")
    for quota in facts["quota"]:
        spec, status = quota.get("spec", {}), quota.get("status", {})
        if (spec.get("scopes") or spec.get("scopeSelector") or not spec.get("hard")
            or status.get("hard") != spec["hard"] or quota.get("metadata", {}).get("deletionTimestamp")):
            raise ValueError("quota_facts_incomplete_or_scoped")
        for key, hard in spec["hard"].items():
            alias = {"cpu": "requests.cpu", "memory": "requests.memory"}.get(key, key)
            if alias not in {*values, "pods", "count/pods"} or key not in status.get("used", {}):
                raise ValueError("quota_resource_requires_review")
            resource = "cpu" if alias.endswith("cpu") else "memory"
            limit, used = quantity(hard, resource), quantity(status["used"][key], resource)
            if alias in {"pods", "count/pods"}:
                needed = extra
            else:
                needed = max(0, values[alias] - previous[alias]) * replicas + values[alias] * extra
            if used + needed > limit:
                raise ValueError("quota_headroom_insufficient")
