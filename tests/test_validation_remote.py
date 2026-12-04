"""Real loopback mTLS wire tests; service fixtures are not real cluster acceptance."""
import asyncio
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import ssl
import threading
import time

import pytest

from app.validation.config import ValidationSettings
from app.validation.contracts import ValidationInput, SANDBOX_CHECKS, DRY_RUN_CHECKS
from app.validation.remote import HTTPSValidationAdapter, RemoteEndpoint, IDENTITIES, SANDBOX_IMAGE
from test_cluster_validator_tls import pki
from test_cluster_validator import fixture
from test_validation import validation_db, prepared, enqueue, stored, PassingAdapter
from app.validation.worker import ValidationWorker
from app.validation.service import start, withdraw, view
from app.db.models import ValidationRequest
from app.work_orders.service import WorkOrderService, WorkOrderStateError


@pytest.fixture
def wire(pki):
    directory, _ = pki
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            self.server.requests.append(request)
            stage = request['stage']
            _, capability, tool = IDENTITIES[stage]
            result = {k: request[k] for k in ('validation_id', 'attempt', 'stage')}
            result.update(binding_hash=request['binding']['binding_hash'], outcome='passed',
                capability_version=capability, tool_version=tool,
                checks={k: True for k in (SANDBOX_CHECKS if stage == 'sandbox' else DRY_RUN_CHECKS)})
            if stage == 'sandbox':
                result['image_digest'] = SANDBOX_IMAGE
                result['evidence'] = {'cleanup_confirmed': True}
            mode = self.server.mode
            if mode == 'binding': result['binding_hash'] = '0' * 64
            if mode == 'attempt': result['attempt'] += 1
            if mode == 'stage': result['stage'] = 'sandbox' if stage == 'dry_run' else 'dry_run'
            if mode == 'id': result['validation_id'] = '00000000-0000-0000-0000-000000000000'
            if mode == 'version': result['capability_version'] = 'unknown'
            if mode == 'tool': result['tool_version'] = 'unknown'
            if mode == 'image': result['image_digest'] = 'sha256:' + '1' * 64
            if mode == 'cleanup': result['evidence'] = {}
            if mode == 'missing': result['checks'] = {}
            if mode == 'bool': result['checks'][next(iter(result['checks']))] = 'true'
            if mode == 'failure': result.update(outcome='failed', error_code='target_changed', checks={})
            if mode == 'slow': time.sleep(.3)
            raw = json.dumps(result).encode()
            if mode == 'oversize': raw = b'x' * 65537
            if mode == 'duplicate': raw = raw[:-1] + b',"outcome":"passed"}'
            if mode == 'nan': raw = raw[:-1] + b',"evidence":{"n":NaN}}'
            status = 302 if mode == 'redirect' else 503 if mode == '503' else 200
            self.send_response(status)
            self.send_header('Content-Type', 'text/plain' if mode == 'type' else 'application/json')
            self.send_header('Location', 'https://untrusted.invalid/leak')
            if mode != 'oversize': self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except OSError:
                pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=str(directory / 'ca.crt'))
    context.load_cert_chain(str(directory / 'server.crt'), str(directory / 'server.key'))
    context.verify_mode = ssl.CERT_REQUIRED
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.mode, server.requests = 'ok', []
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
    thread.start()
    def adapter(stage='dry_run', timeout=5):
        return HTTPSValidationAdapter(RemoteEndpoint(stage,
            f'https://127.0.0.1:{server.server_address[1]}' + IDENTITIES[stage][0], directory), timeout_seconds=timeout)
    yield server, adapter
    server.shutdown()
    server.server_close()
    thread.join(5)


@pytest.mark.parametrize('stage', ['sandbox', 'dry_run'])
async def test_mtls_roundtrip_ignores_proxy_and_preserves_input(wire, stage, monkeypatch):
    server, adapter = wire
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:1')
    monkeypatch.setenv('ALL_PROXY', 'http://127.0.0.1:1')
    request = ValidationInput.model_validate({**fixture(), 'stage': stage})
    client = adapter(stage)
    assert (await client.validate(request)).outcome == 'passed'
    assert (await client.validate(request.model_copy(update={'attempt': 2}))).outcome == 'passed'
    assert server.requests[0]['binding'] == server.requests[1]['binding'] == request.binding
    assert server.requests[0]['validation_id'] == server.requests[1]['validation_id']


