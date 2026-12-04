from app.agent_service.graph import LangGraphDiagnosisEngine
from app.agent_service.model import RecordedDiagnosisModel
from app.agent_service.schemas import PlanOutput
from test_agent_service_api import make_request
from test_policy_validator import candidate


async def test_graph_returns_write_candidates_without_execution_or_self_authorization():
    class PlanningModel(RecordedDiagnosisModel):
        async def plan(self, snapshot, diagnosis):
            return PlanOutput(candidates=[candidate(), candidate(restart=True)])
    result = await LangGraphDiagnosisEngine(PlanningModel()).run(make_request())
    assert result.schema_version == "2.0"
    assert result.command_drafts == []
    assert [p["command_spec"]["subcommand"] for p in result.plan_candidates] == ["scale", "restart"]
