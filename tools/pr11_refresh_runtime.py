"""Build/import/stage the corrected collector, then recheck the real read-only Pod.

Preserves the existing isolated database, executor=0 and bootstrap Deny throughout.
"""
import json
import os
from pathlib import Path
import pr11_build_executor as build
import pr11_import_executor as importer
import pr11_stage_executor as stage
import pr11_run_pod_check as check

ROOT=Path(__file__).resolve().parents[1]


def main():
    os.chdir(ROOT)
    stage.locked()
    # Stop before any expensive work if this is not the configured PR11 session.
    spec=stage.get('deployment','pr10-executor','k8sagentsystem')['spec']['template']['spec']
    assert any(v.get('configMap',{}).get('name')=='pr11-executor-config' for v in spec['volumes'])
    assert any(v.get('secret',{}).get('secretName')=='pr11-executor-db' for v in spec['volumes'])
    build.main()
    data=json.loads((ROOT/'pr11-image-build.json').read_text())
    digest=data['buildkit_metadata']['containerimage.digest']
    assert len(data['oci_descriptors'])==1 and data['oci_descriptors'][0]['digest']==digest
    image='docker.io/library/pr11-executor@'+digest
    importer.main(['--archive',str(ROOT/'pr11-executor.oci.tar')],expected_digest=digest)
    stage.main(image=image)
    check.main(image=image)
    result=json.loads((ROOT/'pr11-pod-preflight.json').read_text())
    stage.locked()
    report={'image':image,'pod_check':result,'executor_replicas':0,'bootstrap_lock':'Deny',
            'database_session_preserved':True,'real_execution_started':False}
    (ROOT/'pr11-runtime-refresh.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))
    if not result.get('passed'):
        raise SystemExit('Read-only probe failed. Return pr11-runtime-refresh.json; do not unlock.')


if __name__=='__main__':
    main()
