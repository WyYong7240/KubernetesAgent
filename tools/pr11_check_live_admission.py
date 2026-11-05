"""Operator-run, dry-run-only admission matrix with executor stopped.

Temporarily detaches the bootstrap binding; always restores it before returning.
Permanent guards remain active. No target PATCH is persisted.
"""
import json
from pathlib import Path
import subprocess
import time
from datetime import datetime, timezone

NS = 'k8sagentsystem'
TARGET = 'pr10-test-web'
LOCK = 'pr10-executor-bootstrap-lock'
IDENTITY = 'system:serviceaccount:k8sagentsystem:pr10-executor'


def call(*args, document=None):
    return subprocess.run(['kubectl', '--request-timeout=15s', *args],
        input=None if document is None else json.dumps(document),
        capture_output=True, text=True, timeout=25)


def get(kind, name, namespace=None):
    p = call('get', kind, name, *(['-n', namespace] if namespace else []), '-o', 'json')
    assert p.returncode == 0, 'read failed'
    return json.loads(p.stdout)


def stopped():
    assert get('deployment', 'pr10-executor', NS)['spec']['replicas'] == 0
    # Retained failed diagnostic Pods must not contain a running container.
    p = call('get', 'pods', '-n', NS, '-l', 'app=pr10-executor', '-o', 'json')
    assert p.returncode == 0
    assert all(x['status'].get('phase') in {'Failed', 'Succeeded'}
               for x in json.loads(p.stdout)['items']), 'executor-identity Pod still active'


def probe(name, changes, expected, marker=None):
    target = get('deployment', TARGET, NS)
    patch = [{'op': 'test', 'path': '/metadata/uid', 'value': target['metadata']['uid']},
             {'op': 'test', 'path': '/metadata/resourceVersion', 'value': target['metadata']['resourceVersion']}]
    patch.extend(changes)
    p = call('--as='+IDENTITY, 'patch', 'deployment', TARGET, '-n', NS,
             '--type=json', '-p', json.dumps(patch), '--dry-run=server', '-o', 'name')
    passed = (p.returncode == 0) == expected and (marker is None or marker in p.stderr)
    return {'case': name, 'expected_allowed': expected, 'allowed': p.returncode == 0,
            'expected_denial_marker': marker, 'passed': passed}


def replace(path, value):
    return {'op': 'add', 'path': path, 'value': value}


def main():
    stopped()
    before = get('deployment', TARGET, NS)
    assert before['metadata']['uid'] == '907688c9-33fb-4563-9a7b-a66c2948261a'
    assert before['spec']['replicas'] == 4
    binding = get('validatingadmissionpolicybinding', LOCK)
    assert binding['spec']['policyName'] == LOCK and 'Deny' in binding['spec']['validationActions']
    assert any(v['expression'] == 'false' for v in get('validatingadmissionpolicy', LOCK)['spec']['validations'])
    for name in ['pr10-executor-scope', 'pr10-executor-deployment-fields']:
        policy = get('validatingadmissionpolicy', name)
        assert policy['spec']['failurePolicy'] == 'Fail'
        assert policy['status']['observedGeneration'] == policy['metadata']['generation']
        assert not policy['status']['typeChecking'].get('expressionWarnings')
        assert get('validatingadmissionpolicybinding', name)['spec']['validationActions'] == ['Deny']
    restore = {k: binding[k] for k in ['apiVersion', 'kind', 'spec']}
    restore['metadata'] = {'name': LOCK}
    rows = [probe('bootstrap_blocks_scale', [replace('/spec/replicas', 5)], False, LOCK)]
    assert rows[0]['passed']
    try:
        assert call('delete', 'validatingadmissionpolicybinding', LOCK, '--wait=true').returncode == 0
        # Admission caches converge asynchronously. Retry only a server dry-run.
        for _ in range(15):
            first = probe('scale_up_one', [replace('/spec/replicas', 5)], True)
            if first['passed']:
                break
            time.sleep(1)
        rows.append(first)
        cases = [
            ('scale_up_five', [replace('/spec/replicas', 9)], True, None),
            ('restore_one', [replace('/spec/replicas', 3)], True, None),
            ('restore_to_one', [replace('/spec/replicas', 1)], True, None),
            ('zero_rejected', [replace('/spec/replicas', 0)], False, 'PR10_ACTION_REQUIRED'),
            ('over_budget_rejected', [replace('/spec/replicas', 10)], False, 'PR10_ACTION_REQUIRED'),
            ('image_rejected', [replace('/spec/template/spec/containers/0/image', 'invalid.example/test:blocked')], False, 'PR10_POD_TEMPLATE'),
            ('metadata_rejected', [replace('/metadata/labels/pr11-test', 'blocked'), replace('/spec/replicas', 5)], False, 'PR10_METADATA_CHANGE'),
            ('strategy_rejected', [replace('/spec/strategy', {'type': 'Recreate'}), replace('/spec/replicas', 5)], False, 'PR10_TARGET_STATE'),
        ]
        annotations = dict(before['spec']['template']['metadata'].get('annotations', {}))
        annotations['kubectl.kubernetes.io/restartedAt'] = datetime.now(timezone.utc).isoformat()
        cases.append(('restart_allowed', [replace('/spec/template/metadata/annotations', annotations)], True, None))
        for name, patch, expected, marker in cases:
            stopped()
            rows.append(probe(name, patch, expected, marker))
    finally:
        assert call('apply', '--server-side', '--field-manager=pr11-acceptance', '-f', '-', document=restore).returncode == 0, 'RESTORE BOOTSTRAP LOCK FAILED'
        for _ in range(15):
            last = probe('restored_bootstrap_blocks_scale', [replace('/spec/replicas', 5)], False, LOCK)
            if last['passed']:
                break
            time.sleep(1)
        rows.append(last)
    stopped()
    after = get('deployment', TARGET, NS)
    unchanged = before['spec'] == after['spec'] and before['metadata']['uid'] == after['metadata']['uid']
    report = {'passed': unchanged and all(x['passed'] for x in rows), 'cases': rows,
              'target_spec_unchanged': unchanged, 'executor_replicas': 0,
              'bootstrap_lock': get('validatingadmissionpolicybinding', LOCK)['spec']['validationActions'],
              'target_writes': 0}
    Path('pr11-live-admission.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    if not report['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
