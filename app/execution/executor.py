"""Independent write boundary. Caller provides only a run ID and fencing token."""
import asyncio
from copy import deepcopy
import time
from app.execution.service import locked, eligible, finish, record
from app.validation.service import utc
from app.models.enums import WorkOrderStatus
from app.work_orders.service import WorkOrderService
from app.operations.registry import digest
from server.pr8_validator.kube import Rejected
from server.pr8_validator.validation import reviewed_request, collect, check_facts, verify_guards, merge_patch


def response_evidence(before, response, expected):
    meta = response.get("metadata", {})
    if (meta.get("uid") != before["metadata"]["uid"] or not meta.get("resourceVersion")
        or meta["resourceVersion"] == before["metadata"]["resourceVersion"]):
        raise ValueError("response_identity_invalid")
    patch = expected["body"]["spec"]
    if "replicas" in patch:
        applied = response["spec"]["replicas"] == patch["replicas"]
    else:
        key = "kubectl.kubernetes.io/restartedAt"
        applied = response["spec"]["template"]["metadata"]["annotations"][key] == patch["template"]["metadata"]["annotations"][key]
    if not applied:
        raise ValueError("response_patch_not_applied")
    if digest(response["spec"]) != digest(merge_patch(before,expected["body"])["spec"]):
        raise ValueError("unexpected_response_spec")
    # Retain target-only snapshots; credentials and unrelated API response bodies never enter evidence.
    snapshot = lambda obj: {"uid":obj["metadata"]["uid"],"resource_version":obj["metadata"]["resourceVersion"],
        "spec_hash":digest(obj["spec"]),
        "generation":obj["metadata"].get("generation"),"replicas":obj["spec"].get("replicas"),
        "restarted_at":obj["spec"].get("template",{}).get("metadata",{}).get("annotations",{}).get("kubectl.kubernetes.io/restartedAt"),
        "available_replicas":obj.get("status",{}).get("availableReplicas")}
    return {"request_hash":digest(expected), "response_hash":digest(response),
            "before":snapshot(before), "after":snapshot(response)}


