"""Runs inside a disposable executor-identity Pod; no Kubernetes mutations."""
import asyncio
import json
import os
import re
from pathlib import Path
import ssl
import time
from types import SimpleNamespace

STAGE='imports'


def import_diagnostics():
    import os
    import sys
    import importlib.util
    result={'uid':os.getuid(),'cwd':os.getcwd(),'paths':{},'modules':{}}
    for name in ['/opt/pr10','/opt/pr10/app','/opt/pr10/app/security',
                 '/opt/pr10/app/security/database.py','/opt/pr10/app/verification/collector.py']:
        try:
            stat=Path(name).stat()
            result['paths'][name]={'mode':oct(stat.st_mode & 0o777),'uid':stat.st_uid,
                                   'readable':os.access(name,os.R_OK),'searchable':os.access(name,os.X_OK)}
        except OSError as error:
            result['paths'][name]={'error':type(error).__name__}
    for name in ['app','app.security','app.security.database']:
        try:
            spec=importlib.util.find_spec(name)
            result['modules'][name]=None if spec is None else {'origin':spec.origin,
                'locations':list(spec.submodule_search_locations or [])}
        except Exception as error:
            result['modules'][name]={'error':type(error).__name__}
    return result


async def main():
    global STAGE
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from app.security.database import validate_runtime_database
    from app.execution.config import ExecutionSettings
    from app.verification.config import configured_service
    from app.verification.collector import HealthCollector
    from server.pr8_validator.kube import KubeClient
    STAGE='config'
    config=json.loads(Path('/etc/pr10/config.json').read_text())
    schema=config['database_schema']
    expected=os.environ['PR11_EXPECTED_SCHEMA']
    assert re.fullmatch(r'pr11_live_[a-f0-9]{32}',expected) and schema==expected
    STAGE='tls_files'
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(config['tls_cert'],config['tls_key'])
    context.load_verify_locations(config['client_ca'])
    STAGE='database_identity'
    url=Path(config['database_url_file']).read_text().strip()
    engine=create_async_engine(url,connect_args={'server_settings':{'search_path':schema}},
                               hide_parameters=True,echo=False)
    try:
        async with asyncio.timeout(35):
            await validate_runtime_database(engine)
            async with engine.connect() as c:
                assert await c.scalar(text('SELECT current_schema()'))==schema
                assert await c.scalar(text('SELECT count(*) FROM execution_runs'))==0
                assert await c.scalar(text('SELECT count(*) FROM verification_runs'))==0
    finally:
        await engine.dispose()
    STAGE='execution_settings'
    settings=ExecutionSettings.from_environment()
    assert settings.enabled and settings.namespaces==('k8sagentsystem',) and settings.targets==('pr10-test-web',)
    STAGE='health_policy'
    service=configured_service(SimpleNamespace(cluster=settings.cluster,namespace='k8sagentsystem',target_name='pr10-test-web'))
    assert service is not None
    STAGE='kubernetes_and_metrics'
    api=KubeClient(endpoint=config['api_server'],ca_file=config['api_ca'],token_file=config['token_file'],execution=True)
    # HealthCollector uses only api.get, never patch/dry-run/submit.
    observation=await HealthCollector(api).collect('/apis/apps/v1/namespaces/k8sagentsystem/deployments/pr10-test-web',service)
    assert observation.target_uid=='907688c9-33fb-4563-9a7b-a66c2948261a'
    assert observation.replicas==4
    assert observation.requests>=service.min_requests
    return {'schema':schema,'database_identity':'passed','tls_files':'readable and parseable',
            'kubernetes_get':'passed','https_health_collector':'passed',
            'requests_60s':observation.requests,'metrics':observation.metrics,
            'alert_firing':observation.alert_firing,'target_replicas':observation.replicas,
            'cluster_mutations':0,'database_mutations':0,
            'continuous_health_verified':False}


if __name__=='__main__':
    try:
        result=asyncio.run(main())
    except Exception as exc:
        codes={'metrics_unavailable','metrics_response_limit','metrics_missing_or_ambiguous',
               'metrics_invalid_or_stale','metrics_invalid','Unsafe runtime database role or missing PR7/PR8/PR9/PR10/PR11 migration; apply dedicated runtime grants'}
        code=str(exc) if str(exc) in codes else 'details_suppressed'
        result={'passed':False,'stage':STAGE,'failure_type':type(exc).__name__,'error_code':code}
        if STAGE=='imports':
            result['import_diagnostics']=import_diagnostics()
            if isinstance(exc,ModuleNotFoundError):result['missing_module']=exc.name
        print('PR11_PREFLIGHT_RESULT='+json.dumps(result),flush=True)
        raise SystemExit(1) from None
    print('PR11_PREFLIGHT_RESULT='+json.dumps({'passed':True,**result}),flush=True)
