"""PR12 attaches to the actual validation/approval/execution HTTP chain."""
from uuid import uuid4
import pytest
from app.api.rollouts import Create
from test_execution import execution_ready, validation_db, security


async def test_campaign_preserves_exact_approval_and_blocks_manual_start(execution_ready):
    client, prefix, url, payload, ready = execution_ready
    body = {"request_id": str(uuid4()), "order_ids": [str(ready[1])], "reason": "isolated service batch"}
    result = await client.post(prefix + "/rollout", json=body)
    assert result.status_code == 201, result.text
    rollout = result.json()
    assert (await client.post(prefix + "/rollout", json=body)).json()["id"] == rollout["id"]
    paused = await client.post(prefix + "/rollout/control", json={"revision":1,"action":"pause","reason":"review"})
    assert paused.status_code == 200, paused.text
    blocked = await client.post(url, json=payload)
    assert blocked.status_code == 409 and "paused" in blocked.text
    assert (await client.post(prefix + "/rollout/control", json={"revision":2,"action":"resume","reason":"reviewed"})).status_code == 200
    response = await client.post(url, json=payload)
    assert response.status_code == 201, response.text
    members = (await client.get(prefix + "/rollout")).json()["rollout"]["items"]
    assert members[0]["execution_id"] == response.json()["id"]
    advice = await client.get(prefix + "/resource-advice")
    assert advice.status_code == 200 and advice.json()["status"] == "insufficient_evidence"
    revisions = await client.get(prefix + "/verified-revisions")
    assert revisions.status_code == 200 and revisions.json()["items"] == []
    assert (await client.get(f"/api/v1/work-orders/{uuid4()}/verified-revisions")).status_code == 404


@pytest.mark.parametrize("patch", [{"order_ids":[]}, {"batch_size": True}, {"batch_size":1,"max_concurrent":2}])
def test_invalid_batch_configuration_rejected(patch):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Create.model_validate({"request_id":str(uuid4()), "order_ids":[str(uuid4())], "reason":"test", **patch})


async def test_automatic_scheduler_obeys_batch_pause(validation_db, execution_ready):
    from app.db.models import WorkOrder
    from app.models.enums import AutomationMode
    from app.execution.worker import ExecutionWorker
    client, prefix, _, _, ready = execution_ready
    response = await client.post(prefix + "/rollout", json={"request_id":str(uuid4()), "order_ids":[str(ready[1])], "reason":"test"})
    assert response.status_code == 201
    async with validation_db.begin() as s:
        order = await s.get(WorkOrder, ready[1])
        # Fixture establishes approved automatic mode; public mode changes still invalidate old approval.
        order.control_mode, order.automation_mode = "automatic", AutomationMode.APPROVAL_REQUIRED
    worker = ExecutionWorker(validation_db)
    assert (await client.post(prefix + "/rollout/control", json={"revision":1,"action":"pause","reason":"hold"})).status_code == 200
    assert not await worker.schedule_once()
    assert (await client.post(prefix + "/rollout/control", json={"revision":2,"action":"resume","reason":"go"})).status_code == 200
    assert await worker.schedule_once()
