"""Dedicated isolated HTTPS query bridge. Python stdlib + openssl; no cluster writes.

prepare creates a private test CA and IP-bound server leaf; serve stays foreground.
Only GET /api/v1/query is forwarded to the fixed existing Prometheus origin.
"""
import argparse
import http.server
import json
import os
from pathlib import Path
import ssl
import subprocess
import urllib.parse
import urllib.request

ROOT = Path.home() / '.k8sagent' / 'pr11-metrics-tls'


def prepare():
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    if any(ROOT.iterdir()):
        raise RuntimeError('Existing TLS directory retained; do not overwrite certificates')
    os.chmod(ROOT, 0o700)
    (ROOT / 'openssl.cnf').write_text('''[req]
distinguished_name=dn
[dn]
[ca]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign,cRLSign
[server]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=IP:192.168.3.221,IP:127.0.0.1,DNS:localhost
''')
    def cmd(*args):
        subprocess.run(['openssl', *args], cwd=ROOT, check=True, capture_output=True, timeout=30)
    # Restrict all generated keys from the moment they are created.
    old = os.umask(0o077)
    try:
        cmd('req','-x509','-newkey','rsa:3072','-nodes','-sha256','-days','30',
            '-keyout','ca.key','-out','ca.crt','-subj','/CN=PR11 Isolated Metrics CA',
            '-config','openssl.cnf','-extensions','ca')
        cmd('req','-new','-newkey','rsa:2048','-nodes','-keyout','server.key',
            '-out','server.csr','-subj','/CN=PR11 Isolated Metrics', '-config','openssl.cnf')
        cmd('x509','-req','-in','server.csr','-CA','ca.crt','-CAkey','ca.key',
            '-CAcreateserial','-out','server.crt','-days','14','-sha256',
            '-extfile','openssl.cnf','-extensions','server')
    finally:
        os.umask(old)
    print('Prepared dedicated test TLS. Public CA to return:', ROOT / 'ca.crt')
    print('Keep ca.key and server.key on this server. Do not upload the directory.')


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path != '/api/v1/query' or len(self.path) > 16384:
            self.send_error(404)
            return
        try:
            params = urllib.parse.parse_qs(parsed.query, strict_parsing=True)
            if not params.get('query') or set(params) - {'query', 'time', 'timeout'} or any(len(v) != 1 for v in params.values()):
                raise ValueError()
            params['timeout'] = ['5s']
            upstream = 'http://192.168.3.221:30090/api/v1/query?' + urllib.parse.urlencode({k:v[0] for k,v in params.items()})
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *args, **kwargs):
                    return None
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(upstream, timeout=7) as response:
                raw = response.read(65537)
                if response.status != 200 or len(raw) > 65536:
                    raise ValueError()
            json.loads(raw)
        except Exception:
            self.send_error(502, 'Metrics unavailable')
            return
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def serve():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(ROOT / 'server.crt', ROOT / 'server.key')
    class Server(http.server.HTTPServer):
        def get_request(self):
            sock, address = super().get_request()
            sock.settimeout(8)
            try:
                return context.wrap_socket(sock, server_side=True), address
            except Exception:
                sock.close()
                raise OSError('TLS unavailable') from None
    server = Server(('192.168.3.221', 9446), Handler)
    print('PR11 metrics HTTPS: https://192.168.3.221:9446 (foreground; Ctrl-C to stop)', flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['prepare', 'serve'])
    args = p.parse_args()
    prepare() if args.action == 'prepare' else serve()
