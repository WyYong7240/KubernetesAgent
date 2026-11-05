"""Exact-target SSH operator utilities for opt-in live acceptance only."""
import copy
import json
from pathlib import Path
import select
import shlex
import socketserver
import threading
import time
import paramiko

NS = 'k8sagentsystem'
LOCK = 'pr10-executor-bootstrap-lock'
TARGET_UID = '907688c9-33fb-4563-9a7b-a66c2948261a'
ROOT = Path(__file__).resolve().parents[1]


class Operator:
    def __init__(self, user, password):
        self.password = password
        self.user = user
        self.connection_lock = threading.Lock()
        self.connect()

    def connect(self):
        self.ssh = paramiko.SSHClient()
        self.ssh.load_system_host_keys()
        self.ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.ssh.connect('192.168.3.221', username=self.user, password=self.password,
                         timeout=15, allow_agent=False, look_for_keys=False)
        self.ssh.get_transport().set_keepalive(20)

    def connection(self):
        with self.connection_lock:
            transport = self.ssh.get_transport()
            if transport is None or not transport.is_active():
                self.ssh.close()
                self.connect()
            return self.ssh

    def remote(self, command, document=None, timeout=100):
        # Reconnect before sending; never replay an operation after an uncertain send.
        i, o, e = self.connection().exec_command("sudo -S -p '' sh -c "+shlex.quote(command), timeout=timeout)
        i.write(self.password+'\n')
        if document is not None:
            i.write(json.dumps(document))
        i.flush(); i.channel.shutdown_write()
        out, err = o.read().decode(), e.read().decode(errors='replace')
        if o.channel.recv_exit_status():
            # Secret-bearing API errors must never escape into evidence/logs.
            raise RuntimeError('Remote operator operation failed; details suppressed')
        return out

    def get(self, kind, name, namespace=NS):
        return json.loads(self.remote('kubectl --request-timeout=15s get '+kind+' '+name+
                                     (' -n '+namespace if namespace else '')+' -o json'))

    def apply(self, doc, *, force=False):
        clean = {k:copy.deepcopy(doc[k]) for k in ('apiVersion','kind','metadata','spec','data','type') if k in doc}
        clean['metadata'] = {k:v for k,v in clean['metadata'].items() if k in ('name','namespace','labels')}
        return self.remote('kubectl apply --server-side --field-manager=pr11-acceptance '+
                           ('--force-conflicts ' if force else '')+'-f -', clean)

    def patch(self, kind, name, patch):
        return self.remote('kubectl patch '+kind+' '+name+' -n '+NS+' --type=json -p '+shlex.quote(json.dumps(patch)))

    def locked(self):
        assert self.get('deployment','pr10-executor')['spec']['replicas'] == 0
        assert self.get('validatingadmissionpolicybinding',LOCK,None)['spec']['validationActions'] == ['Deny']

    def target(self):
        doc = self.get('deployment','pr10-test-web')
        assert doc['metadata']['uid'] == TARGET_UID
        return doc

    def target_spec(self, spec):
        current = self.target()
        self.patch('deployment','pr10-test-web',[
            {'op':'test','path':'/metadata/uid','value':TARGET_UID},
            {'op':'test','path':'/metadata/resourceVersion','value':current['metadata']['resourceVersion']},
            {'op':'test','path':'/spec','value':current['spec']},
            {'op':'replace','path':'/spec','value':spec}])
        self.remote('kubectl rollout status deployment/pr10-test-web -n '+NS+' --timeout=90s')

    def fault(self, mode):
        assert mode in {'normal','bad_http','low_traffic','stale','missing'}
        cm = self.get('configmap','pr11-health-probe')
        cm['data']['fault.json'] = json.dumps({'mode':mode})
        self.apply(cm,force=True)
        until = time.monotonic()+150
        command = 'kubectl exec -n '+NS+' deployment/pr11-health-probe -- python -c '+shlex.quote(
            "import json;print(json.load(open('/app/fault.json'))['mode'])")
        while time.monotonic() < until:
            if self.remote(command).strip() == mode:
                return
            time.sleep(3)
        raise TimeoutError('Probe ConfigMap projection deadline')

    def install_probe_controls(self):
        cm = self.get('configmap','pr11-health-probe')
        original = copy.deepcopy(cm)
        source = (ROOT/'deploy/pr11-metrics/probe.py').read_text()
        source = source.replace('import http.server', 'import http.server\nimport json\nfrom pathlib import Path')
        source = source.replace('    while True:\n        start =',
            "    while True:\n        mode = json.loads(Path('/app/fault.json').read_text())['mode']\n"
            "        if mode == 'stale':\n            time.sleep(.5)\n            continue\n        start =")
        source = source.replace('opener.open(TARGET, timeout=3)',
            "opener.open(TARGET + ('__pr11_acceptance_missing__' if mode == 'bad_http' else ''), timeout=3)")
        source = source.replace('        time.sleep(.5)\n\n\nclass Handler',
            "        time.sleep(10 if mode == 'low_traffic' else .5)\n\n\nclass Handler")
        source = source.replace('    def do_GET(self):\n',
            "    def do_GET(self):\n        if json.loads(Path('/app/fault.json').read_text())['mode'] == 'missing':\n"
            "            self.send_error(503)\n            return\n")
        compile(source, 'acceptance-probe.py', 'exec')
        assert '__pr11_acceptance_missing__' in source and "time.sleep(10 if" in source
        cm['data'].update({'probe.py':source,'fault.json':json.dumps({'mode':'normal'})})
        self.apply(cm,force=True)
        self.remote('kubectl rollout restart deployment/pr11-health-probe -n '+NS)
        self.remote('kubectl rollout status deployment/pr11-health-probe -n '+NS+' --timeout=120s',timeout=130)
        return original

    def start_forward(self, *, local=True):
        command = 'echo PR11_FORWARD_PID=$$; exec kubectl port-forward -n '+NS+' deployment/pr10-executor 19445:9445 --address=127.0.0.1'
        i,o,e = self.ssh.exec_command("sudo -S -p '' sh -c "+shlex.quote(command), timeout=30)
        i.write(self.password+'\n'); i.flush()
        self.forward_channel = o.channel
        while True:
            line = o.readline()
            if line.startswith('PR11_FORWARD_PID='):
                self.forward_pid = int(line.split('=')[1])
                if hasattr(self,'forward_state'):
                    self.forward_state.write_text(json.dumps({'remote_pid':self.forward_pid}))
            if line.startswith('Forwarding from '):
                break
            if not line:
                raise RuntimeError('Port forward failed')
        if not local:
            return
        operator = self
        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                tunnel = operator.connection().get_transport().open_channel('direct-tcpip',('127.0.0.1',19445),self.client_address,timeout=10)
                try:
                    while True:
                        ready,_,_ = select.select([self.request,tunnel],[],[],30)
                        if self.request in ready:
                            data = self.request.recv(65536)
                            if not data: break
                            tunnel.sendall(data)
                        if tunnel in ready:
                            data = tunnel.recv(65536)
                            if not data: break
                            self.request.sendall(data)
                finally:
                    tunnel.close()
        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True
        self.forward_server = Server(('127.0.0.1',19445),Handler)
        threading.Thread(target=self.forward_server.serve_forever,daemon=True).start()

    def stop_forward(self):
        if hasattr(self,'forward_state') and self.forward_state.exists():
            self.forward_pid=int(json.loads(self.forward_state.read_text())['remote_pid'])
        if hasattr(self,'forward_pid'):
            self.remote('case "$(ps -p '+str(self.forward_pid)+' -o args=)" in '+
                '*"kubectl port-forward -n k8sagentsystem deployment/pr10-executor 19445:9445"*) kill -TERM '+str(self.forward_pid)+';; esac')
            del self.forward_pid
            if hasattr(self,'forward_state'):
                self.forward_state.unlink(missing_ok=True)
        if hasattr(self,'forward_channel'):
            self.forward_channel.close(); del self.forward_channel
        if hasattr(self,'forward_server'):
            self.forward_server.shutdown(); self.forward_server.server_close(); del self.forward_server

    def patch_audit(self, *, previous=False):
        logs = self.remote('kubectl logs -n '+NS+' deployment/pr10-executor --tail=2000'+(' --previous' if previous else ''))
        return [json.loads(line.split('PR11_PATCH_AUDIT ',1)[1]) for line in logs.splitlines() if 'PR11_PATCH_AUDIT ' in line]

    def close(self):
        self.ssh.close()
