"""Install only the isolated synthetic probe. Does not enable the executor."""
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent


def run(*args, stdin=None):
    return subprocess.run(['kubectl', '--request-timeout=20s', *args],
                          input=stdin, text=True, check=True, capture_output=True, timeout=30).stdout


def get(kind, name, namespaced=True):
    scope = ['-n', 'k8sagentsystem'] if namespaced else []
    return json.loads(run('get', kind, name, *scope, '-o', 'json'))


def main():
    target = get('deployment', 'pr10-test-web')
    assert target['metadata']['uid'] == '907688c9-33fb-4563-9a7b-a66c2948261a', 'Target identity changed; stop for review'
    assert target['spec']['replicas'] == 4, 'Expected original four-replica baseline'
    assert get('deployment', 'pr10-executor')['spec']['replicas'] == 0, 'Executor must remain stopped'
    binding = get('validatingadmissionpolicybinding', 'pr10-executor-bootstrap-lock', False)
    assert binding['spec']['policyName'] == 'pr10-executor-bootstrap-lock'
    assert 'Deny' in binding['spec']['validationActions'], 'Bootstrap lock required'
    cm = run('create', 'configmap', 'pr11-health-probe', '-n', 'k8sagentsystem',
             '--from-file=probe.py=' + str(ROOT / 'probe.py'), '--dry-run=client', '-o', 'json')
    # Validate every object before creating any. No workload or guard is altered.
    run('apply', '--dry-run=server', '-f', '-', stdin=cm)
    run('apply', '--dry-run=server', '-f', str(ROOT / 'resources.yaml'))
    print(run('apply', '-f', '-', stdin=cm).strip())
    print(run('apply', '-f', str(ROOT / 'resources.yaml')).strip())
    result = subprocess.run(['kubectl', '-n', 'k8sagentsystem', 'rollout', 'status',
                             'deployment/pr11-health-probe', '--timeout=180s'], timeout=190)
    if result.returncode:
        raise SystemExit('Probe rollout failed. Return kubectl describe deployment/pods output; do not enable executor.')
    after = get('deployment', 'pr10-test-web')
    assert after['metadata']['uid'] == target['metadata']['uid'] and after['spec'] == target['spec']
    assert get('deployment', 'pr10-executor')['spec']['replicas'] == 0
    print('Synthetic probe installed. Target spec unchanged; executor remains stopped.')
    print('Wait 90 seconds, then query pr11_probe_requests_total in the existing Prometheus.')


if __name__ == '__main__':
    main()
