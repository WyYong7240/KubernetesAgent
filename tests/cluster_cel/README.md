# Optional Kubernetes CEL regression check

PR10 executor guards have a separate local check: `python tests/cluster_cel/verify_execution.py`.
It adapts the action/field cases to actual writes and the exact disposable Deployment name,
including missing/incorrect target names (50 cases, two declaration modes). This does not deploy
policies or prove live RBAC, Admission or network boundaries.

Run from the repository root with Python (PyYAML installed) and Go 1.22+ on PATH:

```text
python tests/cluster_cel/verify.py
```

This downloads the official Kubernetes v1.30.1 OpenAPI schema, uses pinned
apiserver v0.30.1 schema declarations, and compiles the current policy expressions.
It reproduces both the unescaped metadata.namespace type-checking error and the
escaped __namespace__ runtime-map error. The corrected policies use
dyn(metadata)['namespace'] (with presence checks for optional template metadata),
so the same comparison works during schema checking and raw-map evaluation.

It evaluates 48 positive/negative cases in two modes (96 evaluations):
schema-checked programs on raw maps, and programs with dynamic object declarations
on raw maps. The second mode reflects admission's actual dynamic object/oldObject
declarations. Both use raw maps because apiserver v0.30.1 admission/plugin/cel/filter.go
supplies plain unstructured maps, not the OpenAPI UnstructuredToVal wrappers used
by the previous version of this helper. That distinction caused the earlier
schema-adapter checks to miss this runtime-key failure. Cases also cover unchanged
template namespace and API-serialized metadata with null template timestamps.

The suite covers namespace-wide targets, bounded scale-up, restart, mixed actions,
extra fields, actual writes and resource/subresource scope. Main-resource request
fixtures omit subResource, as Kubernetes AdmissionRequest does for its empty
value. Additional cases cover an explicitly empty subResource and rejection of
null subResource, missing/null dryRun or namespace, and an omitted core API group;
these boundary rejection cases must evaluate without CEL errors. It grants no cluster
permissions and makes no Kubernetes API requests. The request variable remains
dynamic; this is not the complete admission-policy compiler, cost environment,
webhook pipeline or a live-cluster acceptance test. Client/server rollout still
requires observedGeneration/typeChecking and real allow/deny/unchanged-object
checks.

The helper keeps its input snapshot in the printed temporary directory for
inspection. Go uses its normal module cache to fetch pinned dependencies. It is
an optional developer check; Python-only pytest runs do not invoke Go.
