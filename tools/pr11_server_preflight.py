"""Read-only PR11 server preflight. Python 3 stdlib and kubectl only.

Run on the Kubernetes administration server with its existing kubeconfig.
No Secret reads, exec, apply, patch, scale, or database operations.
"""
import argparse
import datetime
import json
import pathlib
import shutil
import subprocess
import urllib.parse
import urllib.request


def kube(*args):
    try:
        result = subprocess.run(
            ["kubectl", "--request-timeout=10s", *args, "-o", "json"],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if result.returncode:
            return {"error": result.stderr.strip()[:1200]}
        return json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return {"error": str(exc)[:1200]}


def items(document):
    return document.get("items", [])


def metadata(document):
    data = document.get("metadata", {})
    return {key: data.get(key) for key in ("name", "namespace", "uid")}


def prometheus(origin, path, query=None):
    try:
        url = origin.rstrip("/") + path
        if query:
            url += "?" + urllib.parse.urlencode({"query": query})
        # Do not inherit proxy settings or follow redirects to other origins.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(url, timeout=10) as response:
            body = response.read(2_000_001)
        if len(body) > 2_000_000:
            return {"error": "response exceeds 2 MB limit"}
        return json.loads(body) if path.startswith("/api/") else body.decode().strip()
    except Exception as exc:
        return {"error": str(exc)[:1200]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="pr11-server-preflight.json")
    args = parser.parse_args()
    report = {"checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "namespace": "k8sagentsystem", "read_only": True,
              "kubectl_available": bool(shutil.which("kubectl"))}
    if report["kubectl_available"]:
        report["version"] = kube("version")
        deployments = kube("get", "deployments", "-n", "k8sagentsystem")
        report["deployments"] = deployments if "error" in deployments else [
            {**metadata(d), "generation": d["metadata"].get("generation"),
             "replicas": d["spec"].get("replicas"), "status": d.get("status"),
             "containers": [{"name": c["name"], "image": c["image"],
                              "ports": c.get("ports", [])}
                             for c in d["spec"]["template"]["spec"]["containers"]],
             "service_account": d["spec"]["template"]["spec"].get("serviceAccountName"),
             "volumes": [{"name": v["name"], "configMap": v.get("configMap", {}).get("name")}
                         for v in d["spec"]["template"]["spec"].get("volumes", [])]}
            for d in items(deployments)]
        for resource in ("validatingadmissionpolicies", "validatingadmissionpolicybindings"):
            data = kube("get", resource)
            report[resource] = data if "error" in data else [
                {**metadata(d), "spec": d.get("spec"), "status": d.get("status")}
                for d in items(data) if d["metadata"]["name"].startswith("pr10-executor")]
        for resource in ("services", "networkpolicies"):
            data = kube("get", resource, "-n", "k8sagentsystem")
            report[resource] = data if "error" in data else [
                {**metadata(d), "spec": d.get("spec")} for d in items(data)]
        # Inspect operator selectors, not Prometheus Secret or ConfigMap contents.
        data = kube("get", "prometheuses.monitoring.coreos.com", "-A")
        fields = ("serviceMonitorSelector", "serviceMonitorNamespaceSelector", "podMonitorSelector",
                  "podMonitorNamespaceSelector", "ruleSelector", "ruleNamespaceSelector",
                  "scrapeInterval", "evaluationInterval", "externalUrl", "routePrefix")
        report["prometheus_operator"] = data if "error" in data else [
            {**metadata(d), "selectors": {k: d.get("spec", {}).get(k) for k in fields}}
            for d in items(data)]
        for resource in ("servicemonitors.monitoring.coreos.com", "prometheusrules.monitoring.coreos.com"):
            data = kube("get", resource, "-A")
            report[resource] = data if "error" in data else [
                {**metadata(d), "labels": d["metadata"].get("labels", {})} for d in items(data)]
        data = kube("get", "services", "-A")
        report["metrics_services"] = data if "error" in data else [
            {**metadata(d), "spec": d.get("spec")} for d in items(data)
            if any(p.get("nodePort") == 30090 for p in d.get("spec", {}).get("ports", []))]
    origin = "http://192.168.3.221:30090"
    report["prometheus"] = {"origin": origin,
        "ready": prometheus(origin, "/-/ready"),
        "business_series": prometheus(origin, "/api/v1/query",
            'count by (__name__,job) ({namespace="k8sagentsystem",__name__=~".*(http_request|request_duration|latency).*"})'),
        "scrape_status": prometheus(origin, "/api/v1/query", 'up{namespace="k8sagentsystem"}')}
    pathlib.Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Read-only report written:", args.output)
    print("kubectl available:", report["kubectl_available"])
    print("Prometheus readiness:", report["prometheus"]["ready"])
    print("No cluster or database configuration was modified.")


if __name__ == "__main__":
    main()
