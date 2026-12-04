"""Read-only verified image catalog, derived from the immutable execution ledger."""
from sqlalchemy import select
from app.execution.models import ExecutionEvent, ExecutionRun
from app.verification.models import VerificationRun
from app.operations.templates import IMAGE
from app.operations.registry import digest
import json


async def verified_revisions(session, *, cluster, namespace, name, uid):
    rows = (await session.execute(select(VerificationRun, ExecutionRun).join(
        ExecutionRun, ExecutionRun.id == VerificationRun.execution_id).where(
        ExecutionRun.cluster == cluster, ExecutionRun.namespace == namespace,
        ExecutionRun.target_name == name, ExecutionRun.target_uid == uid,
        ExecutionRun.status == "APPLIED", ExecutionRun.active.is_(False),
        VerificationRun.status == "COMPLETE").order_by(VerificationRun.created_at.desc()).limit(20))).all()
    result = {}
    for task, execution in rows:
        if task.result.get("business_health") != "healthy" or task.result.get("reason") != "health_confirmed":
            continue
        finished = await session.scalar(select(ExecutionEvent).where(
            ExecutionEvent.execution_id == execution.id, ExecutionEvent.action == "VERIFICATION_FINISHED")
            .order_by(ExecutionEvent.sequence.desc()).limit(1))
        sample = await session.scalar(select(ExecutionEvent).where(
            ExecutionEvent.execution_id == execution.id, ExecutionEvent.action == "VERIFICATION_SAMPLE")
            .order_by(ExecutionEvent.sequence.desc()).limit(1))
        if (not finished or finished.payload.get("reason") != "health_confirmed"
            or finished.payload.get("business_health") != "healthy" or not sample
            or sample.payload.get("phase") != "OBSERVING"):
            continue
        observed = sample.payload.get("observation") or {}
        revision, images = observed.get("revision"), observed.get("images", {})
        if (type(revision) is not int or revision < 1 or not images or len(images) > 20
            or observed.get("target_uid") != uid
            or observed.get("spec_hash") != task.binding.get("application", {}).get("after", {}).get("spec_hash")
            or not observed.get("image_independent_hash")
            or any(not isinstance(v, str) or not IMAGE.fullmatch(v) for v in images.values())):
            continue
        row = {"revision": revision, "images": images, "target_uid": uid,
               "image_independent_hash": observed["image_independent_hash"],
               "verification_id": str(task.id), "execution_id": str(execution.id),
               "verified_at": observed["collected_at"], "health_policy_hash": digest(task.binding["policy"])}
        # Kubernetes revision numbers can be reused/changed; conflicting content is never selected.
        if revision in result and result[revision] and result[revision]["images"] != images:
            result[revision] = None
        elif revision not in result:
            result[revision] = row
    bounded = []
    for row in result.values():
        if row and len(json.dumps([*bounded, row], ensure_ascii=False).encode()) <= 16384:
            bounded.append(row)
    return bounded
