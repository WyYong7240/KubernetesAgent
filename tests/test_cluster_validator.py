"""Independent service regressions; fake API records every attempted mutation."""
import base64
from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

import pytest
import yaml

from app.operations.policy import OperationPolicy, operation_binding, STATIC_POLICY_VERSION
from app.operations.registry import build_dry_run, digest
from app.policy.schemas import CommandSpec
from app.validation.contracts import StageResult, require_pass_evidence
from server.pr8_validator.kube import IDENTITY, KubeClient, Rejected, projected_token
from server.pr8_validator.service import Validator, load_guards, parse_request
from server.pr8_validator.validation import ADMISSION, BOOTSTRAP, merge_patch, selector_matches

ROOT = Path(__file__).resolve().parents[1]
POLICY = OperationPolicy(policy_version="pr8-default-v1", cluster_ids=("cluster-192-168-3-221",),
                         namespaces=("k8sagentsystem",))


def reseal(request):
    b = request["binding"]
    b["binding_hash"] = digest({k: v for k, v in b.items() if k != "binding_hash"})
    return request


def fixture(action="scale", name="any-deployment"):
    spec = CommandSpec(subcommand=action, namespace="k8sagentsystem", resource_kind="Deployment",
                       resource_name=name, arguments={"replicas": 3} if action == "scale" else {"action": "restart"})
    target = {"kind": "Deployment", "namespace": spec.namespace, "name": name,
              "uid": "target-uid", "resource_version": "123", "spec": {"replicas": 2}}
    binding = {"cluster": POLICY.cluster_ids[0], "command_spec": spec.model_dump(mode="json"),
               "operation_binding": operation_binding(spec, POLICY), "policy_version": STATIC_POLICY_VERSION,
               "plan_hash": "a" * 64, "context_hash": "b" * 64,
               "snapshot": {"target": target, "policy_facts": {
                   "collected_at": datetime.now(timezone.utc).isoformat()}},
               "dry_run_request": build_dry_run(spec, target, restart_at=datetime.now(timezone.utc))}
    binding["expected_diff"] = ({"spec.replicas": {"before": 2, "after": 3}} if action == "scale" else
        {"spec.template.metadata.annotations.kubectl.kubernetes.io/restartedAt": "planned rolling restart"})
    return reseal({"validation_id": str(uuid4()), "attempt": 1, "stage": "dry_run", "binding": binding})


class API:
    def __init__(self):
        self.calls = []
        self.documents = {}
        for doc in load_guards(ROOT / "deploy/pr8-cluster"):
            plural = "validatingadmissionpolicies" if doc["kind"] == "ValidatingAdmissionPolicy" else "validatingadmissionpolicybindings"
            doc["metadata"].update(uid=doc["metadata"]["name"], generation=1)
            doc["status"] = {"observedGeneration": 1}
            self.documents[ADMISSION + plural + "/" + doc["metadata"]["name"]] = doc
        self.namespace = {"metadata": {"name": "k8sagentsystem", "uid": "ns", "resourceVersion": "100",
                                      "labels": {"ops-agent.io/enrolled": "true"}}}
        self.target = {"apiVersion": "apps/v1", "kind": "Deployment",
                       "metadata": {"namespace": "k8sagentsystem", "name": "any-deployment", "uid": "target-uid",
                                    "resourceVersion": "123", "generation": 3},
                       "spec": {"replicas": 2, "strategy": {"type": "RollingUpdate"},
                                "template": {"metadata": {"labels": {"app": "web"}, "creationTimestamp": None},
                                             "spec": {"containers": [{"name": "web", "image": "test:1"}]}}},
                       "status": {"availableReplicas": 2}}
        self.lists = {"hpa": [], "pdb": [], "quota": [], "limitrange": []}
        self.patch_hook = None

    def get(self, path, *, deadline, missing=False):
        self.calls.append(("GET", path))
        if path in self.documents:
            return deepcopy(self.documents[path])
        if path.endswith("/" + BOOTSTRAP) and missing:
            return None
        if path.startswith("/api/v1/namespaces/") and path.count("/") == 4:
            return deepcopy(self.namespace)
        if "/deployments/" in path:
            return deepcopy(self.target)
        raise AssertionError("Unexpected path: " + path)

    def listing(self, path, *, deadline):
        self.calls.append(("GET", path))
        key = {"horizontalpodautoscalers": "hpa", "poddisruptionbudgets": "pdb",
               "resourcequotas": "quota", "limitranges": "limitrange"}[path.rsplit("/", 1)[1]]
        return deepcopy(self.lists[key])

    def request(self, method, path, *, deadline, query, body):
        assert method == "PATCH"
        assert query == {"dryRun": "All", "fieldValidation": "Strict"}
        assert body["metadata"] == {"uid": "target-uid", "resourceVersion": "123"}
        assert path == "/apis/apps/v1/namespaces/k8sagentsystem/deployments/" + self.target["metadata"]["name"]
        self.calls.append((method, path))
        response = merge_patch(self.target, body)
        response["metadata"]["generation"] += 1
        response["metadata"]["managedFields"] = [{"manager": "apiserver"}]
        if self.patch_hook:
            self.patch_hook(self, response)
        return response


