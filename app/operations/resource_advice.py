"""Versioned, deterministic review suggestions; never an executable CommandPlan."""
import math
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

VERSION = "pr12-resource-advice-v1"
MIN_WINDOW = 1800
MAX_AGE = 120


def quantity(value, resource):
    if value is None:
        return None
    text = str(value)
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([a-zA-Z]*)", text)
    if not match:
        raise ValueError("unsupported_resource_quantity")
    factors = {"": 1, "m": .001, "u": .000001, "n": .000000001} if resource == "cpu" else {
        "": 1, "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40,
        "k": 1000, "M": 10**6, "G": 10**9, "T": 10**12}
    if match[2] not in factors:
        raise ValueError("unsupported_resource_quantity")
    try:
        result = float(Decimal(match[1]) * Decimal(str(factors[match[2]])))
    except (InvalidOperation, OverflowError):
        raise ValueError("invalid_resource_quantity") from None
    if not math.isfinite(result) or result < 0:
        raise ValueError("invalid_resource_quantity")
    return result


def samples(history, name, container, pods, start, end, step):
    section = history.get(name, {})
    if section.get("status") != "ok":
        raise ValueError("resource_history_missing")
    values = []
    seen = set()
    for series in section.get("series", []):
        labels = series.get("metric", {})
        pod = labels.get("pod")
        if labels.get("container") != container or pod not in pods:
            continue
        if pod in seen:
            raise ValueError("ambiguous_container_series")
        seen.add(pod)
        points = series.get("values", [])
        parsed = [(float(ts), float(v)) for ts, v in points]
        if (len(parsed) < 20 or any(not math.isfinite(ts) or not math.isfinite(v) or v < 0
            or not start <= ts <= end for ts, v in parsed)
            or parsed[0][0] > start + step or parsed[-1][0] < end - step
            or any(not 0 < b[0] - a[0] <= 2 * step for a, b in zip(parsed, parsed[1:]))):
            raise ValueError("resource_history_incomplete")
        values.extend(v for _, v in parsed)
    if seen != pods:
        raise ValueError("resource_history_pod_coverage_incomplete")
    return sorted(values)


def recommend(payload, *, now):
    result = {"version": VERSION, "mode": "suggestion_only", "executable": False, "items": [],
        "method": "CPU request 按第95百分位×1.25，内存 request 按峰值×1.25；CPU limit 至少为建议 request 的2倍，内存 limit 至少为峰值的1.5倍。建议不降低已有配置。",
        "limitations": ["仅代表采样窗口，需人工核对业务峰值、OOM/节流、配额和 LimitRange", "不生成可执行方案，不改变审批或执行白名单"]}
    try:
        target = payload["target"]
        if target.get("kind") != "Deployment" or not target.get("uid"):
            raise ValueError("deployment_snapshot_required")
        history = payload["metrics"]["resource_history"]
        start_time = datetime.fromisoformat(history["start"])
        end_time = datetime.fromisoformat(history["end"])
        if start_time.utcoffset() is None or end_time.utcoffset() is None or now.utcoffset() is None:
            raise ValueError("resource_history_clock_invalid")
        start, end = start_time.timestamp(), end_time.timestamp()
        step = history["step_seconds"]
        if not 1 <= step <= 300 or end - start < MIN_WINDOW or not 0 <= now.timestamp() - end <= MAX_AGE:
            raise ValueError("resource_history_stale_or_short")
        pods = {p["name"] for p in payload["pods"]["items"] if p.get("target_match") is True}
        if not pods or any(x in payload.get("missing", []) for x in ("pods_truncated", "pod_membership_unverified")):
            raise ValueError("target_pod_membership_incomplete")
        containers = target["spec"]["containers"]
        names = [c["name"] for c in containers]
        if not names or len(set(names)) != len(names):
            raise ValueError("container_snapshot_invalid")
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        result.update(status="insufficient_evidence", reason=str(error) if isinstance(error, ValueError) else "resource_history_missing")
        return result
    for container in containers:
        item = {"container": container["name"], "current": container.get("resources", {}), "proposed": None}
        try:
            cpu = samples(history, "cpu", container["name"], pods, start, end, step)
            memory = samples(history, "memory", container["name"], pods, start, end, step)
            current = container.get("resources")
            if not isinstance(current, dict):
                raise ValueError("resource_configuration_missing")
            requests, limits = current.get("requests", {}), current.get("limits", {})
            old_cpu_request = quantity(requests.get("cpu"), "cpu") or 0
            old_mem_request = quantity(requests.get("memory"), "memory") or 0
            old_cpu_limit = quantity(limits.get("cpu"), "cpu") or 0
            old_mem_limit = quantity(limits.get("memory"), "memory") or 0
            p95 = cpu[max(0, math.ceil(len(cpu) * .95) - 1)]
            peak = memory[-1]
            if p95 <= 0 or peak <= 0 or p95 > 128 or peak > 1024**4:
                raise ValueError("resource_usage_outside_advice_bounds")
            cpu_request = math.ceil(max(.01, p95 * 1.25, old_cpu_request) * 1000 / 10) * 10
            mem_request = math.ceil(max(16 * 2**20, peak * 1.25, old_mem_request) / 2**20)
            cpu_limit = math.ceil(max(cpu_request / 1000 * 2, old_cpu_limit) * 1000 / 10) * 10
            mem_limit = math.ceil(max(mem_request * 2**20, peak * 1.5, old_mem_limit) / 2**20)
            item.update(status="review_required", proposed={"requests": {"cpu": f"{cpu_request}m", "memory": f"{mem_request}Mi"},
                "limits": {"cpu": f"{cpu_limit}m", "memory": f"{mem_limit}Mi"}},
                evidence={"cpu_p95_cores": p95, "memory_peak_bytes": peak, "pods": sorted(pods),
                    "cpu_samples": len(cpu), "memory_samples": len(memory), "start": history["start"], "end": history["end"]})
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            item.update(status="insufficient_evidence", reason=str(error) if isinstance(error, ValueError) else "resource_history_invalid")
        result["items"].append(item)
    result["status"] = "review_required" if all(i["proposed"] for i in result["items"]) else "insufficient_evidence"
    return result
