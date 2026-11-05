"""Offline PR10 admission expression checks on pinned Kubernetes 1.30 declarations.

Reuses PR8 schema/cases, adapting the actual-write and exact-target rules. Never deploys.
"""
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
    pr11='--pr11' in sys.argv
    here=Path(__file__).resolve().parent
    root=here.parents[1]
    go=shutil.which('go')
    if not go:raise RuntimeError('Go 1.22+ required')
    state=Path(tempfile.mkdtemp(prefix='pr10-k8s-cel-'))
    print('CEL_CHECK_STATE='+str(state),flush=True)
    for name in ('main.go','go.mod','go.sum'):shutil.copyfile(here/name,state/name)
    caches=[p for p in Path(tempfile.gettempdir()).glob('pr8-k8s-cel-*')
            if (p/'deployment.schema.json').exists() and (p/'namespace.schema.json').exists()]
    if caches:
        cache=max(caches,key=lambda p:p.stat().st_mtime)
        for name in ('deployment.schema.json','namespace.schema.json'):shutil.copyfile(cache/name,state/name)
    else:
        with urlopen('https://raw.githubusercontent.com/kubernetes/kubernetes/v1.30.1/api/openapi-spec/swagger.json',timeout=30) as r:swagger=json.load(r)
        for name,definition in (('deployment','io.k8s.api.apps.v1.Deployment'),('namespace','io.k8s.api.core.v1.Namespace')):
            (state/(name+'.schema.json')).write_text(json.dumps(resolve(swagger['definitions'][definition],swagger['definitions'],(definition,))))
    policies=[next(yaml.safe_load_all((root/('deploy/pr11-executor' if pr11 else 'deploy/pr10-executor')/name).read_text(encoding='utf-8')))
              for name in ('20-scope.yaml','25-deployment-fields.yaml')]
    (state/'policies.json').write_text(json.dumps(policies))
    subprocess.run([sys.executable,str(here/'generate_cases.py'),str(state/'source.json')],check=True)
    cases=json.loads((state/'source.json').read_text().replace('pr8-test-web','pr10-test-web'))
    for case in cases:
        case['input']['request']['dryRun']=False
        if case['name'] in {'actual-write','request-null-dryrun-rejected','request-missing-dryRun-rejected'}:
            case['pass']=True
        if case['name'] in {'other-deployment-scale-up','other-deployment-restart'}:
            case['pass']=False
        if pr11 and case['name']=='scale-down':case['pass']=True
    if pr11:
        for name,old,new,allowed in [('restore-five',7,2,True),('restore-over-budget',8,2,False),('restore-zero',3,0,False)]:
            case=deepcopy(cases[0]);case.update(name=name,**{'pass':allowed,'noErrors':False})
            case['input']['oldObject']['spec']['replicas']=old
            case['input']['object']['spec']['replicas']=new
            cases.append(case)
    for name in ('another-target','missing-target-name'):
        case=deepcopy(cases[0]);case.update(name=name,**{'pass':False,'noErrors':False})
        if name=='another-target':case['input']['request']['name']='other'
        else:del case['input']['request']['name']
        cases.append(case)
    (state/'cases.json').write_text(json.dumps(cases))
    subprocess.run([go,'run','-mod=readonly','.'],cwd=state,check=True,timeout=600)


if __name__=='__main__':main()