@pytest.mark.parametrize('mode', ['binding', 'attempt', 'stage', 'id', 'version', 'tool', 'missing',
    'bool', 'oversize', 'duplicate', 'nan', 'redirect', 'type', 'image', 'cleanup'])
async def test_invalid_wire_never_passes(wire, mode):
    server, adapter = wire
    server.mode = mode
    request = ValidationInput.model_validate({**fixture(), 'stage': 'sandbox'})
    result = await adapter('sandbox').validate(request)
    assert result.outcome == 'failed' and result.error_code == 'adapter_response_invalid'
    assert len(server.requests) == 1  # No redirect or implicit network retries.


async def test_timeout_and_service_unavailable_are_recoverable(wire):
    server, adapter = wire
    request = ValidationInput.model_validate(fixture())
    server.mode = '503'
    assert (await adapter().validate(request)).error_code == 'adapter_http_unavailable'
    server.mode = 'slow'
    assert (await adapter(timeout=.05).validate(request)).error_code == 'adapter_timeout'


async def test_missing_certificate_and_untrusted_ca_fail_closed(wire, tmp_path):
    _, adapter = wire
    tmp_path = tmp_path / 'missing-client'
    tmp_path.mkdir()
    client = adapter()
    client.endpoint = replace(client.endpoint, cert_dir=tmp_path)
    assert (await client.validate(ValidationInput.model_validate(fixture()))).error_code == 'adapter_tls_unavailable'
    original = adapter().endpoint.cert_dir
    # A client leaf is not the issuing CA; handshake must reject the server.
    import shutil
    for name in ('client.crt', 'client.key'):
        shutil.copyfile(original / name, tmp_path / name)
    shutil.copyfile(original / 'client.crt', tmp_path / 'ca.crt')
    assert (await client.validate(ValidationInput.model_validate(fixture()))).error_code == 'adapter_transport_unavailable'


async def test_expired_client_certificate_is_rejected(wire, pki):
    _, adapter = wire
    directory, issuer = pki
    # Re-sign the existing public leaf with its existing key and an expired validity.
    csr = directory / 'expired.csr'
    issuer.command(['openssl', 'x509', '-x509toreq', '-in', str(directory / 'client.crt'),
        '-signkey', str(directory / 'client.key'), '-out', str(csr)])
    # Use explicit dates with openssl ca, including on versions that reject negative -days.
    database = directory / 'expired-index.txt'
    database.touch()
    serial = directory / 'expired-serial'
    serial.write_text('03E7\n', encoding='ascii')
    config = directory / 'expired-ca.cnf'
    config.write_text(
        '[issuer]\n'
        f'database = "{database.as_posix()}"\n'
        f'serial = "{serial.as_posix()}"\n'
        'default_md = sha256\n'
        'policy = client_subject\n'
        '[client_subject]\n'
        'commonName = supplied\n'
        '[client_leaf]\n'
        'basicConstraints = critical,CA:FALSE\n'
        'keyUsage = critical,digitalSignature,keyEncipherment\n'
        'extendedKeyUsage = clientAuth\n',
        encoding='ascii',
    )
    issuer.command([
        'openssl', 'ca', '-batch', '-notext', '-config', str(config), '-name', 'issuer',
        '-cert', str(directory / 'ca.crt'), '-keyfile', str(directory / 'ca.key'),
        '-outdir', str(directory), '-extensions', 'client_leaf',
        '-startdate', '20000101000000Z', '-enddate', '20000102000000Z',
        '-in', str(csr), '-out', str(directory / 'client.crt'),
    ])
    assert (await adapter().validate(ValidationInput.model_validate(fixture()))).error_code == 'adapter_transport_unavailable'


async def test_cancelled_inflight_call_releases_serial_slot(wire):
    server, adapter = wire
    server.mode = 'slow'
    client = adapter()
    request = ValidationInput.model_validate(fixture())
    task = asyncio.create_task(client.validate(request))
    for _ in range(100):
        if server.requests: break
        await asyncio.sleep(.01)
    assert len(server.requests) == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    server.mode = 'ok'
    assert (await client.validate(request)).outcome == 'passed'


