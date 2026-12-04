"""Build only; leaves cluster, database, executor replicas and guards untouched."""
import json
from pathlib import Path
import shutil
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
BASE = 'docker.io/library/python:3.12-slim@sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159'


def kubectl(*args):
    result = subprocess.run(['kubectl','--request-timeout=15s',*args,'-o','json'],
                            capture_output=True,text=True,check=True,timeout=20)
    return json.loads(result.stdout)


def main():
    if not shutil.which('buildctl'):
        raise SystemExit('buildctl unavailable. Return this output; do not install or change a container runtime.')
    deployment = kubectl('get','deployment','pr10-executor','-n','k8sagentsystem')
    assert deployment['spec']['replicas'] == 0, 'Executor must stay stopped'
    binding = kubectl('get','validatingadmissionpolicybinding','pr10-executor-bootstrap-lock')
    assert binding['spec']['policyName'] == 'pr10-executor-bootstrap-lock'
    assert 'Deny' in binding['spec']['validationActions'], 'Bootstrap lock required'
    target = kubectl('get','deployment','pr10-test-web','-n','k8sagentsystem')
    assert target['metadata']['uid'] == '907688c9-33fb-4563-9a7b-a66c2948261a'
    assert target['spec']['replicas'] == 4
    archive = ROOT/'pr11-executor.oci.tar'
    metadata = ROOT/'pr11-buildkit-metadata.json'
    if archive.exists() or metadata.exists():
        raise SystemExit('Existing build artifacts retained. Move them aside explicitly before a new build.')
    subprocess.run(['buildctl','build','--frontend','dockerfile.v0',
                    '--local','context=.', '--local','dockerfile=deploy/pr11-executor',
                    '--opt','build-arg:BASE_IMAGE='+BASE,
                    '--output','type=oci,name=docker.io/library/pr11-executor:acceptance,dest='+str(archive),
                    '--metadata-file',str(metadata)],cwd=ROOT,check=True)
    with tarfile.open(archive) as bundle:
        index = json.load(bundle.extractfile('index.json'))
    result = {'image_tag':'docker.io/library/pr11-executor:acceptance',
              'oci_archive':archive.name,'oci_descriptors':index['manifests'],
              'buildkit_metadata':json.loads(metadata.read_text()),'base_image':BASE,
              'deployed':False,'imported_into_containerd':False,
              'note':'OCI descriptors must be reconciled with containerd image metadata before deployment.'}
    (ROOT/'pr11-image-build.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result,indent=2))
    print('Build only. No cluster/database configuration changed. Return pr11-image-build.json.')


if __name__ == '__main__':
    main()