def service(tmp_path, api=None):
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(POLICY.model_dump_json(), encoding="utf-8")
    api = api or API()
    return Validator({"cluster_id": POLICY.cluster_ids[0], "policy_file": str(policy_file),
                      "database": str(tmp_path / "jobs.sqlite3"), "guard_directory": str(ROOT / "deploy/pr8-cluster")}, api=api)


def patches(api):
    return [call for call in api.calls if call[0] == "PATCH"]


@pytest.mark.parametrize("action", ["scale", "restart"])
def test_success_bound_evidence_and_retry_without_second_patch(tmp_path, action):
    validator = service(tmp_path)
    request = fixture(action)
    result = validator.execute(request)
    require_pass_evidence(StageResult.model_validate(result))
    assert result["outcome"] == "passed"
    assert result["evidence"]["request_hash"] == digest(request["binding"]["dry_run_request"])
    assert result["evidence"]["target_before_hash"] == result["evidence"]["target_after_hash"]
    request["attempt"] = 2
    retry = validator.execute(request)
    assert retry == {**result, "attempt": 2}
    assert len(patches(validator.api)) == 1


@pytest.mark.parametrize("name", ["pr8-test-web", "second-deployment", "another.web"])
def test_all_deployment_names_in_namespace_are_allowed(tmp_path, name):
    api = API()
    api.target["metadata"]["name"] = name
    assert service(tmp_path, api).execute(fixture(name=name))["outcome"] == "passed"


@pytest.mark.parametrize("change,code", [
    (lambda b: b["dry_run_request"]["query"].pop("dryRun"), "reviewed_patch_mismatch"),
    (lambda b: b["dry_run_request"].update(path="/api/v1/secrets"), "reviewed_patch_mismatch"),
    (lambda b: b["dry_run_request"]["body"]["spec"].update(template={}), "reviewed_patch_mismatch"),
    (lambda b: b["operation_binding"].update(registry_digest="f" * 64), "operation_policy_changed"),
    (lambda b: b["operation_binding"].update(policy_digest="f" * 64), "operation_policy_changed"),
    (lambda b: b["snapshot"]["policy_facts"].update(collected_at="2000-01-01T00:00:00+00:00"), "snapshot_expired"),
    (lambda b: b.update(plan_hash="invalid"), "plan_binding_invalid"),
    (lambda b: b.update(expected_diff={}), "expected_diff_mismatch"),
])
def test_tampered_semantics_cannot_reach_api_even_if_hash_resealed(tmp_path, change, code):
    validator = service(tmp_path)
    request = fixture()
    change(request["binding"])
    result = validator.execute(reseal(request))
    assert result["error_code"] == code
    assert validator.api.calls == []


@pytest.mark.parametrize("replicas", [2, 1, 8, 51])
def test_scale_guard_rechecks_live_replicas(tmp_path, replicas):
    validator = service(tmp_path)
    request = fixture()
    request["binding"]["command_spec"]["arguments"]["replicas"] = replicas
    request["binding"]["dry_run_request"]["body"]["spec"]["replicas"] = replicas
    request["binding"]["expected_diff"]["spec.replicas"]["after"] = replicas
    result = validator.execute(reseal(request))
    assert result["outcome"] != "passed"
    assert result["error_code"] == ("binding_schema_invalid" if replicas > 50 else "scale_bounds")
    assert patches(validator.api) == []


