"""Local operator harness for the prepared PR11 session, with bounded SSH tunnel.

Password is read from stdin or getpass, never persisted. Only the exact isolated
Deployment is exercised; cleanup restores bootstrap Deny and executor replicas=0.
"""
import argparse
import getpass
import json
from pathlib import Path
import re
import select
import shlex
import socketserver
import subprocess
import sys
import threading
import time
import os
import paramiko

NS = 'k8sagentsystem'
LOCK = 'pr10-executor-bootstrap-lock'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user', required=True)
    parser.add_argument('--password-stdin', action='store_true')
    parser.add_argument('--image', required=True)
    args = parser.parse_args()
    assert re.fullmatch(r'docker.io/library/pr11-executor@sha256:[a-f0-9]{64}', args.image)
    password = sys.stdin.readline().strip() if args.password_stdin else getpass.getpass('SSH password: ')
    ssh = paramiko.SSHClient()
    ssh.load_system_host_keys()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect('192.168.3.221', username=args.user, password=password, timeout=15,
                allow_agent=False, look_for_keys=False)

    def remote(command, document=None):
        i, o, e = ssh.exec_command("sudo -S -p '' sh -c "+shlex.quote(command), timeout=100)
        i.write(password+'\n')
        if document is not None:
            i.write(json.dumps(document))
        i.flush()
        i.channel.shutdown_write()
        out, err = o.read().decode(), e.read().decode(errors='replace')
        if o.channel.recv_exit_status() != 0:
            raise RuntimeError('Remote operation failed: '+err[:800])
        return out

    def get(kind, name, namespace=None):
        return json.loads(remote('kubectl --request-timeout=15s get '+kind+' '+name+
            (' -n '+namespace if namespace else '')+' -o json'))

    before = get('deployment', 'pr10-test-web', NS)
    assert before['metadata']['uid'] == '907688c9-33fb-4563-9a7b-a66c2948261a' and before['spec']['replicas'] == 4
    dep = get('deployment', 'pr10-executor', NS)
    assert dep['spec']['replicas'] == 0
    assert dep['spec']['template']['spec']['containers'][0]['image'] == args.image
    lock = get('validatingadmissionpolicybinding', LOCK)
    assert lock['spec']['validationActions'] == ['Deny'] and lock['spec']['policyName'] == LOCK
    restore = {k:lock[k] for k in ['apiVersion','kind','spec']}
    restore['metadata'] = {'name':LOCK}
    server = None
    channel = None
    pid = None
    code = None
    cleanup = {'image':args.image, 'test_returncode':None}
    try:
        remote('kubectl scale deployment/pr10-executor -n '+NS+' --replicas=1 --current-replicas=0')
        remote('kubectl rollout status deployment/pr10-executor -n '+NS+' --timeout=60s')
        forward = "echo PR11_FORWARD_PID=$$; exec kubectl port-forward -n "+NS+" deployment/pr10-executor 19445:9445 --address=127.0.0.1"
        i, o, e = ssh.exec_command("sudo -S -p '' sh -c "+shlex.quote(forward), timeout=20)
        i.write(password+'\n'); i.flush()
        channel = o.channel
        while True:
            line = o.readline()
            if line.startswith('PR11_FORWARD_PID='):
                pid = int(line.split('=')[1])
            if line.startswith('Forwarding from '):
                break
            if not line:
                raise RuntimeError('Remote forwarding failed')

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                tunnel = ssh.get_transport().open_channel('direct-tcpip',
                    ('127.0.0.1',19445), self.client_address, timeout=10)
                try:
                    while True:
                        ready, _, _ = select.select([self.request,tunnel],[],[],30)
                        if self.request in ready:
                            data = self.request.recv(65536)
                            if not data:break
                            tunnel.sendall(data)
                        if tunnel in ready:
                            data = tunnel.recv(65536)
                            if not data:break
                            self.request.sendall(data)
                finally:
                    tunnel.close()

        class ForwardServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True
        server = ForwardServer(('127.0.0.1',19445), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        # The actual execution checks the permanent guards independently.
        remote('kubectl delete validatingadmissionpolicybinding '+LOCK+' --wait=true')
        time.sleep(2)
        env = dict(os.environ, PR11_LIVE_EXECUTION='1')
        with open('dist/pr11-live-normal-20261103.log','w',encoding='utf-8') as log:
            child = subprocess.Popen([sys.executable,'-m','pytest','tests/test_pr11_live_execution.py','-q','-s',
                '--tb=short'],env=env,stdout=log,stderr=subprocess.STDOUT)
            started = time.monotonic()
            try:
                while child.poll() is None:
                    if time.monotonic()-started > 1100:
                        raise TimeoutError('Acceptance process deadline')
                    time.sleep(2)
                code = child.returncode
                print('PR11 live test return code:',code,flush=True)
            finally:
                if child.poll() is None:
                    child.terminate();child.wait(timeout=15)
    finally:
        # Restore the lock before stopping the executor; preserve the database ledger.
        try:
            try:
                remote('kubectl apply --server-side --field-manager=pr11-acceptance -f -',restore)
            finally:
                remote('kubectl scale deployment/pr10-executor -n '+NS+' --replicas=0')
            if pid:
                remote('if [ "$(ps -p '+str(pid)+' -o comm=)" = kubectl ]; then kill -TERM '+str(pid)+'; fi')
            if channel is not None:
                channel.close()
            if server is not None:
                server.shutdown();server.server_close()
            current = get('deployment','pr10-test-web',NS)
            # Explicit operator cleanup after a proven RESOLVED result, not compensation.
            if code == 0:
                expected = dict(before['spec'], replicas=5)
                assert current['metadata']['uid'] == before['metadata']['uid'] and current['spec'] == expected
                patch = [{'op':'test','path':'/metadata/uid','value':current['metadata']['uid']},
                         {'op':'test','path':'/metadata/resourceVersion','value':current['metadata']['resourceVersion']},
                         {'op':'test','path':'/spec','value':expected},
                         {'op':'replace','path':'/spec/replicas','value':4}]
                remote('kubectl patch deployment pr10-test-web -n '+NS+' --type=json -p '+shlex.quote(json.dumps(patch)))
                remote('kubectl rollout status deployment/pr10-test-web -n '+NS+' --timeout=60s')
                cleanup['operator_restored_replicas'] = 4
            cleanup.update(test_returncode=code, bootstrap_lock=get('validatingadmissionpolicybinding',LOCK)['spec']['validationActions'],
                executor_replicas=get('deployment','pr10-executor',NS)['spec']['replicas'],
                target_replicas=get('deployment','pr10-test-web',NS)['spec']['replicas'])
            Path('dist/pr11-live-normal-cleanup-20261103.json').write_text(json.dumps(cleanup,indent=2))
            print(json.dumps(cleanup),flush=True)
        finally:
            ssh.close()
    raise SystemExit(code if code is not None else 1)


if __name__ == '__main__':
    main()
