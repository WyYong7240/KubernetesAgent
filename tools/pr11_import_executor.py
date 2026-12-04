"""Import the verified PR11 OCI archive into the local containerd k8s.io cache.

Run on 192.168.3.221 with kubectl and existing containerd socket access.
Does not update Deployments, guards, database or Workers.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
import re

DIGEST = 'sha256:14419b74d055673686545657ea688ca7aee60225759efff2167454843cca7d10'
PINNED = 'docker.io/library/pr11-executor@' + DIGEST


def run(argv):
    return subprocess.run(argv, capture_output=True, text=True, check=True, timeout=120).stdout


def kube(*args):
    return json.loads(run(['kubectl','--request-timeout=15s',*args,'-o','json']))


def main(argv=None, expected_digest=DIGEST):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive',type=Path,default=Path('pr11-executor.oci.tar'))
    args = parser.parse_args(argv)
    assert re.fullmatch(r'sha256:[0-9a-f]{64}',expected_digest)
    digest=expected_digest
    pinned_ref='docker.io/library/pr11-executor@'+digest
    if not args.archive.is_file():
        candidate = Path('pr11-executor-build') / args.archive.name
        hint = '\nFound candidate: ' + str(candidate.resolve()) if candidate.is_file() else ''
        raise SystemExit('OCI archive not found: ' + str(args.archive.resolve()) + hint +
                         '\nPass its actual path with --archive. The source bundle .tar.gz is not the OCI image archive.')
    addresses = json.loads(run(['ip','-j','address']))
    assert any(a.get('local') == '192.168.3.221' for i in addresses for a in i.get('addr_info',[])), 'Run on the build/master host 192.168.3.221'
    nodes = kube('get','nodes')['items']
    nodes = [n for n in nodes if any(a['type']=='InternalIP' and a['address']=='192.168.3.221' for a in n['status']['addresses'])]
    assert len(nodes)==1, 'Expected one cluster node at the local host address'
    node = nodes[0]['metadata']['name']
    assert kube('get','deployment','pr10-executor','-n','k8sagentsystem')['spec']['replicas']==0
    lock = kube('get','validatingadmissionpolicybinding','pr10-executor-bootstrap-lock')['spec']
    assert lock['policyName']=='pr10-executor-bootstrap-lock' and 'Deny' in lock['validationActions']
    with tarfile.open(args.archive) as archive:
        index = json.load(archive.extractfile('index.json'))
        assert len(index['manifests'])==1 and index['manifests'][0]['digest']==digest, 'Unexpected image manifest'
        descriptor=index['manifests'][0]
        assert descriptor.get('platform')=={'architecture':'amd64','os':'linux'}, 'Unexpected image platform'
        raw=archive.extractfile('blobs/sha256/'+digest.split(':')[1]).read()
        assert 'sha256:'+hashlib.sha256(raw).hexdigest()==digest
    print(run(['ctr','--namespace','k8s.io','images','import','--digests',str(args.archive)]).strip())
    listing=run(['ctr','--namespace','k8s.io','images','list'])
    rows=[line.split() for line in listing.splitlines()[1:] if line.strip()]
    candidates=[r for r in rows if len(r)>2 and r[2]==digest]
    assert candidates, 'Imported digest not found in containerd image metadata'
    pinned=[r for r in rows if r[0]==pinned_ref]
    if pinned:
        assert pinned[0][2]==digest, 'Existing pinned reference differs'
    else:
        print(run(['ctr','--namespace','k8s.io','images','tag',candidates[0][0],pinned_ref]).strip())
    rows=[line.split() for line in run(['ctr','--namespace','k8s.io','images','list']).splitlines()[1:] if line.strip()]
    assert any(len(r)>2 and r[0]==pinned_ref and r[2]==digest for r in rows)
    assert kube('get','deployment','pr10-executor','-n','k8sagentsystem')['spec']['replicas']==0
    result={'node':node,'image':pinned_ref,'containerd_namespace':'k8s.io','imported':True,'deployed':False}
    Path('pr11-image-import.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result,indent=2))
    print('Local image cache import only. Executor remains stopped; bootstrap lock retained.')


if __name__=='__main__':
    main()
