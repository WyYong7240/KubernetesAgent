"""Stage PR11 under the existing bootstrap lock; never start the executor."""
import json
from pathlib import Path
import subprocess
import time
import re

ROOT = Path(__file__).resolve().parents[1]
IMAGE = 'docker.io/library/pr11-executor@sha256:14419b74d055673686545657ea688ca7aee60225759efff2167454843cca7d10'


def run(*args):
    return subprocess.run(['kubectl','--request-timeout=15s',*args],
                          capture_output=True,text=True,timeout=25,check=True).stdout


def get(kind,name,namespace=None):
    return json.loads(run('get',kind,name,*(['-n',namespace] if namespace else []),'-o','json'))


def locked():
    b=get('validatingadmissionpolicybinding','pr10-executor-bootstrap-lock')['spec']
    p=get('validatingadmissionpolicy','pr10-executor-bootstrap-lock')['spec']
    assert b['policyName']=='pr10-executor-bootstrap-lock' and 'Deny' in b['validationActions']
    assert p['failurePolicy']=='Fail' and any(v['expression']=='false' for v in p['validations'])
    assert get('deployment','pr10-executor','k8sagentsystem')['spec']['replicas']==0


def main(image=IMAGE):
    assert re.fullmatch(r'docker\.io/library/pr11-executor@sha256:[0-9a-f]{64}',image)
    locked()
    node=get('node','master')
    assert any(a['address']=='192.168.3.221' for a in node['status']['addresses'])
    assert any(c['type']=='Ready' and c['status']=='True' for c in node['status']['conditions'])
    target=get('deployment','pr10-test-web','k8sagentsystem')
    assert target['metadata']['uid']=='907688c9-33fb-4563-9a7b-a66c2948261a' and target['spec']['replicas']==4
    for name in ('20-scope.yaml','25-deployment-fields.yaml','70-metrics-egress.yaml'):
        run('apply','--dry-run=server','-f',str(ROOT/'deploy/pr11-executor'/name))
    for name in ('20-scope.yaml','25-deployment-fields.yaml'):
        locked()
        print(run('apply','-f',str(ROOT/'deploy/pr11-executor'/name)).strip())
    for name in ('pr10-executor-scope','pr10-executor-deployment-fields'):
        for _ in range(30):
            policy=get('validatingadmissionpolicy',name)
            status=policy.get('status',{})
            if status.get('observedGeneration')==policy['metadata']['generation']:
                assert 'typeChecking' in status and not status['typeChecking'].get('expressionWarnings'), 'CEL type checking failed'
                break
            time.sleep(1)
        else:
            raise RuntimeError('Policy type checking did not converge; bootstrap lock retained')
    locked()
    print(run('apply','-f',str(ROOT/'deploy/pr11-executor/70-metrics-egress.yaml')).strip())
    deployment=get('deployment','pr10-executor','k8sagentsystem')
    containers=deployment['spec']['template']['spec']['containers']
    matches=[i for i,c in enumerate(containers) if c['name']=='executor']
    assert len(matches)==1
    i=matches[0];prefix=f'/spec/template/spec/containers/{i}'
    env=[e for e in containers[i].get('env',[]) if e['name']!='VERIFICATION_POLICY_FILE']
    env.append({'name':'VERIFICATION_POLICY_FILE','value':'/etc/pr11/health-policy.json'})
    patch=[{'op':'test','path':'/metadata/uid','value':deployment['metadata']['uid']},
           {'op':'test','path':'/metadata/resourceVersion','value':deployment['metadata']['resourceVersion']},
           {'op':'test','path':'/spec/replicas','value':0},
           {'op':'replace','path':prefix+'/image','value':image},
           {'op':'add','path':prefix+'/imagePullPolicy','value':'Never'},
           {'op':'add','path':prefix+'/env','value':env},
           {'op':'add','path':'/spec/template/spec/nodeName','value':'master'}]
    args=('patch','deployment','pr10-executor','-n','k8sagentsystem','--type=json','-p',json.dumps(patch))
    run(*args,'--dry-run=server')
    locked()
    run(*args)
    locked()
    after=get('deployment','pr10-test-web','k8sagentsystem')
    assert after['metadata']['uid']==target['metadata']['uid'] and after['spec']==target['spec']
    result={'image':image,'node':'master','executor_replicas':0,'bootstrap_lock':'Deny',
            'guards':'PR11 applied; typeChecking no warnings','metrics_egress':'192.168.3.221:9446',
            'database_preparation':'not performed by this script','executor_started':False,'target_spec_unchanged':True}
    Path('pr11-executor-stage.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result,indent=2))
    print('Staged only. Executor remains stopped and bootstrap lock retained. Database checks are separate.')


if __name__=='__main__':
    main()
