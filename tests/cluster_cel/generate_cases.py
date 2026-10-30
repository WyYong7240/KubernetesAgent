from pathlib import Path
from copy import deepcopy
import json
import sys
import yaml

old = next(yaml.safe_load_all((Path(__file__).resolve().parents[2] / 'deploy/pr8-test-workload.yaml').read_text(encoding='utf-8')))
old['metadata'].update(uid='test-uid', resourceVersion='1', annotations={'keep': 'value'})
old['spec']['template']['metadata']['annotations'] = {'keep': 'value'}
old['status'] = {'availableReplicas': 2}
base = {
    'object': deepcopy(old), 'oldObject': old,
    'namespaceObject': {'metadata': {'labels': {'ops-agent.io/enrolled': 'true'}}},
    'request': {'dryRun': True, 'operation': 'UPDATE',
                'resource': {'group': 'apps', 'version': 'v1', 'resource': 'deployments'},
                # AdmissionRequest.subResource uses omitempty for main resources.
                'namespace': 'k8sagentsystem', 'name': 'pr8-test-web'},
}
base['object']['spec']['replicas'] = 3
cases = []

def add(name, expected, changes, seed=base, *, no_errors=False):
    c = deepcopy(seed)
    for path, value in changes:
        ref = c
        for key in path[:-1]:
            ref = ref[key]
        ref[path[-1]] = value
    cases.append({'name': name, 'pass': expected, 'noErrors': no_errors, 'input': c})

add('scale-up', True, [])
template_namespace = deepcopy(base)
for field in ('object', 'oldObject'):
    template_namespace[field]['spec']['template']['metadata']['namespace'] = 'k8sagentsystem'
add('unchanged-template-namespace-allowed', True, [], template_namespace, no_errors=True)
serialized_metadata = deepcopy(base)
for field in ('object', 'oldObject'):
    serialized_metadata[field]['metadata']['creationTimestamp'] = '2026-10-28T12:00:00Z'
    serialized_metadata[field]['spec']['template']['metadata']['creationTimestamp'] = None
add('serialized-metadata-null-template-timestamp', True, [], serialized_metadata, no_errors=True)
add('main-resource-explicit-empty-subresource', True, [(('request','subResource'),'')], no_errors=True)
add('main-resource-null-subresource-rejected', False, [(('request','subResource'),None)], no_errors=True)
add('request-null-dryrun-rejected', False, [(('request','dryRun'),None)], no_errors=True)
add('request-null-namespace-rejected', False, [(('request','namespace'),None)], no_errors=True)
for field in ('dryRun', 'namespace'):
    missing = deepcopy(base)
    del missing['request'][field]
    add('request-missing-' + field + '-rejected', False, [], missing, no_errors=True)
core_resource = deepcopy(base)
del core_resource['request']['resource']['group']
core_resource['request']['resource']['resource'] = 'configmaps'
add('request-omitted-core-api-group-rejected', False, [], core_resource, no_errors=True)
add('scale-upper-increment', True, [(('object','spec','replicas'),7)])
add('scale-increment-over', False, [(('object','spec','replicas'),8)])
add('scale-total-over', False, [(('oldObject','spec','replicas'),49),(('object','spec','replicas'),51)])
add('scale-down', False, [(('object','spec','replicas'),1)])
add('noop', False, [(('object','spec','replicas'),2)])
add('actual-write', False, [(('request','dryRun'),False)])
add('other-deployment-scale-up', True, [(('request','name'),'another-web'), (('object','metadata','name'),'another-web'), (('oldObject','metadata','name'),'another-web')])
add('wrong-namespace', False, [(('request','namespace'),'social-network')])
add('scale-subresource', False, [(('request','subResource'),'scale')])
add('status-subresource', False, [(('request','subResource'),'status')])
add('wrong-resource', False, [(('request','resource','resource'),'statefulsets')])
add('create', False, [(('request','operation'),'CREATE')])
add('unenrolled', False, [(('namespaceObject','metadata','labels','ops-agent.io/enrolled'),'false')])
for field,value in [('namespace','other'),('uid','wrong'),('resourceVersion','wrong'),('labels',{'app':'other'}),('annotations',{'extra':'bad'}),('finalizers',['bad']),('ownerReferences',[{'uid':'bad','name':'bad','kind':'Pod','apiVersion':'v1'}])]:
    add('root-'+field,False,[(('object','metadata',field),value)])
for field,value in [('minReadySeconds',9),('paused',True),('progressDeadlineSeconds',99),('revisionHistoryLimit',4),('selector',{'matchLabels':{'app':'other'}})]:
    add('spec-'+field,False,[(('object','spec',field),value)])
add('image-change',False,[(('object','spec','template','spec','containers'),[{'name':'web','image':'example.invalid/other:1'}])])
add('template-label',False,[(('object','spec','template','metadata','labels'),{'app':'other'})])
restart=deepcopy(base)
restart['object']['spec']['replicas']=2
restart['object']['spec']['template']['metadata']['annotations']['kubectl.kubernetes.io/restartedAt']='2026-10-29T15:00:00+08:00'
add('restart',True,[],restart)
add('other-deployment-restart',True,[(('request','name'),'another-web'),(('object','metadata','name'),'another-web'),(('oldObject','metadata','name'),'another-web')],restart)
add('similar-namespace-rejected',False,[(('request','namespace'),'k8sagentsystem-extra')],restart)
add('mixed-scale-and-restart',False,[(('object','spec','replicas'),3)],restart)
add('restart-invalid-timestamp',False,[(('object','spec','template','metadata','annotations','kubectl.kubernetes.io/restartedAt'),'invalid')],restart)
add('restart-extra-annotation',False,[(('object','spec','template','metadata','annotations','extra'),'bad')],restart)
add('restart-delete-existing-annotation',False,[(('object','spec','template','metadata','annotations'),{'kubectl.kubernetes.io/restartedAt':'2026-10-29T07:00:00Z'})],restart)
add('restart-same-timestamp',False,[(('oldObject','spec','template','metadata','annotations','kubectl.kubernetes.io/restartedAt'),'2026-10-29T15:00:00+08:00')],restart)
add('restart-template-finalizer',False,[(('object','spec','template','metadata','finalizers'),['bad'])],restart)
add('restart-template-namespace',False,[(('object','spec','template','metadata','namespace'),'other')],restart)
add('restart-insufficient-replicas',False,[(('oldObject','spec','replicas'),1),(('object','spec','replicas'),1)],restart)
Path(sys.argv[1]).write_text(json.dumps(cases),encoding='utf-8')
print('CASES_GENERATED',len(cases))
