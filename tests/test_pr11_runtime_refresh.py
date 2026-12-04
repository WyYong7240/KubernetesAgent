"""Operator batching must stop on failure and pin the digest it just built."""
import importlib
import json
from pathlib import Path
import pytest


@pytest.mark.parametrize('mismatch,probe_passed',[(False,True),(True,True),(False,False)])
def test_refresh_fences_each_stage_and_uses_new_manifest(tmp_path,monkeypatch,mismatch,probe_passed):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'tools'))
    module=importlib.import_module('pr11_refresh_runtime')
    monkeypatch.setattr(module,'ROOT',tmp_path)
    calls=[];digest='sha256:'+'a'*64
    monkeypatch.setattr(module.stage,'locked',lambda:calls.append('locked'))
    monkeypatch.setattr(module.stage,'get',lambda *a:{'spec':{'template':{'spec':{'volumes':[
        {'configMap':{'name':'pr11-executor-config'}},{'secret':{'secretName':'pr11-executor-db'}}]}}}})
    def build():
        calls.append('build')
        (tmp_path/'pr11-image-build.json').write_text(json.dumps({
            'buildkit_metadata':{'containerimage.digest':digest},
            'oci_descriptors':[{'digest':'sha256:'+'b'*64 if mismatch else digest}]}))
    monkeypatch.setattr(module.build,'main',build)
    def import_image(argv,expected_digest):
        assert expected_digest==digest
        assert argv==['--archive',str(tmp_path/'pr11-executor.oci.tar')]
        calls.append('import')
    monkeypatch.setattr(module.importer,'main',import_image)
    def stage(image):
        assert image=='docker.io/library/pr11-executor@'+digest
        calls.append('stage')
    monkeypatch.setattr(module.stage,'main',stage)
    def check(image):
        assert image=='docker.io/library/pr11-executor@'+digest
        calls.append('probe')
        (tmp_path/'pr11-pod-preflight.json').write_text(json.dumps({'passed':probe_passed}))
    monkeypatch.setattr(module.check,'main',check)
    # main changes cwd; pytest must restore it even after an exception.
    monkeypatch.chdir(tmp_path)
    if mismatch:
        with pytest.raises(AssertionError):module.main()
        assert calls==['locked','build']
    else:
        if probe_passed:module.main()
        else:
            with pytest.raises(SystemExit):module.main()
        assert calls==['locked','build','import','stage','probe','locked']
        report=json.loads((tmp_path/'pr11-runtime-refresh.json').read_text())
        assert report['bootstrap_lock']=='Deny' and report['executor_replicas']==0
        assert report['pod_check']['passed']==probe_passed
