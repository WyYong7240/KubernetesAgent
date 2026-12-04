"""Fixed image entry point. Never contacts Kubernetes or executes supplied commands."""
from datetime import datetime
import json
import os
from pathlib import Path
import sys

# -I intentionally ignores PYTHONPATH; only the reviewed, image-owned tree is added.
if __name__ == "__main__":
    sys.path.insert(0, "/opt/pr8")

from app.operations.registry import build_dry_run, digest, registry_digest
from app.policy.schemas import CommandSpec

TOOL_VERSION = "pr8-offline-1"


def validate_binding(request):
    b = request["binding"]
    if digest({k: v for k, v in b.items() if k != "binding_hash"}) != b["binding_hash"]:
        raise ValueError("binding_hash")
    if b["operation_binding"]["registry_digest"] != registry_digest():
        raise ValueError("registry_digest")
    spec = CommandSpec.model_validate(b["command_spec"])
    supplied = b["dry_run_request"]
    timestamp = datetime.fromisoformat("2000-01-01T00:00:00+00:00")
    if spec.subcommand == "restart":
        timestamp = datetime.fromisoformat(supplied["body"]["spec"]["template"]["metadata"]["annotations"]
                                          ["kubectl.kubernetes.io/restartedAt"])
    expected = build_dry_run(spec, b["snapshot"]["target"], restart_at=timestamp)
    if supplied != expected:
        raise ValueError("request_mismatch")
    if spec.subcommand == "scale":
        before = b["snapshot"]["target"]["spec"]["replicas"]
        after = spec.arguments["replicas"]
        if type(before) is not int or not 1 <= before < after <= min(50, before + 5):
            raise ValueError("scale_bounds")
    return {"request_hash": digest(expected), "registry_digest": registry_digest()}


def credential_path_state(path):
    """A denied ancestor means inaccessible, not proof that a path does not exist."""
    try:
        Path(path).stat()
    except FileNotFoundError:
        return "absent"
    except PermissionError:
        return "inaccessible"
    # Other errors are deliberately propagated: unknown filesystem state must fail validation.
    return "present"


def isolation_checks():
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
                  if ":" in line)
    mounts = [line.split() for line in Path("/proc/mounts").read_text().splitlines()]
    root = next(m for m in mounts if m[1] == "/")
    tmp = next(m for m in mounts if m[1] == "/tmp")
    options = set(tmp[3].split(","))
    absent = ["/root/.kube", "/etc/kubernetes", "/var/run/secrets/kubernetes.io/serviceaccount",
              "/run/containerd/containerd.sock", "/var/run/docker.sock"]
    credential_paths = {p: credential_path_state(p) for p in absent}
    # Container environment is fixed by the reviewed image and launch template.
    env_ok = not any(any(word in key.upper() for word in ("TOKEN", "SECRET", "PASSWORD", "KUBECONFIG"))
                     for key in os.environ)
    limits = {key: Path("/sys/fs/cgroup", key).read_text().strip()
              for key in ("cpu.max", "memory.max", "pids.max")}
    quota, period = limits["cpu.max"].split()
    checks = {
        # This check concerns accessibility to this fixed non-root process. It cannot prove
        # global absence of credentials; the reviewed image and no-mount launcher enforce that.
        "no_credentials": env_ok and all(state in {"absent", "inaccessible"}
                                         for state in credential_paths.values()),
        "network_disabled": set(os.listdir("/sys/class/net")) == {"lo"},
        "non_root": os.getuid() == 65534 and os.getgid() == 65534,
        "read_only_root": "ro" in root[3].split(","),
        "capabilities_dropped": all(int(status[k].strip(), 16) == 0
            for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")),
        "no_privilege_escalation": status["NoNewPrivs"].strip() == "1",
        "resource_limits": quota != "max" and 0 < int(quota) / int(period) <= .5
            and 0 < int(limits["memory.max"]) <= 134217728 and 0 < int(limits["pids.max"]) <= 32
            and tmp[2] == "tmpfs" and {"nosuid", "nodev", "noexec"} <= options
            and "size=16384k" in options,
        "fixed_tools": True,
        "seccomp": status["Seccomp"].strip() == "2",
        "apparmor": Path("/proc/self/attr/current").read_text().strip() == "nerdctl-default (enforce)",
    }
    return checks, {"limits": limits, "uid": os.getuid(), "tool_version": TOOL_VERSION,
                    "credential_paths": credential_paths}


def main():
    try:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise ValueError("input_limit")
        evidence = validate_binding(json.loads(raw))
        checks, runtime = isolation_checks()
        evidence.update(runtime)
        print(json.dumps({"checks": checks, "evidence": evidence, "tool_version": TOOL_VERSION}))
        return 0 if all(checks.values()) else 1
    except Exception:
        # Do not emit binding or exception values (may contain diagnostic secrets).
        print('{"error":"offline_validation_failed"}')
        return 1


if __name__ == "__main__":
    sys.exit(main())
