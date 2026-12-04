"""PR12 offline admission checks. Uses cached official Kubernetes 1.30 schemas."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen
import yaml
from verify import resolve


def main():
    here = Path(__file__).resolve().parent
    root = here.parents[1]
    go = shutil.which('go')
    if not go:
        raise RuntimeError('Go 1.22+ required')
    state = Path(tempfile.mkdtemp(prefix='pr12-k8s-cel-'))
    print('CEL_CHECK_STATE=' + str(state), flush=True)
    for name in ('main.go', 'go.mod', 'go.sum'):
        shutil.copyfile(here/name, state/name)
    caches = [p for p in Path(tempfile.gettempdir()).glob('*k8s-cel-*')
              if (p/'deployment.schema.json').exists() and (p/'namespace.schema.json').exists()]
    if caches:
        for name in ('deployment.schema.json', 'namespace.schema.json'):
            shutil.copyfile(caches[0]/name, state/name)
    else:
        with urlopen('https://raw.githubusercontent.com/kubernetes/kubernetes/v1.30.1/api/openapi-spec/swagger.json', timeout=30) as r:
            swagger = json.load(r)
        for name, definition in (('deployment','io.k8s.api.apps.v1.Deployment'), ('namespace','io.k8s.api.core.v1.Namespace')):
            (state/(name+'.schema.json')).write_text(json.dumps(resolve(swagger['definitions'][definition],swagger['definitions'],(definition,))))
    subprocess.run([sys.executable, str(here/'generate_cases.py'), str(state/'source.json')], check=True)
    original = json.loads((state/'source.json').read_text())
    for validator in (False, True):
        directory = root/('deploy/pr12-validator' if validator else 'deploy/pr12-executor')
        scope = '20-dry-run-scope.yaml' if validator else '20-scope.yaml'
        policies = [next(yaml.safe_load_all((directory/name).read_text(encoding='utf-8')))
                    for name in (scope, '25-deployment-fields.yaml')]
        cases = deepcopy(original)
        for case in cases:
            if validator:
                continue
            case['input']['request']['dryRun'] = False
            if case['name'] in {'actual-write','request-null-dryrun-rejected','request-missing-dryRun-rejected','scale-down'}:
                case['pass'] = True
            if case['name'] in {'other-deployment-scale-up','other-deployment-restart'}:
                case['pass'] = False
        base = deepcopy(cases[0]['input'])
        base['object']['spec']['replicas'] = base['oldObject']['spec']['replicas']
        def add(name, allowed, mutate, seed=base):
            value = deepcopy(seed)
            mutate(value)
            cases.append({'name': name, 'pass': allowed, 'noErrors': allowed, 'input': value})
        def resource_change(value):
            value['object']['spec']['template']['spec']['containers'][0]['resources'] = {
                'requests': {'cpu': '50m', 'memory': '64Mi'},
                'limits': {'cpu': '250m', 'memory': '128Mi', 'ephemeral-storage': '128Mi'}}
        resource = deepcopy(base)
        resource_change(resource)
        add('resource-fields-only', True, lambda v: None, resource)
        add('resource-cpu-over-limit', False, lambda v: v['object']['spec']['template']['spec']['containers'][0]['resources']['limits'].update(cpu='501m'), resource)
        add('resource-memory-over-limit', False, lambda v: v['object']['spec']['template']['spec']['containers'][0]['resources']['requests'].update(memory='129Mi'), resource)
        add('resource-storage-drift', False, lambda v: v['object']['spec']['template']['spec']['containers'][0]['resources']['limits'].update({'ephemeral-storage': '256Mi'}), resource)
        add('resource-env-drift', False, lambda v: v['object']['spec']['template']['spec']['containers'][0].update(env=[{'name':'NEW','value':'x'}]), resource)
        add('resource-port-drift', False, lambda v: v['object']['spec']['template']['spec']['containers'][0].update(ports=[{'containerPort':9999}]), resource)
        add('resource-simultaneous-scale', False, lambda v: v['object']['spec'].update(replicas=3), resource)
        add('resource-single-replica', False, lambda v: [v[k]['spec'].update(replicas=1) for k in ('object','oldObject')], resource)
        add('resource-extra-pod-field', False, lambda v: v['object']['spec']['template']['spec'].update(hostNetwork=True), resource)
        add('resource-sidecar-insertion', False, lambda v: v['object']['spec']['template']['spec']['containers'].append({'name':'sidecar','image':'x'}), resource)
        image = deepcopy(base)
        image['object']['spec']['template']['spec']['containers'][0]['image'] = 'registry.invalid/web@sha256:' + '1'*64
        add('digest-image-only', True, lambda v: None, image)
        add('image-mutable-tag', False, lambda v: v['object']['spec']['template']['spec']['containers'][0].update(image='nginx:latest'), image)
        add('image-mixed-resource', False, resource_change, image)
        add('image-extra-annotation', False, lambda v: v['object']['spec']['template']['metadata']['annotations'].update(extra='bad'), image)
        if not validator:
            add('second-approved-target', True, lambda v: [v['request'].update(name='pr10-test-web')] + [v[k]['metadata'].update(name='pr10-test-web') for k in ('object','oldObject')], resource)
            add('unapproved-target', False, lambda v: v['request'].update(name='other'), resource)
        (state/'policies.json').write_text(json.dumps(policies))
        (state/'cases.json').write_text(json.dumps(cases))
        print('MODE=' + ('validator' if validator else 'executor'), flush=True)
        subprocess.run([go, 'run', '-mod=readonly', '.'], cwd=state, check=True, timeout=180)


if __name__ == '__main__':
    main()
