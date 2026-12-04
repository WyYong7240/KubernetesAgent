from __future__ import annotations

import re
import shlex
from typing import Any

from app.policy.schemas import CommandSpec


class CommandParseError(ValueError):
    """Deterministic, bounded parse failure; never echo untrusted command text."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


SHELL_METACHARACTERS = frozenset("`$;&|<>(){}[]\\\n\r#*?")
NAMESPACE_PATTERN = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
NAME_PATTERN = re.compile(r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")

KIND_ALIASES = {
    "pod": "Pod",
    "pods": "Pod",
    "po": "Pod",
    "deployment": "Deployment",
    "deployments": "Deployment",
    "deploy": "Deployment",
    "replicaset": "ReplicaSet",
    "replicasets": "ReplicaSet",
    "rs": "ReplicaSet",
    "statefulset": "StatefulSet",
    "statefulsets": "StatefulSet",
    "sts": "StatefulSet",
    "daemonset": "DaemonSet",
    "daemonsets": "DaemonSet",
    "ds": "DaemonSet",
    "job": "Job",
    "jobs": "Job",
    "cronjob": "CronJob",
    "cronjobs": "CronJob",
    "cj": "CronJob",
    "service": "Service",
    "services": "Service",
    "svc": "Service",
    "endpoints": "Endpoints",
    "ep": "Endpoints",
    "event": "Event",
    "events": "Event",
}

QUERY_KINDS = frozenset(
    {"Pod", "Deployment", "ReplicaSet", "StatefulSet", "DaemonSet", "Job", "CronJob", "Service", "Endpoints", "Event"}
)
CHANGE_KINDS = frozenset({"Deployment"})
LOG_KINDS = frozenset({"Pod", "Deployment", "ReplicaSet", "StatefulSet", "DaemonSet", "Job"})
TOP_KINDS = frozenset({"Pod"})
ROLLOUT_KINDS = frozenset({"Deployment", "StatefulSet", "DaemonSet"})
OUTPUT_FORMATS = frozenset({"wide", "json", "yaml", "name"})
MAX_REPLICAS = 50
MAX_TAIL_LINES = 5000

FLAG_NAMES = {
    "-n": "namespace",
    "--namespace": "namespace",
    "-o": "output",
    "--output": "output",
    "--tail": "tail",
    "-c": "container",
    "--container": "container",
    "--replicas": "replicas",
    "--requests": "requests",
    "--limits": "limits",
    "--to-revision": "revision",
}


def _reject_unsafe_characters(command: str) -> None:
    for character in command:
        if character in SHELL_METACHARACTERS or character == "\x00":
            raise CommandParseError("shell_metacharacter")


def _tokenize(command: str) -> list[str]:
    if not command or not command.strip():
        raise CommandParseError("empty_command")
    _reject_unsafe_characters(command)
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        raise CommandParseError("invalid_syntax") from None
    if not tokens:
        raise CommandParseError("empty_command")
    if tokens[0] != "kubectl":
        raise CommandParseError("not_kubectl")
    return tokens[1:]


def _normalize_kind(token: str) -> str:
    kind = KIND_ALIASES.get(token.lower())
    if kind is None:
        raise CommandParseError("unsupported_resource_kind")
    return kind


def _validate_name(name: str) -> str:
    if len(name) > 253 or not NAME_PATTERN.fullmatch(name):
        raise CommandParseError("invalid_resource_name")
    return name


def _split_resource_ref(token: str) -> tuple[str, str]:
    if "/" not in token:
        raise CommandParseError("invalid_resource_ref")
    kind_token, name = token.split("/", 1)
    if not kind_token or not name:
        raise CommandParseError("invalid_resource_ref")
    return _normalize_kind(kind_token), _validate_name(name)


def _parse_flags(tokens: list[str]) -> tuple[dict[str, Any], list[str]]:
    flags: dict[str, Any] = {}
    positionals: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("-") and "=" in token:
            flag, value = token.split("=", 1)
            tokens = tokens[:index] + [flag, value] + tokens[index + 1:]
            token = flag
        if not token.startswith("-"):
            positionals.append(token)
            index += 1
            continue
        name = FLAG_NAMES.get(token)
        if name is None:
            raise CommandParseError("unsupported_flag")
        if name in flags:
            raise CommandParseError("duplicate_flag")
        if index + 1 >= len(tokens):
            raise CommandParseError("missing_flag_value")
        raw = tokens[index + 1]
        if raw.startswith("-"):
            raise CommandParseError("missing_flag_value")
        if name == "namespace":
            flags["namespace"] = raw
        elif name == "output":
            if raw not in OUTPUT_FORMATS:
                raise CommandParseError("invalid_output_format")
            flags["output"] = raw
        elif name == "tail":
            try:
                tail = int(raw)
            except ValueError:
                raise CommandParseError("invalid_tail") from None
            if not 0 <= tail <= MAX_TAIL_LINES:
                raise CommandParseError("invalid_tail")
            flags["tail"] = tail
        elif name == "container":
            flags["container"] = _validate_name(raw)
        elif name == "replicas":
            try:
                replicas = int(raw)
            except ValueError:
                raise CommandParseError("invalid_replicas") from None
            if not 1 <= replicas <= MAX_REPLICAS:
                raise CommandParseError("replicas_out_of_range")
            flags["replicas"] = replicas
        elif name == "revision":
            if not re.fullmatch(r"[1-9][0-9]{0,9}", raw) or int(raw) > 2**31 - 1:
                raise CommandParseError("invalid_revision")
            flags[name] = int(raw)
        elif name in {"requests", "limits"}:
            flags[name] = raw
        index += 2
    return flags, positionals


def _allow_only(flags: dict[str, Any], allowed: frozenset[str]) -> None:
    if set(flags) - allowed:
        raise CommandParseError("unsupported_flag")


def _require_namespace(flags: dict[str, Any]) -> str:
    namespace = flags.get("namespace")
    if not namespace:
        raise CommandParseError("missing_namespace")
    if len(namespace) > 63 or not NAMESPACE_PATTERN.fullmatch(namespace):
        raise CommandParseError("invalid_namespace")
    return namespace


def _require_kind(kind: str, allowed: frozenset[str]) -> str:
    if kind not in allowed:
        raise CommandParseError("resource_kind_not_allowed")
    return kind


def parse_command(command: str) -> CommandSpec:
    """Parse a display command into a normalized spec or raise a bounded error.

    Only listed kubectl verbs/flags are accepted; shell semantics (pipes,
    redirection, substitution, globs, comments) are rejected before tokenization.
    """
    flags, positionals = _parse_flags(_tokenize(command))
    if not positionals:
        raise CommandParseError("missing_subcommand")
    namespace = _require_namespace(flags)
    subcommand, *rest = positionals

    if subcommand in {"get", "describe"}:
        _allow_only(flags, frozenset({"namespace", "output"}) if subcommand == "get" else frozenset({"namespace"}))
        if not rest:
            raise CommandParseError("missing_resource")
        if "/" in rest[0]:
            kind, name = _split_resource_ref(rest[0])
            rest = rest[1:]
        else:
            kind = _normalize_kind(rest[0])
            rest = rest[1:]
            name = _validate_name(rest[0]) if rest else None
            rest = rest[1:] if rest else rest
        if rest:
            raise CommandParseError("unexpected_arguments")
        kind = _require_kind(kind, QUERY_KINDS)
        arguments = {"output": flags["output"]} if "output" in flags else {}
        return CommandSpec(
            subcommand=subcommand,
            namespace=namespace,
            resource_kind=kind,
            resource_name=name,
            arguments=arguments,
        )

    if subcommand == "logs":
        _allow_only(flags, frozenset({"namespace", "tail", "container"}))
        if not rest:
            raise CommandParseError("missing_resource")
        if "/" in rest[0]:
            kind, name = _split_resource_ref(rest[0])
            rest = rest[1:]
        else:
            kind, name = "Pod", _validate_name(rest[0])
            rest = rest[1:]
        if rest:
            raise CommandParseError("unexpected_arguments")
        _require_kind(kind, LOG_KINDS)
        arguments: dict[str, Any] = {}
        if "tail" in flags:
            arguments["tail"] = flags["tail"]
        if "container" in flags:
            arguments["container"] = flags["container"]
        return CommandSpec(
            subcommand="logs",
            namespace=namespace,
            resource_kind=kind,
            resource_name=name,
            arguments=arguments,
        )

    if subcommand == "top":
        _allow_only(flags, frozenset({"namespace"}))
        if not rest:
            raise CommandParseError("missing_resource")
        if "/" in rest[0]:
            kind, name = _split_resource_ref(rest[0])
            remaining = rest[1:]
        else:
            kind = _normalize_kind(rest[0])
            remaining = rest[1:]
            name = None
            if remaining:
                name = _validate_name(remaining[0])
                remaining = remaining[1:]
        if remaining:
            raise CommandParseError("unexpected_arguments")
        _require_kind(kind, TOP_KINDS)
        return CommandSpec(subcommand="top", namespace=namespace, resource_kind=kind, resource_name=name)

    if subcommand == "rollout":
        _allow_only(flags, frozenset({"namespace", "revision"}))
        if not rest:
            raise CommandParseError("missing_rollout_action")
        action, *target = rest
        if action not in {"status", "history", "restart", "undo"}:
            raise CommandParseError("unsupported_rollout_action")
        if action != "undo" and "revision" in flags:
            raise CommandParseError("unsupported_flag")
        if not target:
            raise CommandParseError("missing_resource")
        kind, name = _split_resource_ref(target[0])
        if len(target) > 1:
            raise CommandParseError("unexpected_arguments")
        if action in {"status", "history"}:
            _require_kind(kind, ROLLOUT_KINDS)
            return CommandSpec(
                subcommand="rollout",
                namespace=namespace,
                resource_kind=kind,
                resource_name=name,
                arguments={"action": action},
            )
        _require_kind(kind, CHANGE_KINDS)
        if action == "undo":
            if "revision" not in flags:
                raise CommandParseError("explicit_revision_required")
            return CommandSpec(subcommand="rollback", namespace=namespace, resource_kind=kind,
                resource_name=name, arguments={"revision": flags["revision"]})
        return CommandSpec(
            subcommand="restart",
            namespace=namespace,
            resource_kind=kind,
            resource_name=name,
            arguments={"action": "restart"},
        )

    if subcommand == "set":
        _allow_only(flags, frozenset({"namespace", "container", "requests", "limits"}))
        if len(rest) != 2 or rest[0] != "resources" or not all(k in flags for k in ("container", "requests", "limits")):
            raise CommandParseError("fixed_resource_arguments_required")
        kind, name = _split_resource_ref(rest[1])
        _require_kind(kind, CHANGE_KINDS)
        arguments = {"container": flags["container"]}
        for section in ("requests", "limits"):
            pairs = flags[section].split(",")
            if len(pairs) != 2 or any(p.count("=") != 1 for p in pairs):
                raise CommandParseError("fixed_resource_arguments_required")
            fields = dict(p.split("=", 1) for p in pairs)
            if set(fields) != {"cpu", "memory"}:
                raise CommandParseError("fixed_resource_arguments_required")
            arguments.update({f"{section}_{key}": value for key, value in fields.items()})
        from app.operations.templates import resources
        try:
            resources(arguments)
        except ValueError:
            raise CommandParseError("resource_bounds_or_quantity_invalid") from None
        return CommandSpec(subcommand="resources", namespace=namespace, resource_kind=kind,
            resource_name=name, arguments=arguments)

    if subcommand == "scale":
        _allow_only(flags, frozenset({"namespace", "replicas"}))
        if not rest:
            raise CommandParseError("missing_resource")
        kind, name = _split_resource_ref(rest[0])
        if len(rest) > 1:
            raise CommandParseError("unexpected_arguments")
        _require_kind(kind, CHANGE_KINDS)
        if "replicas" not in flags:
            raise CommandParseError("missing_replicas")
        return CommandSpec(
            subcommand="scale",
            namespace=namespace,
            resource_kind=kind,
            resource_name=name,
            arguments={"replicas": flags["replicas"]},
        )

    raise CommandParseError("unsupported_subcommand")
