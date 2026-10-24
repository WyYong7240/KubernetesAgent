"""Display-command parsing: whitelist, shell rejection and parameter bounds."""

import pytest

from app.policy.parser import CommandParseError, parse_command


def parse(command: str):
    return parse_command(command)


def test_query_commands_are_normalized():
    spec = parse("kubectl get pods -n social-network")
    assert (spec.subcommand, spec.resource_kind, spec.resource_name) == ("get", "Pod", None)

    spec = parse("kubectl get deploy/compose-post-service -n social-network -o wide")
    assert (spec.resource_kind, spec.resource_name, spec.arguments) == (
        "Deployment",
        "compose-post-service",
        {"output": "wide"},
    )

    spec = parse("kubectl describe pod/web-0 -n default")
    assert spec.subcommand == "describe" and spec.resource_kind == "Pod"

    spec = parse("kubectl logs web-0 -n default --tail 50 --container app")
    assert (spec.resource_kind, spec.resource_name, spec.arguments) == (
        "Pod",
        "web-0",
        {"tail": 50, "container": "app"},
    )

    spec = parse("kubectl top pods -n default")
    assert spec.subcommand == "top" and spec.resource_kind == "Pod"

    spec = parse("kubectl rollout status deployment/api -n social-network")
    assert spec.subcommand == "rollout" and spec.arguments == {"action": "status"}


def test_change_commands_are_normalized():
    spec = parse("kubectl scale deployment/api --replicas 6 -n social-network")
    assert (spec.subcommand, spec.arguments) == ("scale", {"replicas": 6})

    spec = parse("kubectl rollout restart deployment/api -n social-network")
    assert (spec.subcommand, spec.resource_name, spec.arguments) == (
        "restart",
        "api",
        {"action": "restart"},
    )


@pytest.mark.parametrize(
    "command",
    [
        "kubectl get pods -n default; rm -rf /",
        "kubectl get pods -n default | sh",
        "kubectl get pods -n default && curl evil",
        "kubectl get pods -n default `id`",
        "kubectl get pods -n default $(id)",
        "kubectl get pods -n default > /tmp/x",
        "kubectl get pods -n default < /etc/passwd",
        "kubectl get pods -n default\nrm -rf /",
        "kubectl get pods -n default # comment",
        "kubectl get pods -n default*",
        "kubectl get pods -n 'unclosed",
    ],
)
def test_shell_metacharacters_are_rejected(command):
    with pytest.raises(CommandParseError) as error:
        parse(command)
    assert error.value.code in {"shell_metacharacter", "invalid_syntax"}


def test_secret_reads_and_unknown_kinds_are_rejected():
    with pytest.raises(CommandParseError) as error:
        parse("kubectl get secret/db -n default")
    assert error.value.code == "unsupported_resource_kind"


def test_namespace_and_flags_are_required_or_bounded():
    with pytest.raises(CommandParseError) as error:
        parse("kubectl get pods")
    assert error.value.code == "missing_namespace"

    with pytest.raises(CommandParseError) as error:
        parse("kubectl get pods -n default -l app=x")
    assert error.value.code == "unsupported_flag"

    with pytest.raises(CommandParseError) as error:
        parse("kubectl get pods -n default --context prod")
    assert error.value.code == "unsupported_flag"

    with pytest.raises(CommandParseError) as error:
        parse("kubectl get pods -n default -o wide --tail 10")
    assert error.value.code == "unsupported_flag"


def test_change_bounds_and_kinds():
    for command in (
        "kubectl scale deployment/api --replicas 0 -n default",
        "kubectl scale deployment/api --replicas 51 -n default",
        "kubectl scale deployment/api --replicas many -n default",
    ):
        with pytest.raises(CommandParseError):
            parse(command)

    with pytest.raises(CommandParseError) as error:
        parse("kubectl scale statefulset/db --replicas 3 -n default")
    assert error.value.code == "resource_kind_not_allowed"

    with pytest.raises(CommandParseError) as error:
        parse("kubectl rollout restart statefulset/db -n default")
    assert error.value.code == "resource_kind_not_allowed"


def test_non_kubectl_and_unsupported_verbs_are_rejected():
    with pytest.raises(CommandParseError) as error:
        parse("/bin/sh -c 'kubectl get pods'")
    assert error.value.code == "not_kubectl"

    for verb in ("apply", "create", "delete", "patch", "edit", "exec", "port-forward", "cp"):
        with pytest.raises(CommandParseError):
            parse(f"kubectl {verb} deployment/api -n default")
