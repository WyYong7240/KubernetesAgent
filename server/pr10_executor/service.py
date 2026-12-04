"""Single-request mTLS server; only execution ID/fence are accepted over the wire."""
import argparse
import asyncio
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
import signal
from pathlib import Path
import ssl
import time
import threading
import yaml
from uuid import UUID
from sqlalchemy.pool import NullPool
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.execution.config import ExecutionSettings
from app.execution.executor import ControlledExecutor
from app.operations.policy import parse_policy
from app.security.database import validate_runtime_database
from server.pr8_validator.kube import KubeClient, json_object


def parse_request(raw):
    if len(raw) > 1024:
        raise ValueError("request_limit")
    value = json_object(raw)
    if set(value) != {"execution_id","lease_token"}:
        raise ValueError("execution_id_and_fence_only")
    return UUID(value["execution_id"]), UUID(value["lease_token"])


class Server(HTTPServer):
    allow_reuse_address = True
    request_queue_size = 8

    def get_request(self):
        sock, addr = super().get_request()
        try:
            context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=self.config["client_ca"])
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_cert_chain(self.config["tls_cert"],self.config["tls_key"])
            sock.settimeout(10)
            return context.wrap_socket(sock,server_side=True),addr
        except Exception:
            sock.close()
            raise OSError("executor_tls_unavailable") from None

    def handle_error(self, request, client_address):
        print("EXECUTOR_CONNECTION_FAILED",flush=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_POST(self):
        status = 400
        try:
            if (self.path not in {"/v1/execute","/v1/verify"} or self.headers.get("Transfer-Encoding")
                or len(self.headers.get_all("Content-Length",[])) != 1
                or self.headers.get("Content-Type") != "application/json"):
                raise ValueError()
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 1024:
                raise ValueError()
            raw = bytearray()
            until = time.monotonic() + 10
            while len(raw) < size:
                remaining = until - time.monotonic()
                if remaining <= 0:
                    raise ValueError("request_timeout")
                self.connection.settimeout(remaining)
                block = self.rfile.read1(size-len(raw))
                if not block:
                    raise ValueError("request_incomplete")
                raw.extend(block)
            execution_id, token = parse_request(raw)
            asyncio.run(self.execute(execution_id,token))
            status = 200
        except (ValueError,KeyError,TypeError,OSError):
            pass
        except Exception:
            status = 503
        data = json.dumps({"accepted":status == 200}).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Connection","close")
        self.end_headers()
        self.wfile.write(data)

    async def execute(self, execution_id, token):
        c = self.server.config
        # Separate projected database secret. No credential supplied by a caller or model.
        url = Path(c["database_url_file"]).read_text().strip()
        if not url.startswith("postgresql+asyncpg://"):
            raise ValueError("PostgreSQL runtime URL required")
        schema = c.get("database_schema")
        if schema is not None and not re.fullmatch(r"[a-z][a-z0-9_]{0,62}",schema):
            raise ValueError("database_schema_invalid")
        engine = create_async_engine(url,poolclass=NullPool,
            connect_args={"server_settings":{"search_path":schema}} if schema else {})
        try:
            await validate_runtime_database(engine)
            settings = ExecutionSettings.from_environment()
            api = KubeClient(endpoint=c["api_server"],ca_file=c["api_ca"],token_file=c["token_file"],execution=True)
            policy = lambda: parse_policy(Path(c["policy_file"]).read_text(encoding="utf-8"))
            guards = []
            for filename in ("20-scope.yaml","25-deployment-fields.yaml"):
                guards.extend(yaml.safe_load_all((Path(c["guard_directory"]) / filename).read_text(encoding="utf-8")))
            if {(d["kind"],d["metadata"]["name"]) for d in guards} != {
                (kind,name) for kind in ("ValidatingAdmissionPolicy","ValidatingAdmissionPolicyBinding")
                for name in ("pr10-executor-scope","pr10-executor-deployment-fields")}:
                raise ValueError("executor_guards_invalid")
            executor = ControlledExecutor(async_sessionmaker(engine,expire_on_commit=False),api,policy,settings,guards=guards)
            if self.path=="/v1/verify":
                from app.verification.processor import VerificationProcessor
                async with asyncio.timeout(65):
                    await VerificationProcessor(async_sessionmaker(engine,expire_on_commit=False),api,policy,settings,guards=guards).verify(execution_id,token)
            else:
                await executor.execute(execution_id,token)
        finally:
            await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",required=True)
    parser.add_argument("--port",type=int,default=9445)
    args = parser.parse_args()
    config = json_object(Path(args.config).read_bytes())
    required = {"api_server","api_ca","token_file","policy_file","database_url_file","client_ca","tls_cert","tls_key","guard_directory"}
    if set(config) - {"database_schema"} != required or any(not Path(config[k]).is_absolute() for k in required - {"api_server"}):
        raise ValueError("operator_config_invalid")
    settings = ExecutionSettings.from_environment()
    if not settings.enabled:
        raise ValueError("isolated_execution_disabled")
    server = Server(("0.0.0.0",args.port),Handler)
    server.config = config
    # PID 1 must handle Kubernetes SIGTERM. Drain the bounded current request,
    # then stop accepting work; shutdown cannot run on serve_forever's thread.
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown,daemon=True).start())
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