class ControlledExecutor:
    def __init__(self, sessions, api, policy, settings, *, guards=None):
        self.sessions, self.api, self.policy, self.settings = sessions, api, policy, settings
        self.guards = guards

    async def execute(self, execution_id, token):
        async with self.sessions.begin() as session:
            order, run = await locked(session, execution_id)
            now = await WorkOrderService(session)._database_now()
            if run.lease_token != token or not run.lease_expires_at or utc(run.lease_expires_at) <= now:
                return "stale_fence"
            if run.status == "UNKNOWN":
                binding = run.binding["approval_binding"]["validation_binding"]
                path = binding["dry_run_request"]["path"]
                reconcile = True
            elif run.status != "PRECHECK":
                return run.status
            elif not await eligible(session, order, run, settings=self.settings):
                await finish(session, order, run, "CANCELED" if order.status == WorkOrderStatus.CANCEL_REQUESTED else "REJECTED",
                             error="execution_authorization_changed")
                return run.status
            else:
                binding = deepcopy(run.binding["approval_binding"]["validation_binding"])
                reconcile = False
        if reconcile:
            try:
                target = await asyncio.to_thread(self.api.get, path, deadline=time.monotonic()+8)
                observation = {"uid":target["metadata"]["uid"],"resource_version":target["metadata"]["resourceVersion"],
                               "target_hash":digest(target)}
            except Exception:
                observation = {"read_unavailable":True}
            async with self.sessions.begin() as session:
                order, run = await locked(session, execution_id)
                if run.status == "UNKNOWN" and run.lease_token == token:
                    await finish(session, order, run, "ESCALATED", error="submission_effect_unproven", evidence=observation)
            return "ESCALATED"
        # No DB transaction held while collecting potentially slow read-only facts.
        try:
            policy = self.policy()
            if self.guards is not None:
                await asyncio.to_thread(verify_guards,self.api,self.guards,time.monotonic()+15,bootstrap="pr10-executor-bootstrap-lock")
            spec, expected = reviewed_request(binding, {"cluster_id":self.settings.cluster}, policy)
            expected["query"] = {"fieldValidation":"Strict"}
            async with self.sessions() as session:
                from app.execution.models import ExecutionRun
                sealed = await session.get(ExecutionRun,execution_id)
                if digest(sealed.binding["request"]) != digest(expected):
                    raise ValueError("execution_request_changed")
            facts = await asyncio.to_thread(collect, self.api, spec, expected, time.monotonic()+30)
            check_facts(facts, spec, binding, policy)
            from app.verification.config import execution_service
            from app.verification.collector import HealthCollector
            service = execution_service(sealed)
            health = None
            if service:
                async with asyncio.timeout(40):
                    baseline = await HealthCollector(self.api).collect(expected["path"],service)
                if baseline.target_uid != sealed.target_uid or baseline.spec_hash != digest(facts["target"]["spec"]):
                    raise ValueError("baseline_target_changed")
                health = {"service":service.model_dump(mode="json"),"baseline":baseline.model_dump(mode="json")}
        except Exception:
            async with self.sessions.begin() as session:
                order, run = await locked(session, execution_id)
                if run.status == "PRECHECK" and run.lease_token == token:
                    await finish(session, order, run, "REJECTED", error="execution_precheck_failed")
            return "REJECTED"
        async with self.sessions.begin() as session:
            order, run = await locked(session, execution_id)
            now = await WorkOrderService(session)._database_now()
            if run.status != "PRECHECK" or run.lease_token != token or utc(run.lease_expires_at) <= now:
                return "stale_fence"
            if not await eligible(session, order, run, settings=self.settings):
                await finish(session, order, run, "REJECTED", error="execution_authorization_changed")
                return "REJECTED"
            run.status = "SUBMITTING"
            await record(session, order, run, "SUBMITTING", request_hash=digest(expected),
                         before_hash=digest(facts["target"]), generation=run.generation)
        # This is the write linearization gate. Hold the order/run locks for ONE bounded API call
        # so cancellation/revocation cannot commit before this gate and still be ignored.
        # Intent is already durable: any crash/commit failure here recovers UNKNOWN, never PATCH again.
        async with self.sessions.begin() as session:
            order, run = await locked(session, execution_id)
            now = await WorkOrderService(session)._database_now()
            if run.status != "SUBMITTING" or run.lease_token != token:
                return "stale_fence"
            latest_service=execution_service(run)
            if (utc(run.lease_expires_at) <= now or not await eligible(session, order, run, settings=self.settings)
                or self.policy().policy_digest != policy.policy_digest
                or (latest_service.model_dump(mode="json") if latest_service else None)
                   != (health["service"] if health else None)):
                await finish(session, order, run, "REJECTED", error="write_gate_closed")
                return "REJECTED"
            try:
                response = await asyncio.to_thread(self.api.request, "PATCH", expected["path"],
                    deadline=time.monotonic()+8, query={"fieldValidation":"Strict"}, body=expected["body"])
                evidence = response_evidence(facts["target"], response, expected)
                if health:
                    evidence["health"] = health
            except Rejected as error:
                if error.code in {"target_conflict","api_forbidden","api_invalid","target_missing","api_unauthenticated"}:
                    await finish(session, order, run, "REJECTED", error=error.code)
                else:
                    run.status, run.error_code = "UNKNOWN", "submission_response_unknown"
                    await record(session, order, run, "UNKNOWN", error_code=run.error_code)
                return run.status
            except Exception:
                run.status, run.error_code = "UNKNOWN", "submission_response_unknown"
                await record(session, order, run, "UNKNOWN", error_code=run.error_code)
                return "UNKNOWN"
            await finish(session, order, run, "APPLIED", evidence=evidence)
            return "APPLIED"