@pytest.mark.parametrize("which", ["quota", "limitrange"])
def test_pod_constraints_cannot_be_falsely_proved_by_deployment_dry_run(tmp_path, which):
    api = API()
    api.lists[which] = [{"metadata": {"namespace": "k8sagentsystem", "name": "constraint"}}]
    result = service(tmp_path, api).execute(fixture())
    assert result["error_code"] == "quota_or_limitrange_requires_review"
    assert result["outcome"] == "unavailable"
    assert patches(api) == []


def test_live_hpa_blocks_scale(tmp_path):
    api = API()
    api.lists["hpa"] = [{"metadata": {"namespace": "k8sagentsystem"}, "spec": {
        "scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "any-deployment"}}}]
    assert service(tmp_path, api).execute(fixture())["error_code"] == "hpa_managed"
    assert patches(api) == []


@pytest.mark.parametrize("observed,allowance,code", [(1, 0, "pdb_blocks_restart"), (0, 1, "pdb_facts_unknown")])
def test_live_pdb_blocks_restart_or_stale_status(tmp_path, observed, allowance, code):
    api = API()
    api.lists["pdb"] = [{"metadata": {"namespace": "k8sagentsystem", "generation": 1},
                         "spec": {"selector": {"matchLabels": {"app": "web"}}},
                         "status": {"observedGeneration": observed, "disruptionsAllowed": allowance}}]
    assert service(tmp_path, api).execute(fixture("restart"))["error_code"] == code
    assert patches(api) == []


@pytest.mark.parametrize("mode,code", [("rv", "target_identity_changed"), ("uid", "target_identity_changed"),
                                       ("enrolled", "namespace_not_enrolled"), ("paused", "target_not_active_rolling_update")])
def test_live_target_identity_and_enrollment(tmp_path, mode, code):
    api = API()
    if mode in {"rv", "uid"}:
        api.target["metadata"]["resourceVersion" if mode == "rv" else "uid"] = "changed"
    elif mode == "enrolled":
        api.namespace["metadata"]["labels"] = {}
    else:
        api.target["spec"]["paused"] = True
    assert service(tmp_path, api).execute(fixture())["error_code"] == code
    assert patches(api) == []


@pytest.mark.parametrize("mode,code", [("drift", "admission_guard_drift"), ("stale", "admission_guard_not_ready"),
                                       ("warnings", "admission_guard_not_ready"), ("lock", "bootstrap_lock_bound")])
def test_admission_integrity_is_required_before_patch(tmp_path, mode, code):
    api = API()
    policy = api.documents[ADMISSION + "validatingadmissionpolicies/pr8-validator-dry-run-scope"]
    if mode == "drift":
        policy["spec"]["failurePolicy"] = "Ignore"
    elif mode == "stale":
        policy["status"]["observedGeneration"] = 0
    elif mode == "warnings":
        policy["status"]["typeChecking"] = {"expressionWarnings": [{"warning": "bad"}]}
    else:
        api.documents[ADMISSION + "validatingadmissionpolicybindings/" + BOOTSTRAP] = {"spec": {}}
    assert service(tmp_path, api).execute(fixture())["error_code"] == code
    assert patches(api) == []


@pytest.mark.parametrize("mode,code", [("response", "dry_run_response_diff"),
                                       ("target", "target_changed_during_validation"),
                                       ("facts", "policy_facts_changed"),
                                       ("guard", "admission_guard_drift")])
def test_changes_during_validation_never_produce_pass(tmp_path, mode, code):
    api = API()
    def hook(api, response):
        if mode == "response":
            response["spec"]["template"]["spec"]["containers"][0]["image"] = "injected"
        elif mode == "target":
            api.target["metadata"]["resourceVersion"] = "124"
        elif mode == "facts":
            api.namespace["metadata"]["resourceVersion"] = "101"
        else:
            api.documents[ADMISSION + "validatingadmissionpolicies/pr8-validator-dry-run-scope"]["spec"]["failurePolicy"] = "Ignore"
    api.patch_hook = hook
    assert service(tmp_path, api).execute(fixture())["error_code"] == code


def test_cache_rechecks_facts_and_expiry_without_repeating_patch(tmp_path):
    validator = service(tmp_path)
    request = fixture()
    assert validator.execute(request)["outcome"] == "passed"
    validator.api.namespace["metadata"]["resourceVersion"] = "new"
    assert validator.execute(request)["error_code"] == "cached_report_facts_changed"
    validator.db.execute("UPDATE jobs SET finished=?", (time.time() - 61,))
    validator.db.commit()
    assert validator.execute(request)["error_code"] == "cached_report_expired"
    assert len(patches(validator.api)) == 1


def test_persistent_interruption_and_conflict_do_not_repeat_patch(tmp_path):
    validator = service(tmp_path)
    request = fixture()
    validator.db.execute("INSERT INTO jobs VALUES (?,?,'RUNNING',NULL,NULL)",
                         (request["validation_id"], request["binding"]["binding_hash"]))
    validator.db.commit()
    validator.db.close()
    recovered = service(tmp_path)
    assert recovered.execute(request)["error_code"] == "previous_attempt_interrupted"
    request["binding"]["plan_hash"] = "c" * 64
    with pytest.raises(ValueError, match="idempotency_conflict"):
        recovered.execute(reseal(request))
    assert recovered.api.calls == []


@pytest.mark.parametrize("raw", [b'{"attempt":1,"attempt":2}', b'{"binding":NaN}', b'[]'])
def test_request_parser_rejects_duplicate_nonfinite_and_nonobject(raw):
    with pytest.raises(ValueError):
        parse_request(raw)


@pytest.mark.parametrize("key,value", [("stage", "sandbox"), ("attempt", True), ("attempt", 0)])
def test_request_protocol_is_strict(key, value):
    request = fixture()
    request[key] = value
    with pytest.raises(ValueError):
        parse_request(json.dumps(request).encode())


def token(subject=IDENTITY, expiry=None, nonce="a"):
    claims = {"sub": subject, "exp": int(time.time() + 3600) if expiry is None else expiry, "nonce": nonce}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return "header." + payload + ".signature"


def test_projected_token_rotation_and_expiry(tmp_path):
    path = tmp_path / "token"
    path.write_text(token(nonce="one"))
    before = projected_token(path)
    replacement = tmp_path / "new-token"
    replacement.write_text(token(nonce="two"))
    replacement.replace(path)
    assert projected_token(path) != before
    for bad in (token(subject="admin"), token(expiry=int(time.time() + 5)), "malformed"):
        path.write_text(bad)
        with pytest.raises(Rejected, match="projected_credential_unavailable"):
            projected_token(path)


def test_http_transport_reopens_token_and_does_not_follow_redirect(tmp_path, monkeypatch):
    import server.pr8_validator.kube as module
    path = tmp_path / "token"
    path.write_text(token(nonce="first"))
    sent = []
    statuses = [200, 200, 302]
    class Response:
        fp = None
        def __init__(self, status):
            self.status, self.raw = status, b'{"kind":"Deployment"}'
        def read1(self, size):
            result, self.raw = self.raw[:size], self.raw[size:]
            return result
    class Connection:
        def __init__(self, host, port, *, context, timeout):
            assert (host, port) == ("kubernetes.default.svc", 443)
            assert 0 < timeout <= 4
        def request(self, method, target, *, body, headers):
            sent.append((method, target, headers["Authorization"]))
        def getresponse(self):
            return Response(statuses.pop(0))
        def close(self):
            pass
    monkeypatch.setattr(module.http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(module.ssl, "create_default_context", lambda **_: type("Context", (), {})())
    client = KubeClient(endpoint="https://kubernetes.default.svc:443", ca_file="ca", token_file=path)
    client.get("/api/v1/namespaces/k8sagentsystem", deadline=time.monotonic() + 20)
    path.write_text(token(nonce="second"))
    client.get("/api/v1/namespaces/k8sagentsystem", deadline=time.monotonic() + 20)
    assert sent[0][2] != sent[1][2]
    with pytest.raises(Rejected, match="api_unavailable"):
        client.get("/api/v1/namespaces/k8sagentsystem", deadline=time.monotonic() + 20)
    assert len(sent) == 3
    with pytest.raises(ValueError, match="server_dry_run_required"):
        client.request("PATCH", "/unsafe", deadline=time.monotonic() + 20, query={})


def test_paginated_facts_are_unknown_instead_of_empty_success():
    client = KubeClient(endpoint="https://example.test", ca_file="ca", token_file="token")
    client.request = lambda *a, **kw: {"items": [], "metadata": {"continue": "more"}}
    with pytest.raises(Rejected, match="facts_incomplete"):
        client.listing("/api/v1/namespaces/k8sagentsystem/resourcequotas", deadline=time.monotonic() + 10)


def test_selector_semantics():
    assert not selector_matches(None, {})
    assert selector_matches({}, {})
    assert selector_matches({"matchExpressions": [{"key": "app", "operator": "NotIn", "values": ["x"]}]}, {})
    assert not selector_matches({"matchExpressions": [{"key": "app", "operator": "In", "values": ["x"]}]}, {})


def test_deployment_has_projected_short_lived_credentials_and_no_admin_mounts():
    docs = list(yaml.safe_load_all((ROOT / "deploy/pr8-validator/60-runtime.yaml").read_text()))
    deployment = next(d for d in docs if d["kind"] == "Deployment")
    spec = deployment["spec"]["template"]["spec"]
    assert spec["serviceAccountName"] == "pr8-dry-run-validator"
    assert spec["automountServiceAccountToken"] is False
    assert deployment["spec"]["strategy"]["type"] == "Recreate"
    sources = next(v for v in spec["volumes"] if v["name"] == "credentials")["projected"]["sources"]
    assert sources[0]["serviceAccountToken"] == {"path": "token", "expirationSeconds": 3600}
    assert not any("hostPath" in v for v in spec["volumes"])
    reader = list(yaml.safe_load_all((ROOT / "deploy/pr8-validator/50-guard-reader.yaml").read_text()))[0]
    assert all(rule["verbs"] == ["get"] and rule["resourceNames"] for rule in reader["rules"])


def test_thin_image_imports_without_control_plane_database_or_web_packages(tmp_path):
    files = ["app/__init__.py", "app/operations/__init__.py", "app/operations/policy.py",
             "app/operations/registry.py", "app/operations/templates.py", "app/operations/resource_advice.py", "app/operations/constraints.py", "app/policy/schemas.py", "app/context/config.py",
             "app/core/config.py", "app/validation/contracts.py", "server/__init__.py"]
    files += [str(p.relative_to(ROOT)).replace("\\", "/") for p in (ROOT / "server/pr8_validator").glob("*.py")]
    for name in files:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    for package in ("policy", "context", "core", "validation"):
        (tmp_path / "app" / package / "__init__.py").touch()
    code = ("import sys; sys.path.insert(0,sys.argv[1]); "
            "from server.pr8_validator.service import Validator; "
            "from server.pr8_validator.credential_probe import observation; "
            "assert 'sqlalchemy' not in sys.modules; assert 'fastapi' not in sys.modules; print('THIN_IMPORT_OK')")
    result = subprocess.run([sys.executable, "-I", "-c", code, str(tmp_path)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "THIN_IMPORT_OK"


def test_rotation_probe_binds_baseline_to_pod_without_storing_token():
    from server.pr8_validator.credential_probe import observation
    claims = {"sub": IDENTITY, "exp": int(time.time() + 3600), "kubernetes.io": {"pod": {"uid": "pod-uid"}}}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    jwt = "header." + payload + ".signature"
    result = observation(jwt)
    assert result["pod_uid"] == "pod-uid"
    assert set(result) == {"pod_uid", "token_hash"}
    assert jwt not in json.dumps(result)
    with pytest.raises(ValueError, match="Pod-bound"):
        observation(token())


def test_rotation_probe_records_and_checks_same_pod(tmp_path, monkeypatch, capsys):
    from server.pr8_validator import credential_probe as probe

    state = tmp_path / "credential-probe.json"
    current = {"token": "first-token", "pod_uid": "same-pod"}
    calls = []
    monkeypatch.setattr(probe, "load_config", lambda _: {
        "token_file": "projected-token", "api_server": "https://api.test", "api_ca": "ca.crt"})
    monkeypatch.setattr(probe, "projected_token", lambda _: current["token"])
    monkeypatch.setattr(probe, "observation", lambda _: {
        "pod_uid": current["pod_uid"], "token_hash": probe.hashlib.sha256(current["token"].encode()).hexdigest()})

    class Client:
        def __init__(self, **kwargs):
            pass

        def get(self, path, *, deadline):
            calls.append(path)
            return {"metadata": {"name": "k8sagentsystem"}}

    monkeypatch.setattr(probe, "KubeClient", Client)
    monkeypatch.setattr(sys, "argv", ["credential_probe", "record", "--state", str(state)])
    probe.main()
    assert capsys.readouterr().out.strip() == "PROJECTED_CREDENTIAL_BASELINE_RECORDED_API_AUTHENTICATED"
    saved = state.read_bytes()
    assert b"first-token" not in saved
    if sys.platform != "win32":
        assert state.stat().st_mode & 0o777 == 0o600

    monkeypatch.setattr(sys, "argv", ["credential_probe", "check", "--state", str(state)])
    with pytest.raises(RuntimeError, match="not rotated"):
        probe.main()
    current["token"] = "rotated-token"
    probe.main()
    assert capsys.readouterr().out.strip() == "PROJECTED_CREDENTIAL_ROTATED_SAME_POD_API_AUTHENTICATED"
    assert state.read_bytes() == saved
    current["pod_uid"] = "replacement-pod"
    with pytest.raises(RuntimeError, match="Pod changed"):
        probe.main()
    assert calls == ["/api/v1/namespaces/k8sagentsystem"] * 2


def test_rotation_probe_does_not_record_failed_api_auth(tmp_path, monkeypatch):
    from server.pr8_validator import credential_probe as probe

    state = tmp_path / "credential-probe.json"
    monkeypatch.setattr(probe, "load_config", lambda _: {
        "token_file": "projected-token", "api_server": "https://api.test", "api_ca": "ca.crt"})
    monkeypatch.setattr(probe, "projected_token", lambda _: "token")
    monkeypatch.setattr(probe, "observation", lambda _: {"pod_uid": "pod", "token_hash": "fingerprint"})

    class Client:
        def __init__(self, **kwargs):
            pass

        def get(self, path, *, deadline):
            raise Rejected("kubernetes_auth_rejected")

    monkeypatch.setattr(probe, "KubeClient", Client)
    monkeypatch.setattr(sys, "argv", ["credential_probe", "record", "--state", str(state)])
    with pytest.raises(Rejected):
        probe.main()
    assert not state.exists()


def test_render_requires_digest_and_preserves_guarded_identity():
    spec = importlib.util.spec_from_file_location("validator_prepare", ROOT / "deploy/pr8-validator/prepare.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(ValueError):
        module.render("test:latest")
    docs = list(yaml.safe_load_all(module.render("registry.test/pr8@sha256:" + "d" * 64, "local-path")))
    pvc = next(d for d in docs if d["kind"] == "PersistentVolumeClaim")
    assert pvc["spec"]["storageClassName"] == "local-path"


def test_local_image_scheduling_keeps_wait_for_first_consumer_scheduler():
    spec = importlib.util.spec_from_file_location("validator_prepare", ROOT / "deploy/pr8-validator/prepare.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    image = "docker.io/library/pr8-validator@sha256:" + "d" * 64
    docs = list(yaml.safe_load_all(module.render(image, "local-path", node_hostname="master",
                                               tolerate_control_plane=True, local_image=True)))
    pod = next(d for d in docs if d["kind"] == "Deployment")["spec"]["template"]["spec"]
    assert "nodeName" not in pod
    assert pod["nodeSelector"] == {"kubernetes.io/hostname": "master"}
    assert pod["containers"][0]["imagePullPolicy"] == "Never"
    assert {t["key"] for t in pod["tolerations"]} == {
        "node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master"}
    assert all(t["effect"] == "NoSchedule" for t in pod["tolerations"])
    for options in ({"local_image": True}, {"tolerate_control_plane": True}, {"node_hostname": "../master"}):
        with pytest.raises(ValueError):
            module.render(image, "local-path", **options)
