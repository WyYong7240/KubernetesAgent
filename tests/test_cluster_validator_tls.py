"""Loopback HTTPS tests with real certificate verification and Secret-like rotation."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import http.client
import importlib.util
from pathlib import Path
import shutil
import ssl
import subprocess
import threading
import time

import pytest

from server.pr8_validator.kube import KubeClient, Rejected
from server.pr8_validator.service import Handler, Server
from test_cluster_validator import fixture, service, token

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def pki(tmp_path):
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("openssl is required for real TLS regression")
    config = tmp_path / "openssl.cnf"
    config.write_text("[req]\ndistinguished_name=dn\n[dn]\n[ca_ext]\n"
                      "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n")
    result = subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256",
                             "-days", "2", "-keyout", str(tmp_path / "ca.key"),
                             "-out", str(tmp_path / "ca.crt"), "-subj", "/CN=Loopback Test CA",
                             "-config", str(config), "-extensions", "ca_ext"], capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    spec = importlib.util.spec_from_file_location("validator_pki", ROOT / "deploy/pr8-validator/pki.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # req needs an explicit config on some Windows OpenSSL installations.
    original = module.command
    def command(argv, **kwargs):
        if argv[:2] == ["openssl", "req"]:
            argv = [*argv, "-config", str(config)]
        return original(argv, **kwargs)
    module.command = command
    module.issue(tmp_path, "server")
    module.issue(tmp_path, "client")
    return tmp_path, module


def context(directory, client=True):
    ctx = ssl.create_default_context(cafile=str(directory / "ca.crt"))
    if client:
        ctx.load_cert_chain(str(directory / "client.crt"), str(directory / "client.key"))
    return ctx


def test_real_mtls_gate_bound_report_and_server_leaf_hot_reload(tmp_path, pki, capsys):
    directory, issuer = pki
    server = Server(("127.0.0.1", 0), Handler)
    ready = threading.Event()
    def serve():
        validator = service(tmp_path)  # SQLite owner thread is also the serial request thread.
        validator.config.update(tls_cert=str(directory / "server.crt"), tls_key=str(directory / "server.key"),
                                client_ca=str(directory / "ca.crt"))
        server.validator = validator
        ready.set()
        try:
            server.serve_forever(poll_interval=.05)
        finally:
            validator.db.close()
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    assert ready.wait(5)
    port = server.server_address[1]
    def post(ctx, data):
        connection = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=5)
        try:
            connection.connect()
            certificate = connection.sock.getpeercert(binary_form=True)
            import json
            connection.request("POST", "/v1/dry-run/validate", body=json.dumps(data).encode(),
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            return certificate, response.status, json.loads(response.read())
        finally:
            connection.close()
    try:
        with pytest.raises((ssl.SSLError, ConnectionError, http.client.HTTPException)):
            post(context(directory, client=False), {})
        first_cert, status, result = post(context(directory), fixture())
        assert status == 200 and result["outcome"] == "passed"
        assert post(context(directory), {})[1] == 400
        issuer.issue(directory, "server")  # Emulate a new complete projected Secret generation.
        second_cert, status, result = post(context(directory), {})
        assert status == 400
        assert first_cert != second_cert
        spec = importlib.util.spec_from_file_location("validator_host_tls_probe", ROOT / "deploy/pr8-validator/https-smoke.py")
        probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(probe)
        assert probe.post(port, context(directory), {}, 400, host="localhost") == {"error": "request_rejected"}
        probe.check_client_certificate_required(port, directory, host="localhost")
        endpoint_spec = importlib.util.spec_from_file_location("validator_endpoint_probe", ROOT / "deploy/pr8-validator/endpoint-smoke.py")
        endpoint = importlib.util.module_from_spec(endpoint_spec)
        endpoint_spec.loader.exec_module(endpoint)
        endpoint.run("localhost", port, directory)
        authenticated_output = capsys.readouterr().out
        assert "VALIDATOR_LAN_AUTHENTICATED_ACCESS_PASSED" in authenticated_output
        assert "VALIDATOR_LAN_TLS_SMOKE_ALL_PASSED" not in authenticated_output
        endpoint.run("localhost", port, directory, check_no_client=True)
        assert "VALIDATOR_LAN_TLS_SMOKE_ALL_PASSED" in capsys.readouterr().out
        assert post(context(directory), {})[1] == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_real_api_https_reads_rotated_bearer_from_file_and_verifies_ca(tmp_path, pki):
    directory, _ = pki
    credentials = tmp_path / "token"
    credentials.write_text(token(nonce="first"))
    headers = []
    class APIHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            headers.append(self.headers["Authorization"])
            data = b'{"metadata":{"name":"k8sagentsystem"}}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)
    server = HTTPServer(("127.0.0.1", 0), APIHandler)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(str(directory / "server.crt"), str(directory / "server.key"))
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
    thread.start()
    client = KubeClient(endpoint=f"https://127.0.0.1:{server.server_address[1]}",
                        ca_file=str(directory / "ca.crt"), token_file=str(credentials))
    try:
        assert client.get("/api/v1/namespaces/k8sagentsystem", deadline=time.monotonic() + 10)["metadata"]["name"] == "k8sagentsystem"
        credentials.write_text(token(nonce="rotated"))
        client.get("/api/v1/namespaces/k8sagentsystem", deadline=time.monotonic() + 10)
        assert headers[0] != headers[1]
        client.ca_file = str(directory / "client.crt")  # A leaf is not a trusted API CA.
        with pytest.raises(Rejected, match="api_transport_unavailable"):
            client.get("/api/v1/namespaces/k8sagentsystem", deadline=time.monotonic() + 10)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
