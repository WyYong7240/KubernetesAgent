"""Inspect probe endpoints and optionally grant namespace-local Prometheus discovery."""
import argparse
import json
import subprocess


def run(*args, data=None):
    result = subprocess.run(['kubectl', '--request-timeout=15s', *args], input=data,
                            capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--grant-discovery', action='store_true')
    args = parser.parse_args()
    pods = json.loads(run('get', 'pods', '-n', 'monitoring', '-l',
                          'app.kubernetes.io/name=prometheus', '-o', 'json'))['items']
    accounts = {p['spec'].get('serviceAccountName', 'default') for p in pods}
    if len(accounts) != 1 or 'default' in accounts:
        raise RuntimeError('Expected one dedicated Prometheus ServiceAccount; stop for review')
    account = next(iter(accounts))
    print('Prometheus ServiceAccount:', account)
    for kind in ('services', 'endpoints', 'pods'):
        print(run('get', kind, '-n', 'k8sagentsystem', '-l', 'app=pr11-health-probe', '-o', 'wide').strip())
    missing = []
    for kind in ('services', 'endpoints', 'pods'):
        for verb in ('get', 'list', 'watch'):
            # can-i uses exit 1 for a valid denial; distinguish that from errors.
            r = subprocess.run(['kubectl', '--request-timeout=15s', 'auth', 'can-i', verb, kind,
                                '-n', 'k8sagentsystem', '--as=system:serviceaccount:monitoring:' + account],
                               capture_output=True, text=True, timeout=20)
            answer = r.stdout.strip()
            if answer not in ('yes', 'no') or r.returncode not in (0, 1):
                raise RuntimeError('Permission check inconclusive: ' + r.stderr.strip())
            print(verb, kind, answer)
            if answer == 'no':
                missing.append((verb, kind))
    if not missing:
        print('Discovery permissions are present; no RBAC changes made. Return output for endpoint/network diagnosis.')
        return
    if not args.grant_discovery:
        print('Missing discovery permissions. Re-run with --grant-discovery to add namespace-local read access.')
        return
    role = {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'Role',
            'metadata': {'name': 'pr11-prometheus-discovery', 'namespace': 'k8sagentsystem'},
            'rules': [{'apiGroups': [''], 'resources': ['services', 'endpoints', 'pods'],
                       'verbs': ['get', 'list', 'watch']}]}
    binding = {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'RoleBinding',
               'metadata': role['metadata'].copy(),
               'roleRef': {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Role', 'name': role['metadata']['name']},
               'subjects': [{'kind': 'ServiceAccount', 'namespace': 'monitoring', 'name': account}]}
    document = json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': [role, binding]})
    print(run('apply', '--dry-run=server', '-f', '-', data=document).strip())
    print(run('apply', '-f', '-', data=document).strip())
    print('Namespace-local discovery granted; no Secret access, writes, or cluster-wide binding granted.')
    print('Return this output. Prometheus discovery may need time to reconnect its watches.')


if __name__ == '__main__':
    main()
