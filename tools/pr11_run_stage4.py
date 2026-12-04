"""Run one opt-in real failure case in a new schema, retaining all prior ledgers.

SSH password comes from stdin/getpass and is passed only in the child environment.
Restores bootstrap Deny, stops the executor, restores configuration and performs
explicit operator cleanup of the exact isolated target after collecting evidence.
"""
import argparse
import asyncio
import base64
import copy
import getpass
import json
import os
import re
import shlex
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4
from dotenv import dotenv_values
from pr11_live_operator import Operator, ROOT, NS, LOCK
import pr11_prepare_acceptance_db as prepare

CASES = ('cancel_observing','target_drift','compensation','compensation_blocked','inverse_rejected',
         'inverse_response_lost','inverse_crash','missing','low_traffic','stale','alert_persists',
         'expired','restart_failure','cancel_compensating','cancel_rollback','cancel_inflight','worker_restart')


def run_case(op, case, user, password, image, pod_check_root=None, *, stage5=False):
    op.locked()
    target = op.target()
    assert target['spec']['replicas'] == 4
    dep = op.get('deployment','pr10-executor')
    assert re.fullmatch(r'docker.io/library/pr11-executor@sha256:[a-f0-9]{64}',image)
    assert dep['spec']['template']['spec']['containers'][0]['image']==image
    snapshots = [op.get('configmap','pr11-executor-config'),op.get('secret','pr11-executor-db')]
    lock = op.get('validatingadmissionpolicybinding',LOCK,None)
    tag = ('pr11-stage5-' if stage5 else 'pr11-stage4-')+case+'-'+uuid4().hex[:8]
    prefix = ROOT/'dist'/tag
    private = Path.home()/'.k8sagent'/tag
    prepare.PRIVATE, prepare.REPORT = private, Path(str(prefix)+'-database.json')
    asyncio.run(prepare.main())
    # The directory is protected by prepare.main(). Keep credentials out of
    # public evidence, while retaining a recovery snapshot if the operator exits.
    (private/'operator-recovery.json').write_text(json.dumps({
        'target':target,'deployment':dep,'configuration':snapshots,'lock':lock}),encoding='utf-8')
    op.forward_state=private/'forward-state.json'
    policy = {'schema_version':1,'policy_version':'pr11-isolated-stage4-v1',
              'require_distinct_approver':False,'allow_restore_replicas':True}
    (private/'approval-policy.json').write_text(json.dumps(policy))
    cm = copy.deepcopy(snapshots[0])
    cfg = json.loads(cm['data']['config.json'])
    cfg['database_schema'] = json.loads((private/'state.json').read_text())['schema']
    cm['data'].update({'config.json':json.dumps(cfg),'approval-policy.json':json.dumps(policy),
        'acceptance_executor.py':(ROOT/'tests/live_pr11_fault_executor.py').read_text()})
    secret = {'apiVersion':'v1','kind':'Secret','metadata':{'name':'pr11-executor-db','namespace':NS},
              'type':'Opaque','data':{'url':base64.b64encode((private/'executor-url').read_bytes()).decode()}}
    code = None
    cleanup = {'case':case,'evidence_prefix':str(prefix),'schema':cfg['database_schema'],'image':image}
    probe_original = None
    try:
        probe_original = op.get('configmap','pr11-health-probe')
        op.install_probe_controls()
        if stage5:
            probe=op.get('configmap','pr11-health-probe')
            probe['data']['probe.py']=probe['data']['probe.py'].replace(
                "svc.cluster.local/'", "svc.cluster.local/index.html'")
            op.apply(probe,force=True)
            op.remote('kubectl rollout restart deployment/pr11-health-probe -n '+NS)
            op.remote('kubectl rollout status deployment/pr11-health-probe -n '+NS+' --timeout=120s',timeout=130)
        # Fresh counters/scrape/recording rules must settle before execution baseline.
        print('Waiting for real probe baseline:',case,flush=True)
        time.sleep(95)
        op.apply(cm); op.apply(secret)
        if pod_check_root:
            assert re.fullmatch(r'/root/WuYong/k8sAgentSystem/pr11/[A-Za-z0-9_-]+/pr11-runtime-refresh',pod_check_root)
            check_code=("import sys;sys.path.insert(0,'tools');import pr11_run_pod_check as p;p.main(image="+
                        repr(image)+",expected_schema="+repr(cfg['database_schema'])+")")
            output=op.remote('cd '+shlex.quote(pod_check_root)+' && python3 -c '+shlex.quote(check_code),timeout=230)
            Path(str(prefix)+'-pod-preflight.log').write_text(output,encoding='utf-8')
            result=json.loads(op.remote('cat '+shlex.quote(pod_check_root+'/pr11-pod-preflight.json')))
            assert result['passed'] and result['schema']==cfg['database_schema'],result
        current = op.get('deployment','pr10-executor')
        template = copy.deepcopy(dep['spec']['template'])
        container = template['spec']['containers'][0]
        container['command'] = ['python','-B','/etc/pr10/acceptance_executor.py']
        container['env'] += [
            {'name':'APPROVAL_POLICY_FILE','value':'/etc/pr10/approval-policy.json'},
            {'name':'PR11_ACCEPTANCE_FAULT','value':{'inverse_response_lost':'inverse_response_lost',
                'cancel_inflight':'inverse_response_held','inverse_crash':'inverse_crash'}.get(case,'audit')}]
        op.patch('deployment','pr10-executor',[
            {'op':'test','path':'/metadata/resourceVersion','value':current['metadata']['resourceVersion']},
            {'op':'test','path':'/spec/replicas','value':0},
            {'op':'replace','path':'/spec/template','value':template}])
        op.remote('kubectl scale deployment/pr10-executor -n '+NS+' --replicas=1 --current-replicas=0')
        op.remote('kubectl rollout status deployment/pr10-executor -n '+NS+' --timeout=90s')
        op.start_forward()
        op.remote('kubectl delete validatingadmissionpolicybinding '+LOCK+' --wait=true')
        time.sleep(2)
        env = dict(os.environ,PR11_STAGE4_LIVE='1',PR11_LIVE_EXECUTION='1',PR11_STAGE4_CASE=case,
                   PR11_STAGE4_PRIVATE=str(private),PR11_STAGE4_PREFIX=str(prefix),
                   PR11_FORWARD_STATE=str(op.forward_state),
                   PR11_SSH_USER=user,PR11_SSH_PASSWORD=password)
        with Path(str(prefix)+'.log').open('w',encoding='utf-8') as log:
            test_file='tests/test_pr11_stage5_incident.py' if stage5 else 'tests/test_pr11_stage4_live.py'
            child = subprocess.Popen([sys.executable,'-m','pytest',test_file,'-q','-s','--tb=short'],
                cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                code = child.wait(timeout=1800)
            finally:
                if child.poll() is None:
                    child.terminate();child.wait(timeout=20)
        cleanup['patch_audit'] = op.patch_audit()
        print('Case completed:',case,'returncode',code,flush=True)
    finally:
        try:
            try:
                op.apply(lock)
            finally:
                op.remote('kubectl scale deployment/pr10-executor -n '+NS+' --replicas=0')
            op.stop_forward()
            # Wait for actual termination before changing mounted DB/configuration.
            until = time.monotonic()+100
            while time.monotonic()<until:
                pods=json.loads(op.remote('kubectl get pods -n '+NS+' -l app=pr10-executor -o json'))['items']
                if not any(p.get('status',{}).get('phase') in {'Running','Pending'} for p in pods): break
                time.sleep(2)
            else: raise TimeoutError('Executor termination deadline')
            op.remote('kubectl delete pdb pr11-compensation-block -n '+NS+' --ignore-not-found')
            op.remote('kubectl delete validatingadmissionpolicybinding pr11-acceptance-inverse-rejection --ignore-not-found')
            op.remote('kubectl delete validatingadmissionpolicy pr11-acceptance-inverse-rejection --ignore-not-found')
            current = op.target()
            # Only known acceptance changes may be removed by operator cleanup.
            normalized = copy.deepcopy(current['spec']); original = copy.deepcopy(target['spec'])
            normalized['replicas'] = original['replicas']
            for spec in (normalized,original):
                annotations=spec['template'].get('metadata',{}).get('annotations',{})
                annotations.pop('kubectl.kubernetes.io/restartedAt',None)
                if not annotations: spec['template'].get('metadata',{}).pop('annotations',None)
            assert normalized == original, 'Unexpected target change; retain for operator review'
            if current['spec'] != target['spec']:
                op.target_spec(target['spec'])
                cleanup['operator_restored_target'] = True
            for snapshot in snapshots: op.apply(snapshot)
            current=op.get('deployment','pr10-executor')
            op.patch('deployment','pr10-executor',[
                {'op':'test','path':'/metadata/resourceVersion','value':current['metadata']['resourceVersion']},
                {'op':'test','path':'/spec/replicas','value':0},
                {'op':'replace','path':'/spec/template','value':dep['spec']['template']}])
            if probe_original:
                op.apply(probe_original,force=True)
                op.remote('kubectl rollout restart deployment/pr11-health-probe -n '+NS)
                op.remote('kubectl rollout status deployment/pr11-health-probe -n '+NS+' --timeout=120s',timeout=130)
            op.locked()
            cleanup.update(returncode=code,executor_replicas=0,bootstrap_lock='Deny',
                           target_replicas=op.target()['spec']['replicas'],previous_configuration_restored=True)
        finally:
            Path(str(prefix)+'-cleanup.json').write_text(json.dumps(cleanup,indent=2))
            print(json.dumps(cleanup),flush=True)
            # Evidence is counted only after the final safety checks above passed.
            if not stage5:
                subprocess.run([sys.executable,str(ROOT/'tools/pr11_summarize_stage4.py')],cwd=ROOT,check=True)
    return code


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user',required=True)
    parser.add_argument('--password-stdin',action='store_true')
    parser.add_argument('--cases',nargs='+',choices=CASES,required=True)
    parser.add_argument('--image',required=True)
    parser.add_argument('--pod-check-root',help='Server build root; check the first new empty session only')
    args=parser.parse_args()
    password=sys.stdin.readline().strip() if args.password_stdin else getpass.getpass('SSH password: ')
    op=Operator(args.user,password)
    try:
        for index,case in enumerate(args.cases):
            if run_case(op,case,args.user,password,args.image,args.pod_check_root if index==0 else None):
                raise SystemExit(1)
    finally:
        op.close()


if __name__=='__main__':
    main()
