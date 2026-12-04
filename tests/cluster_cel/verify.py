"""Optional local Kubernetes 1.30 CEL schema check; never accesses a live cluster."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen

import yaml


def resolve(value, definitions, ancestors=()):
    if isinstance(value, list):
        return [resolve(item, definitions, ancestors) for item in value]
    if not isinstance(value, dict):
        return value
    if "$ref" in value:
        key = value["$ref"].split("/")[-1]
        if key in ancestors:
            raise ValueError("Recursive schema: " + key)
        return resolve(definitions[key], definitions, ancestors + (key,))
    return {key: resolve(item, definitions, ancestors)
            for key, item in value.items() if key != "description"}


def main():
    go = shutil.which("go")
    if go is None:
        raise RuntimeError("This optional developer check needs Go 1.22+ on PATH")
    here = Path(__file__).resolve().parent
    repository = here.parents[1]
    state = Path(tempfile.mkdtemp(prefix="pr8-k8s-cel-"))
    print("CEL_CHECK_STATE=" + str(state), flush=True)
    for name in ("main.go", "go.mod", "go.sum"):
        shutil.copyfile(here / name, state / name)
    url = "https://raw.githubusercontent.com/kubernetes/kubernetes/v1.30.1/api/openapi-spec/swagger.json"
    with urlopen(url, timeout=30) as response:
        swagger = json.load(response)
    for name, definition in (("deployment", "io.k8s.api.apps.v1.Deployment"),
                             ("namespace", "io.k8s.api.core.v1.Namespace")):
        schema = resolve(swagger["definitions"][definition], swagger["definitions"], (definition,))
        (state / (name + ".schema.json")).write_text(json.dumps(schema), encoding="utf-8")
    policies = []
    for name in ("20-dry-run-scope.yaml", "25-deployment-fields.yaml"):
        documents = list(yaml.safe_load_all((repository / "deploy/pr8-cluster" / name).read_text(encoding="utf-8")))
        policies.append(documents[0])
    (state / "policies.json").write_text(json.dumps(policies), encoding="utf-8")
    subprocess.run([sys.executable, str(here / "generate_cases.py"), str(state / "cases.json")], check=True)
    subprocess.run([go, "run", "-mod=readonly", "."], cwd=state, check=True, timeout=600)
    # Retain the local input snapshot and source for reviewing this verification run.


if __name__ == "__main__":
    main()
