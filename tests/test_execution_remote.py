"""Real loopback TLS and strict executor wire protocol; no real cluster writes."""
from dataclasses import replace
import http.client
import json
import ssl
import threading
from uuid import uuid4
import pytest
from app.execution.config import ExecutionSettings
from app.execution.remote import HTTPSExecutor
from server.pr10_executor.service import Server, Handler
from test_cluster_validator_tls import pki, context


@pytest.fixture
def endpoint(pki):
    directory,_=pki
    calls=[]
    class Recorder(Handler):
        async def execute(self,id,token):calls.append((id,token))
    server=Server(('127.0.0.1',0),Recorder)
    server.config={'client_ca':str(directory/'ca.crt'),'tls_cert':str(directory/'server.crt'),'tls_key':str(directory/'server.key')}
    thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.05},daemon=True)
    thread.start()
    try:yield directory,server.server_address[1],calls
    finally:server.shutdown();server.server_close();thread.join(5)


async def test_mtls_id_fence_and_no_client_denial(endpoint):
    directory,port,calls=endpoint
    config=ExecutionSettings(url=f'https://localhost:{port}/v1/execute',cert_dir=str(directory))
    adapter=HTTPSExecutor(config)
    id,token=uuid4(),uuid4()
    await adapter.execute(id,token)
    assert calls==[(id,token)]
    connection=http.client.HTTPSConnection('localhost',port,context=context(directory,client=False),timeout=3)
    try:
        with pytest.raises((ssl.SSLError,ConnectionError,http.client.HTTPException)):
            connection.request('POST','/v1/execute',body=b'{}',headers={'Content-Type':'application/json'})
            connection.getresponse().read()
    finally:connection.close()
    assert len(calls)==1
    connection=http.client.HTTPSConnection('localhost',port,context=context(directory),timeout=3)
    try:
        raw=json.dumps({'execution_id':str(id),'lease_token':str(token),'command':'delete'}).encode()
        connection.request('POST','/v1/execute',body=raw,headers={'Content-Type':'application/json'})
        response=connection.getresponse();assert response.status==400;response.read()
    finally:connection.close()
    assert len(calls)==1


async def test_verification_uses_same_mtls_id_and_fence_only(endpoint):
    directory,port,calls=endpoint
    adapter=HTTPSExecutor(ExecutionSettings(url=f'https://localhost:{port}/v1/execute',cert_dir=str(directory)))
    execution_id,token=uuid4(),uuid4()
    await adapter.verify(execution_id,token)
    assert calls==[(execution_id,token)]


@pytest.mark.parametrize('url',['http://localhost/v1/execute','https://localhost/other','https://name:password@localhost/v1/execute','https://localhost/v1/execute?target=other'])
def test_executor_rejects_unowned_routes(url,tmp_path):
    with pytest.raises(ValueError):HTTPSExecutor(ExecutionSettings(url=url,cert_dir=str(tmp_path)))
