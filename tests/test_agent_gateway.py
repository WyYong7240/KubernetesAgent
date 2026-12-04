"""Contract consumer scenarios using an explicit in-memory test double, not a service."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.agent_gateway.contracts import (
    AnalysisConflictError, AnalysisRequest, AnalysisResult, AnalysisRunNotFoundError,
    AnalysisSnapshot, AnalysisState, RunBinding,
)


class MemoryGateway:
    def __init__(self):
        self.sessions = {}
        self.runs = {}

    async def submit(self, request):
        request = AnalysisRequest.model_validate(request.model_dump(mode="json"))
        previous = self.runs.get(request.run_id)
        if previous:
            if previous.binding.input_hash != request.input_hash:
                raise AnalysisConflictError()
            return previous
        session_id = self.sessions.setdefault(request.work_order_id, uuid4())
        result = AnalysisSnapshot(session_id=session_id, binding=RunBinding.from_request(request), state="QUEUED")
        self.runs[request.run_id] = result
        return result

    async def get(self, run_id):
        if run_id not in self.runs:
            raise AnalysisRunNotFoundError()
        return self.runs[run_id]

    async def cancel(self, run_id):
        run = await self.get(run_id)
        if run.state in {AnalysisState.QUEUED, AnalysisState.RUNNING}:
            run = run.model_copy(update={"state": AnalysisState.CANCELED})
            self.runs[run_id] = run
        return run


def request_data():
    return dict(
        work_order_id=uuid4(), run_id=uuid4(), attempt_count=0, analysis_generation=1,
        context_version=1, authorized_scope={"cluster": "contract-test", "namespace": "test"},
        context_snapshot={"contract_sample_only": True, "evidence_refs": []},
    )


async def test_ack_loss_resubmit_reuses_session_and_run_without_context_lease():
    gateway = MemoryGateway()
    request = AnalysisRequest(**request_data())
    accepted = await gateway.submit(request)  # Simulate a response lost after acceptance.
    assert await gateway.get(request.run_id) == accepted
    assert await gateway.submit(request) == accepted
    assert len(gateway.runs) == len(gateway.sessions) == 1
    retry = AnalysisRequest(**{**request_data(), "work_order_id": request.work_order_id, "attempt_count": 1})
    assert (await gateway.submit(retry)).session_id == accepted.session_id
    other = await gateway.submit(AnalysisRequest(**request_data()))
    assert other.session_id != accepted.session_id


async def test_same_run_conflicts_on_new_context_or_supplementary_inputs():
    gateway = MemoryGateway()
    data = request_data()
    first = AnalysisRequest(**data)
    await gateway.submit(first)
    for changed in (
        {"context_snapshot": {"contract_sample_only": True, "evidence_refs": ["sample:2"]}},
        {"supplementary_inputs": [{"message": "additional evidence"}]},
        {"authorized_scope": {"cluster": "another"}},
    ):
        other = AnalysisRequest(**{**data, **changed})
        assert other.input_hash != first.input_hash
        with pytest.raises(AnalysisConflictError):
            await gateway.submit(other)


async def test_cancel_is_idempotent_and_cannot_rewrite_a_finished_result():
    gateway = MemoryGateway()
    first = await gateway.submit(AnalysisRequest(**request_data()))
    canceled = await gateway.cancel(first.binding.run_id)
    assert canceled.state is AnalysisState.CANCELED
    assert await gateway.cancel(first.binding.run_id) == canceled
    with pytest.raises(AnalysisRunNotFoundError):
        await gateway.get(uuid4())
    other = await gateway.submit(AnalysisRequest(**request_data()))
    finished = AnalysisSnapshot(
        session_id=other.session_id, binding=other.binding, state="SUCCEEDED",
        result=AnalysisResult(output_version=1, diagnosis={"contract_sample_only": True}, command_drafts=[]),
    )
    gateway.runs[other.binding.run_id] = finished
    assert await gateway.cancel(other.binding.run_id) == finished


def test_hashes_validate_complete_inputs_and_reject_tampering_or_credentials():
    data = request_data()
    first = AnalysisRequest(**data)
    reordered = AnalysisRequest(**{**data, "context_snapshot": dict(reversed(list(data["context_snapshot"].items())))})
    assert reordered.input_hash == first.input_hash
    for change in (
        {"input_hash": "0" * 64}, {"context_hash": "0" * 64},
        {"context_snapshot": {"password": "must-not-be-submitted"}},
        {"session_id": str(uuid4())}, {"task_type": "execute"},
    ):
        with pytest.raises(ValidationError):
            AnalysisRequest(**{**data, **change})


def test_success_means_diagnostic_output_and_never_a_work_order_success_status():
    binding = RunBinding.from_request(AnalysisRequest(**request_data()))
    for outcome in ({"state": "SUCCEEDED"}, {"state": "RESOLVED"}, {"state": "FAILED"}):
        with pytest.raises(ValidationError):
            AnalysisSnapshot(session_id=uuid4(), binding=binding, **outcome)
