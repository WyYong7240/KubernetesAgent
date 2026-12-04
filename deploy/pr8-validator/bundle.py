"""Build an allowlisted source archive for server-side builds; never packages local secrets."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parents[2]
FILES = (
    "app/__init__.py", "app/operations/__init__.py", "app/operations/registry.py", "app/operations/policy.py",
    "app/policy/schemas.py", "app/context/config.py", "app/core/config.py", "app/validation/contracts.py",
    "server/__init__.py", "server/pr8_validator/__init__.py", "server/pr8_validator/kube.py",
    "server/pr8_validator/service.py", "server/pr8_validator/validation.py", "server/pr8_validator/credential_probe.py",
    "deploy/pr8-cluster/20-dry-run-scope.yaml", "deploy/pr8-cluster/25-deployment-fields.yaml",
    "deploy/pr8-validator/Dockerfile", "deploy/pr8-validator/50-guard-reader.yaml",
    "deploy/pr8-validator/60-runtime.yaml", "deploy/pr8-validator/prepare.py", "deploy/pr8-validator/pki.py",
    "deploy/pr8-validator/70-lan-ingress.yaml", "deploy/pr8-validator/80-lan-service.yaml",
    "deploy/pr8-validator/https-smoke.py", "deploy/pr8-validator/recovery-smoke.py",
    "deploy/pr8-validator/endpoint-smoke.py",
    "deploy/pr8-validator/pr8-validator-tls-renew.service",
    "deploy/pr8-validator/pr8-validator-tls-renew.timer", "deploy/pr8-validator/bundle.py",
    "docs/pr8-independent-validator.md",
)


def build(output):
    payloads = {}
    for name in FILES:
        path = ROOT / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing or symbolic source: " + name)
        payloads[name] = path.read_bytes()
    manifest = {name: hashlib.sha256(data).hexdigest() for name, data in payloads.items()}
    payloads["PR8-VALIDATOR-SOURCE-SHA256.json"] = json.dumps(manifest, indent=2, sort_keys=True).encode() + b"\n"
    with Path(output).open("xb") as stream:
        with tarfile.open(fileobj=stream, mode="w:gz", format=tarfile.PAX_FORMAT) as archive:
            for name, data in payloads.items():
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.mtime = len(data), 0o644, 0
                archive.addfile(info, io.BytesIO(data))
    return hashlib.sha256(Path(output).read_bytes()).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    print("SOURCE_ARCHIVE_SHA256=" + build(args.output))