@pytest.mark.parametrize('url', ['http://host/v1/sandbox/validate', 'https://host/wrong',
    'https://user:pass@host/v1/sandbox/validate', 'https://host/v1/sandbox/validate?x=1',
    'https://host/v1/sandbox/validate#x', 'https://host:bad/v1/sandbox/validate'])
def test_operator_endpoint_rejects_unsafe_configuration(url, tmp_path):
    with pytest.raises(ValueError):
        RemoteEndpoint('sandbox', url, tmp_path)


def test_worker_config_is_explicit_and_validated(tmp_path):
    settings = ValidationSettings.from_environment({})
    worker = settings.worker(None)
    assert worker.timeout == 70 and worker.lease == 100
    assert worker.adapters['sandbox'].__class__.__name__ == 'UnavailableAdapter'
    values = {'VALIDATION_SANDBOX_URL': 'https://host/v1/sandbox/validate'}
    with pytest.raises(ValueError): ValidationSettings.from_environment(values)
    values['VALIDATION_SANDBOX_CERT_DIR'] = str(tmp_path)
    assert isinstance(ValidationSettings.from_environment(values).worker(None).adapters['sandbox'], HTTPSValidationAdapter)
    for key, value in [('VALIDATION_HTTP_TIMEOUT_SECONDS', 'nan'), ('VALIDATION_WORKER_TIMEOUT_SECONDS', '99'),
                       ('VALIDATION_LEASE_SECONDS', '60')]:
        with pytest.raises(ValueError): ValidationSettings.from_environment({**values, key: value})


async def test_api_worker_mtls_two_stage_and_remote_failure_resubmission(validation_db, prepared, wire):
    server, adapter = wire
    job = await enqueue(validation_db, prepared)
    worker = ValidationWorker(validation_db, sandbox=adapter('sandbox'), dry_run=adapter())
    assert await worker.run_once()
    assert (await stored(validation_db, job)).status == 'WAITING_DRY_RUN'
    from uuid import uuid4
    async with validation_db.begin() as session:
        order = await WorkOrderService(session)._get_work_order_for_update(prepared[0])
        row = await session.get(ValidationRequest, job)
        await start(session, order, row, key=uuid4(), revision=1, reason='dry-run')
    server.mode = 'failure'
    assert await worker.run_once()
    async with validation_db.begin() as session:
        order = await WorkOrderService(session)._get_work_order_for_update(prepared[0])
        row = await session.get(ValidationRequest, job)
        assert (await view(session, order.id))[0]['can_retry'] is False
        with pytest.raises(WorkOrderStateError, match='immutable'):
            await start(session, order, row, key=uuid4(), revision=1, reason='retry')
        await withdraw(session, order, row, revision=1, reason='new validation')
    new_job = await enqueue(validation_db, prepared, revision=2)
    assert new_job != job
    server.mode = 'ok'
    assert await worker.run_once()
    async with validation_db.begin() as session:
        order = await WorkOrderService(session)._get_work_order_for_update(prepared[0])
        row = await session.get(ValidationRequest, new_job)
        await start(session, order, row, key=uuid4(), revision=2, reason='dry-run')
    assert await worker.run_once()
    assert (await stored(validation_db, new_job)).status == 'PASSED'


async def test_transport_retry_preserves_remote_job_identity(validation_db, prepared, wire):
    from uuid import uuid4
    server, adapter = wire
    job = await enqueue(validation_db, prepared)
    worker = ValidationWorker(validation_db, sandbox=adapter('sandbox'))
    server.mode = '503'
    assert await worker.run_once()
    assert (await stored(validation_db, job)).status == 'BLOCKED'
    async with validation_db.begin() as session:
        order = await WorkOrderService(session)._get_work_order_for_update(prepared[0])
        row = await session.get(ValidationRequest, job)
        assert (await view(session, order.id))[0]['can_retry'] is True
        await start(session, order, row, key=uuid4(), revision=1, reason='recover transport')
    server.mode = 'ok'
    assert await worker.run_once()
    assert (await stored(validation_db, job)).status == 'WAITING_DRY_RUN'
    first, second = server.requests
    assert first['validation_id'] == second['validation_id'] == str(job)
    assert first['binding'] == second['binding']
    assert first['attempt'] == 1 and second['attempt'] == 2
