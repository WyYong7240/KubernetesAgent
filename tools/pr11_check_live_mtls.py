"""Start the isolated executor under bootstrap Deny, probe mTLS, then stop it.

Requires --cert-dir with dedicated acceptance CA/client and untrusted-client pair.
Requests deliberately fail parsing, before accessing any execution ledger.
"""
import argparse
import http.client
import json
from pathlib import Path
import socket
import ssl
import subprocess
import time
from pr11_check_live_admission import call, get, stopped, NS, TARGET, LOCK


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cert-dir', type=Path, required=True)
    parser.add_argument('--image', required=True, help='Expected staged manifest reference')
    args = parser.parse_args()
    directory = args.cert_dir
    stopped()
    before = get('deployment', TARGET, NS)
    assert before['spec']['replicas'] == 4
    assert get('validatingadmissionpolicybinding', LOCK)['spec']['validationActions'] == ['Deny']
    image = get('deployment', 'pr10-executor', NS)['spec']['template']['spec']['containers'][0]['image']
    assert image == args.image and image.startswith('docker.io/library/pr11-executor@sha256:')
    rows = []
    forward = None
    port = 19445
    with socket.socket() as s:
        s.bind(('127.0.0.1', port))  # refuse to reuse a pre-existing listener

    def context(pair=None, trust=True):
        ctx = ssl.create_default_context(cafile=str(directory/'ca.crt') if trust else None)
        # TLS 1.2 gives an explicit handshake alert for missing client certificates.
        ctx.minimum_version = ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        if pair:
            ctx.load_cert_chain(str(directory/(pair+'.crt')), str(directory/(pair+'.key')))
        return ctx

    def request(ctx, path, body):
        nonlocal forward
        # containerd closes kubectl's forwarding session after a TLS rejection
        # resets a stream. Use a fresh tunnel per probe, including negative cases.
        forward_log = open('pr11-port-forward.log', 'w+')
        forward = subprocess.Popen(['kubectl', '--request-timeout=15s', 'port-forward', '-n', NS,
            'deployment/pr10-executor', f'{port}:9445', '--address=127.0.0.1'],
            stdout=forward_log, stderr=forward_log)
        conn = http.client.HTTPSConnection('127.0.0.1', port, context=ctx, timeout=10)
        try:
            for _ in range(50):
                forward_log.seek(0)
                output = forward_log.read(2048)
                if 'Forwarding from 127.0.0.1:' in output:
                    break
                if forward.poll() is not None:
                    raise RuntimeError('port_forward_failed: '+output)
                time.sleep(.1)
            else:
                raise RuntimeError('port_forward_not_ready')
            conn.request('POST', path, body=json.dumps(body), headers={'Content-Type':'application/json'})
            response = conn.getresponse()
            data = json.loads(response.read(1024))
            return response.status, data
        finally:
            conn.close()
            forward.terminate()
            forward.wait(timeout=10)
            forward_log.close()
            forward = None

    try:
        assert call('scale', 'deployment/pr10-executor', '-n', NS, '--replicas=1', '--current-replicas=0').returncode == 0
        assert call('rollout', 'status', 'deployment/pr10-executor', '-n', NS, '--timeout=60s').returncode == 0
        for name, ctx, reasons in [
            ('no_client_certificate', context(), {'SSLV3_ALERT_HANDSHAKE_FAILURE', 'TLSV13_ALERT_CERTIFICATE_REQUIRED'}),
            ('untrusted_client', context('untrusted'), {'TLSV1_ALERT_UNKNOWN_CA', 'SSLV3_ALERT_BAD_CERTIFICATE', 'SSLV3_ALERT_HANDSHAKE_FAILURE'}),
            ('untrusted_server', context('client', trust=False), {'CERTIFICATE_VERIFY_FAILED'}),
        ]:
            reason = None
            try:
                request(ctx, '/v1/execute', {})
            except ssl.SSLError as error:
                reason = error.reason
            rows.append({'case': name, 'tls_error': reason, 'passed': reason in reasons})
        for path in ['/v1/execute', '/v1/verify']:
            status, body = request(context('client'), path, {'command':'must-be-rejected'})
            rows.append({'case': 'authenticated_parse_rejection'+path, 'http_status': status,
                         'passed': status == 400 and body == {'accepted':False}})
    finally:
        if forward is not None:
            forward.terminate()
            forward.wait(timeout=10)
        assert call('scale', 'deployment/pr10-executor', '-n', NS, '--replicas=0').returncode == 0, 'STOP EXECUTOR FAILED'
        for _ in range(40):
            try:
                stopped()
                break
            except AssertionError:
                time.sleep(.5)
        stopped()
    after = get('deployment', TARGET, NS)
    unchanged = before['spec'] == after['spec'] and before['metadata']['uid'] == after['metadata']['uid']
    lock = get('validatingadmissionpolicybinding', LOCK)['spec']['validationActions']
    report = {'passed': unchanged and lock == ['Deny'] and all(r['passed'] for r in rows),
              'image': image, 'cases': rows, 'target_spec_unchanged': unchanged,
              'executor_replicas':0, 'bootstrap_lock':lock, 'target_writes':0,
              'worker_delivery_verified':False, 'note':'TLS gate only; localhost port-forward bypasses worker network path.'}
    Path('pr11-live-mtls.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    if not report['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
