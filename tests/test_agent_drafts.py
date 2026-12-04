"""PR5 display-only read-only grammar; independent of the PR6 policy package."""
import pytest

from app.agent_service.errors import DraftRejected
from app.agent_service.schemas import CommandDraft, CommandSpec, validate_draft


def draft(command, *, subcommand="get", kind="Pod", name=None, arguments=None, namespace="social-network"):
    return CommandDraft(display_command=command, command_spec=CommandSpec(
        subcommand=subcommand, namespace=namespace, resource_kind=kind, resource_name=name,
        arguments=arguments or {}))


@pytest.mark.parametrize("proposal", [
    draft("kubectl get pods -n social-network"),
    draft("kubectl describe deployment/api --namespace=social-network", subcommand="describe", kind="Deployment", name="api"),
    draft("kubectl logs api-1 -n social-network --tail=100 --previous", subcommand="logs", name="api-1", arguments={"tail": 100, "previous": True}),
    draft("kubectl rollout status deployment/api -n social-network --timeout=10s", subcommand="rollout", kind="Deployment", name="api", arguments={"action": "status", "timeout": "10s"}),
    draft("kubectl rollout history deployment/api -n social-network", subcommand="rollout", kind="Deployment", name="api", arguments={"action": "history"}),
])
def test_read_only_display_matches_spec(proposal):
    assert validate_draft(proposal, namespace="social-network") == proposal


@pytest.mark.parametrize("proposal", [
    draft("kubectl rollout restart deployment/api -n social-network", subcommand="rollout", kind="Deployment", name="api", arguments={"action": "restart"}),
    draft("kubectl rollout undo deployment/api -n social-network", subcommand="rollout", kind="Deployment", name="api", arguments={"action": "undo"}),
    draft("kubectl delete pod/api -n social-network"),
    draft("kubectl get secrets -n social-network", kind="Secret"),
    draft("kubectl get pods -n kube-system"),
    draft("kubectl get pods -n kube-system", namespace="kube-system"),
    draft("kubectl get pods -n social-network; kubectl delete pod/api"),
    draft("kubectl get pods -n social-network --raw=/api/v1/secrets"),
    draft("kubectl get pods -n social-network --kubeconfig=other"),
    draft("kubectl get pods -n social-network --all-namespaces"),
    draft("kubectl get pods -n social-network -o yaml"),
    draft("kubectl get pods -n social-network", kind="Deployment"),
    draft("kubectl get pods/other -n social-network", name="api"),
])
def test_unsafe_or_inconsistent_draft_is_rejected(proposal):
    with pytest.raises(DraftRejected):
        validate_draft(proposal, namespace="social-network")
