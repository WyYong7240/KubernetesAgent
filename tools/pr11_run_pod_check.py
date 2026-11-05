"""Create a short-lived read-only probe with the staged executor's identity/config."""
import copy
import json
from pathlib import Path
import subprocess
import time
import re
from uuid import uuid4

ROOT=Path(__file__).resolve().parent
IMAGE='docker.io/library/pr11-executor@sha256:14419b74d055673686545657ea688ca7aee60225759efff2167454843cca7d10'
SCHEMA='pr11_live_d3823b4e4454421f8d0cbcdb6fe98329'


def run(*args,stdin=None):
    r=subprocess.run(['kubectl','--request-timeout=15s',*args],input=stdin,
                     capture_output=True,text=True,timeout=25)
    if r.returncode:raise RuntimeError('kubectl operation failed; raw output suppressed')
    return r.stdout


def locked():
    lock=json.loads(run('get','validatingadmissionpolicybinding','pr10-executor-bootstrap-lock','-o','json'))
    assert lock['spec']['policyName']=='pr10-executor-bootstrap-lock' and 'Deny' in lock['spec']['validationActions']
    dep=json.loads(run('get','deployment','pr10-executor','-n','k8sagentsystem','-o','json'))
    assert dep['spec']['replicas']==0
    return dep


def main(image=None,expected_schema=SCHEMA):
    assert re.fullmatch(r'pr11_live_[a-f0-9]{32}',expected_schema)
    dep=locked();spec=copy.deepcopy(dep['spec']['template']['spec'])
    assert spec['nodeName']=='master' and spec['serviceAccountName']=='pr10-executor'
    assert len(spec['containers'])==1 and not spec.get('initContainers')
    container=spec['containers'][0]
    container['env']=[e for e in container.get('env',[]) if e['name']!='PR11_EXPECTED_SCHEMA']
    container['env'].append({'name':'PR11_EXPECTED_SCHEMA','value':expected_schema})
    # Standalone diagnostics inspect the currently staged fixed image. The refresh
    # orchestrator still passes its just-built digest for an exact comparison.
    if image is None:image=container['image']
    assert re.fullmatch(r'docker\.io/library/pr11-executor@sha256:[0-9a-f]{64}',image)
    assert container['name']=='executor' and container['image']==image and container['imagePullPolicy']=='Never'
    code=(ROOT/'pr11_pod_readonly_check.py').read_text()
    compile(code,'pr11_pod_readonly_check.py','exec')
    container['command']=['python','-B','-c',code];container['args']=[]
    for key in ('readinessProbe','livenessProbe','startupProbe','ports'):
        container.pop(key,None)
    spec.update(restartPolicy='Never',activeDeadlineSeconds=150,terminationGracePeriodSeconds=5)
    name='pr11-executor-preflight-'+uuid4().hex[:10]
    # Same app label means the existing executor boundary/metrics egress apply.
    pod={'apiVersion':'v1','kind':'Pod','metadata':{'name':name,'namespace':'k8sagentsystem',
         'labels':copy.deepcopy(dep['spec']['template']['metadata']['labels'])},'spec':spec}
    payload=json.dumps(pod)
    run('create','--dry-run=server','-f','-',stdin=payload)
    locked();run('create','-f','-',stdin=payload)
    print('Created read-only preflight Pod:',name,flush=True)
    phase=''
    for _ in range(90):
        doc=json.loads(run('get','pod',name,'-n','k8sagentsystem','-o','json'))
        phase=doc.get('status',{}).get('phase','')
        if phase in ('Succeeded','Failed'):break
        waiting=[c.get('state',{}).get('waiting',{}).get('reason') for c in doc.get('status',{}).get('containerStatuses',[])]
        if any(reason in ('ErrImageNeverPull','ImagePullBackOff','CreateContainerConfigError','InvalidImageName') for reason in waiting):
            break
        time.sleep(2)
    try:
        logs=run('logs',name,'-n','k8sagentsystem','--tail=20')
    except RuntimeError:
        logs=''
    rows=[line.split('=',1)[1] for line in logs.splitlines() if line.startswith('PR11_PREFLIGHT_RESULT=')]
    result=json.loads(rows[-1]) if rows else {'passed':False,'failure_type':'NoSanitizedResult'}
    result.update(pod=name,pod_phase=phase)
    result['container_wait_reasons']=[c.get('state',{}).get('waiting',{}).get('reason') for c in doc.get('status',{}).get('containerStatuses',[]) if c.get('state',{}).get('waiting')]
    locked()
    if phase=='Succeeded' and result.get('passed'):
        run('delete','pod',name,'-n','k8sagentsystem','--wait=false')
        result['probe_delete_requested']=True
    else:
        result['probe_retained_for_diagnosis']=True
    Path('pr11-pod-preflight.json').write_text(json.dumps(result,indent=2))
    print(json.dumps(result,indent=2))
    print('Executor Deployment remains at zero and bootstrap lock remains Deny. No executor server or Worker started.')


if __name__=='__main__':
    main()
