import os
from dataclasses import dataclass
from dotenv import dotenv_values
from app.core.config import PROJECT_ROOT


@dataclass(frozen=True)
class ExecutionSettings:
    enabled: bool = False
    cluster: str = ""
    namespaces: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()
    url: str = ""
    cert_dir: str = ""
    lease_seconds: int = 100

    @classmethod
    def from_environment(cls):
        v = {**dotenv_values(PROJECT_ROOT / ".env"), **os.environ}
        split = lambda key: tuple(x.strip() for x in (v.get(key) or "").split(",") if x.strip())
        enabled = v.get("EXECUTION_TEST_ENABLED", "false") == "true"
        result = cls(enabled, v.get("EXECUTION_CLUSTER_ID") or "", split("EXECUTION_ALLOWED_NAMESPACES"),
                     split("EXECUTION_ALLOWED_TARGETS"), v.get("EXECUTION_URL") or "", v.get("EXECUTION_CERT_DIR") or "")
        if enabled and (not result.cluster or result.namespaces != ("k8sagentsystem",) or not result.targets
                        or any("*" in t or "/" in t for t in result.targets)):
            raise ValueError("Execution requires an explicit isolated cluster, k8sagentsystem and exact Deployment names")
        return result

    def permits(self, binding):
        b = binding.get("validation_binding", binding)
        spec = b["command_spec"]
        return (self.enabled and b["cluster"] == self.cluster and spec["namespace"] in self.namespaces
                and spec["resource_name"] in self.targets and spec["resource_kind"] == "Deployment")
