"""Project the prepared isolated session into new objects while executor stays at zero."""
import argparse
import json
from pathlib import Path
import re
import subprocess


def run(*args,stdin=None):
    p=subprocess.run(['kubectl','--request-timeout=15s',*args],input=stdin,
                     capture_output=True,text=True,timeout=25)
    if p.returncode:
        # A failing apply may echo Secret input; never print stderr or bindings.
        raise RuntimeError('kubectl operation failed; credential-bearing output suppressed')
    return p.stdout


def get(kind,name):
    return json.loads(run('get',kind,name,'-n','k8sagentsystem','-o','json'))


def locked():
    b=json.loads(run('get','validatingadmissionpolicybinding','pr10-executor-bootstrap-lock','-o','json'))
    assert b['spec']['policyName']=='pr10-executor-bootstrap-lock' and 'Deny' in b['spec']['validationActions']
    assert get('deployment','pr10-executor')['spec']['replicas']==0


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--private-dir',type=Path,required=True)
    args=parser.parse_args();p=args.private_dir
    locked()
    config=json.loads((p/'config.json').read_text())
    assert re.fullmatch('pr11_live_[a-f0-9]{32}',config.get('database_schema',''))
    assert (p/'executor-url').read_text().startswith('postgresql+asyncpg://')
    original=get('configmap','pr10-executor-config')
    data={'config.json':json.dumps(config),'policy.json':original['data']['policy.json']}
    cm={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'pr11-executor-config','namespace':'k8sagentsystem'},'data':data}
    secret_db=run('create','secret','generic','pr11-executor-db','-n','k8sagentsystem',
                  '--from-file=url='+str(p/'executor-url'),'--dry-run=client','-o','json')
    secret_control=run('create','secret','generic','pr11-control-config','-n','k8sagentsystem',
                       '--from-env-file='+str(p/'control.env'),'--dry-run=client','-o','json')
    for document in (json.dumps(cm),secret_db,secret_control):
        run('apply','--server-side','--field-manager=pr11-acceptance','--dry-run=server','-f','-',stdin=document)
    for document in (json.dumps(cm),secret_db,secret_control):
        locked()
        # No last-applied annotation containing duplicate credentials.
        run('apply','--server-side','--field-manager=pr11-acceptance','-f','-',stdin=document)
    dep=get('deployment','pr10-executor');spec=dep['spec']['template']['spec']
    patch=[{'op':'test','path':'/metadata/uid','value':dep['metadata']['uid']},
           {'op':'test','path':'/metadata/resourceVersion','value':dep['metadata']['resourceVersion']},
           {'op':'test','path':'/spec/replicas','value':0}]
    for name,source,new in [('config','configMap','pr11-executor-config'),('database','secret','pr11-executor-db')]:
        matches=[i for i,v in enumerate(spec['volumes']) if v['name']==name]
        assert len(matches)==1
        field='name' if source=='configMap' else 'secretName'
        patch.append({'op':'replace','path':f'/spec/template/spec/volumes/{matches[0]}/{source}/{field}','value':new})
    matches=[i for i,c in enumerate(spec['containers']) if c['name']=='executor'];assert len(matches)==1
    i=matches[0];envfrom=spec['containers'][i]['envFrom']
    matches=[j for j,v in enumerate(envfrom) if v.get('secretRef',{}).get('name') in {'pr10-control-config','pr11-control-config'}]
    assert len(matches)==1
    patch.append({'op':'replace','path':f'/spec/template/spec/containers/{i}/envFrom/{matches[0]}/secretRef/name','value':'pr11-control-config'})
    args=('patch','deployment','pr10-executor','-n','k8sagentsystem','--type=json','-p',json.dumps(patch))
    run(*args,'--dry-run=server');locked();run(*args);locked()
    report={'schema':config['database_schema'],'configmap':'pr11-executor-config','database_secret':'pr11-executor-db',
            'identity_secret':'pr11-control-config','executor_replicas':0,'bootstrap_lock':'Deny',
            'old_pr10_objects_preserved':True,'pod_database_access_verified':False}
    Path('pr11-database-configured.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))
    print('Credentials configured only. Executor not started; runtime database/network checks still required.')


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print('Configuration stopped; credential-bearing output suppressed. Failure type:',type(exc).__name__)
        raise SystemExit(1) from None
