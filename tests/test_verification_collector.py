"""Bounded Prometheus parsing and deployment-owned configuration."""
from datetime import UTC,datetime
import httpx
import pytest
from app.verification.collector import HealthCollector
from app.verification.config import ServiceHealth
from test_cluster_validator import API
from test_cluster_validator_tls import pki


def configuration():
    return ServiceHealth(cluster="cluster",namespace="k8sagentsystem",target="api",
        prometheus_url="https://metrics.invalid",metric_window_seconds=60,
        queries={k:k for k in ("error_rate","requests","alert_firing","source_age_seconds")},
        conditions=({"metric":"error_rate","operator":"<=","threshold":.01,"window_seconds":60},))


@pytest.mark.parametrize("mode",["healthy","rounded_time","future","missing","ambiguous","stale","stale_source","nan","redirect","oversize"])
async def test_collector_rejects_unknown_and_untrusted_metric_results(monkeypatch,mode):
    async_client=httpx.AsyncClient
    def handler(request):
        query=request.url.params['query']
        if mode=='rounded_time':
            assert len(request.url.params['time'].split('.')[1])==3
        if mode=='redirect':return httpx.Response(302,headers={'location':'https://untrusted.invalid'})
        if mode=='oversize':return httpx.Response(200,content=b'x'*65537)
        now=float(request.url.params['time'])
        values={'error_rate':.001,'requests':100,'alert_firing':0,'source_age_seconds':5}
        value='NaN' if mode=='nan' else str(values[query])
        if mode=='stale_source' and query=='source_age_seconds':value='120'
        stamp=now-120 if mode=='stale' else now+120 if mode=='future' else round(now,3) if mode=='rounded_time' else now
        row={'metric':{},'value':[stamp,value]}
        rows=[] if mode=='missing' else [row,row] if mode=='ambiguous' else [row]
        return httpx.Response(200,json={'status':'success','data':{'resultType':'vector','result':rows}})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:async_client(transport=httpx.MockTransport(handler),**kw))
    collector=HealthCollector(API())
    if mode in {'healthy','rounded_time'}:
        sample=await collector.collect('/apis/apps/v1/namespaces/k8sagentsystem/deployments/api',configuration())
        assert sample.metrics['error_rate']==.001 and sample.requests==100 and sample.alert_firing is False
    else:
        with pytest.raises(ValueError):
            await collector.collect('/apis/apps/v1/namespaces/k8sagentsystem/deployments/api',configuration())


@pytest.mark.parametrize('changes',[{'prometheus_url':'http://metrics.invalid'},
    {'prometheus_ca_file':'relative/ca.crt'},
    {'prometheus_url':'https://user:pass@metrics.invalid'}, {'conditions':[]}, {'queries':{'error_rate':'up'}},
    {'metric_window_seconds':300}, {'timeout_seconds':300}])
def test_health_config_is_strict_and_has_explicit_business_rules(changes):
    with pytest.raises(ValueError):
        ServiceHealth.model_validate(configuration().model_dump(mode='json')|changes)


def test_dispatcher_preserves_linux_executor_ca_mount_in_serialized_contract():
    service = ServiceHealth.model_validate(configuration().model_dump(mode='json') |
        {'prometheus_ca_file': '/etc/pr11/metrics-ca.crt'})
    restored = ServiceHealth.model_validate_json(service.model_dump_json())
    assert restored.prometheus_ca_file == '/etc/pr11/metrics-ca.crt'


async def test_collector_rejects_missing_deployment_ca_before_any_metric_request(tmp_path):
    service = ServiceHealth.model_validate(configuration().model_dump(mode='json') |
        {'prometheus_ca_file': str(tmp_path / 'missing-ca.crt')})
    with pytest.raises(FileNotFoundError):
        await HealthCollector(API()).collect('/apis/apps/v1/namespaces/k8sagentsystem/deployments/api', service)


async def test_collector_verifies_real_https_with_deployment_ca(pki):
    import http.server
    import json
    import ssl
    import threading
    from urllib.parse import parse_qs, urlsplit
    directory, _ = pki
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            params = parse_qs(urlsplit(self.path).query)
            query = params['query'][0]
            value = {'error_rate': .001, 'requests': 100, 'alert_firing': 0, 'source_age_seconds': 5}[query]
            raw = json.dumps({'status':'success','data':{'resultType':'vector','result':[
                {'metric':{},'value':[float(params['time'][0]),str(value)]}]}}).encode()
            self.send_response(200)
            self.send_header('Content-Length',str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    server = http.server.HTTPServer(('127.0.0.1',0),Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(directory/'server.crt',directory/'server.key')
    server.socket = context.wrap_socket(server.socket,server_side=True)
    thread = threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    service = ServiceHealth.model_validate(configuration().model_dump(mode='json') | {
        'prometheus_url':f'https://127.0.0.1:{server.server_port}',
        'prometheus_ca_file':str(directory/'ca.crt')})
    try:
        result = await HealthCollector(API()).collect('/apis/apps/v1/namespaces/k8sagentsystem/deployments/api',service)
        assert result.requests == 100
        service = service.model_copy(update={'prometheus_ca_file':str(directory/'client.crt')})
        with pytest.raises((httpx.ConnectError, ssl.SSLCertVerificationError)) as rejected:
            await HealthCollector(API()).collect('/apis/apps/v1/namespaces/k8sagentsystem/deployments/api',service)
        assert 'CERTIFICATE_VERIFY_FAILED' in str(rejected.value)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
