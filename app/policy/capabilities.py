"""Operator-owned planning capabilities; PR6 has no write transport or credentials."""
from dataclasses import dataclass
from app.policy.schemas import CommandSpec


@dataclass(frozen=True)
class PlanCapabilities:
    version: str = "pr6-offline-v1"
    actions: frozenset[str] = frozenset({"get", "describe", "logs", "top", "rollout", "scale", "restart", "resources", "rollback"})

    def supports(self, spec: CommandSpec) -> bool:
        return spec.tool == "kubectl" and spec.subcommand in self.actions

    def route(self, spec: CommandSpec) -> str:
        return "MCP_READ" if spec.subcommand not in {"scale", "restart", "resources", "rollback"} else "UNAVAILABLE"
