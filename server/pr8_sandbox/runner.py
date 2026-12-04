"""Linux-only synchronous mTLS service; one job at a time, durable idempotency.

Run as a dedicated service with controlled access to the containerd socket.
No shell, caller-selected images, mounts, environment or runtime flags.
"""
import argparse
import hashlib
from http.server import HTTPServer, BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import selectors
import signal
import sqlite3
import ssl
import subprocess
import tempfile
import time
from uuid import UUID

MAX_BYTES = 65536
CAPABILITY = "pr8-sandbox-runner-1"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def parse_request(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate_key")
            value[key] = item
        return value
    r = json.loads(raw, object_pairs_hook=unique,
                   parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
    if set(r) != {"validation_id", "attempt", "stage", "binding"}:
        raise ValueError("request_keys")
    r["validation_id"] = str(UUID(r["validation_id"]))
    if type(r["attempt"]) is not int or not 1 <= r["attempt"] <= 10000 or r["stage"] != "sandbox":
        raise ValueError("stage_attempt")
    b = r["binding"]
    if not isinstance(b, dict) or not re.fullmatch(r"[0-9a-f]{64}", b.get("binding_hash", "")):
        raise ValueError("binding")
    if digest({k: v for k, v in b.items() if k != "binding_hash"}) != b["binding_hash"]:
        raise ValueError("binding_hash")
    return r


def bounded_process(argv, *, data=b"", seconds=20, limit=MAX_BYTES):
    """Bound CLI output/time independently of container lifetime; caller must reap container."""
    with tempfile.TemporaryFile() as source:
        source.write(data)
        source.seek(0)
        p = subprocess.Popen(argv, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             start_new_session=True, env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/var/empty"})
        result = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(p.stdout, selectors.EVENT_READ)
                until = time.monotonic() + seconds
                while selector.get_map():
                    if time.monotonic() >= until:
                        raise TimeoutError("cli_timeout")
                    for key, _ in selector.select(min(.2, max(0, until - time.monotonic()))):
                        block = os.read(key.fileobj.fileno(), 4096)
                        if not block:
                            selector.unregister(key.fileobj)
                        else:
                            result.extend(block)
                            if len(result) > limit:
                                raise ValueError("output_limit")
                code = p.wait(timeout=max(.1, until - time.monotonic()))
                return code, bytes(result)
        finally:
            # A lingering nerdctl wait must not block cleanup of the actual container.
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait(timeout=3)
            p.stdout.close()


class Runner:
    def __init__(self, config):
        self.config = config
        if not re.fullmatch(r"[a-zA-Z0-9./:_-]+@sha256:[0-9a-f]{64}", config["image"]):
            raise ValueError("Pin image by digest")
        self.ctl = ["/usr/local/bin/nerdctl", "--address", "/run/containerd/containerd.sock",
                    "--namespace", "pr8-sandbox"]
        self.db = sqlite3.connect(config["database"])
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, binding TEXT NOT NULL, "
                        "name TEXT NOT NULL, state TEXT NOT NULL, result TEXT)")
        self.db.commit()
        self.ready = True
        # Service restart never reruns an interrupted validation as though nothing happened.
        for ident, name in self.db.execute("SELECT id,name FROM jobs WHERE state='RUNNING'").fetchall():
            if not self.cleanup(name):
                raise RuntimeError("Unconfirmed cleanup; service startup denied")
            self.db.execute("UPDATE jobs SET state='INTERRUPTED' WHERE id=?", (ident,))
        self.db.commit()

    def runtime_image(self):
        """Verify containerd's manifest digest, then use a nerdctl-compatible local tag.

        Locally built Docker manifests may not resolve via nerdctl's RepoDigest lookup,
        even when ctr has the exact digest reference. Never trust a tag name alone.
        """
        ctr = ["/usr/local/bin/ctr", "--address", "/run/containerd/containerd.sock",
               "--namespace", "pr8-sandbox"]
        expected = self.config["image"].split("@", 1)[1]
        alias = "docker.io/library/pr8-offline-pinned:sha256-" + expected.split(":", 1)[1]

        def inventory():
            code, output = bounded_process(ctr + ["images", "list"], seconds=5)
            if code:
                raise RuntimeError("image_inventory_unavailable")
            result = {}
            for line in output.decode().splitlines():
                columns = line.split()
                if len(columns) >= 3 and re.fullmatch(r"sha256:[0-9a-f]{64}", columns[2]):
                    result[columns[0]] = columns[2]
            return result

        images = inventory()
        if images.get(self.config["image"]) != expected:
            raise RuntimeError("pinned_image_missing_or_mismatched")
        if alias not in images:
            code, _ = bounded_process(ctr + ["images", "tag", self.config["image"], alias], seconds=5)
            if code:
                raise RuntimeError("local_alias_creation_failed")
            images = inventory()
        if images.get(alias) != expected:
            raise RuntimeError("local_alias_digest_mismatch")
        return alias

    def cleanup(self, name):
        try:
            code, output = bounded_process(self.ctl + ["ps", "-a", "--format", "{{.Names}}"], seconds=5)
            if code:
                return False
            if name in output.decode().splitlines():
                code, output = bounded_process(self.ctl + ["inspect", "--format", "{{.Id}}", name], seconds=5)
                if code:
                    return False
                cid = output.decode().strip()
                code, _ = bounded_process(self.ctl + ["rm", "-f", name], seconds=8)
                if code:
                    return False
                code, tasks = bounded_process(["/usr/local/bin/ctr", "--address", "/run/containerd/containerd.sock",
                    "--namespace", "pr8-sandbox", "tasks", "list", "-q"], seconds=5)
                if code or cid in tasks.decode().splitlines():
                    return False
            code, output = bounded_process(self.ctl + ["ps", "-a", "--format", "{{.Names}}"], seconds=5)
            if code or name in output.decode().splitlines():
                return False
            # This namespace is exclusively reserved for this serial Runner. Even when --rm
            # already removed container metadata, require an empty runtime task list.
            code, tasks = bounded_process(["/usr/local/bin/ctr", "--address", "/run/containerd/containerd.sock",
                "--namespace", "pr8-sandbox", "tasks", "list", "-q"], seconds=5)
            return code == 0 and not tasks.strip()
        except Exception:
            return False

    def execute(self, r):
        if not self.ready:
            raise RuntimeError("cleanup_blocked")
        b = r["binding"]
        ident = r["validation_id"]
        if b.get("cluster") != self.config["cluster_id"] or b.get("command_spec", {}).get("namespace") not in self.config["namespaces"]:
            raise ValueError("scope_denied")
        old = self.db.execute("SELECT binding,state,result FROM jobs WHERE id=?", (ident,)).fetchone()
        if old:
            if old[0] != b["binding_hash"]:
                raise ValueError("idempotency_conflict")
            if old[1] == "DONE":
                return {**json.loads(old[2]), "attempt": r["attempt"]}
            return self.report(r, "unavailable", "previous_attempt_interrupted")
        image = self.runtime_image()
        name = "pr8-job-" + UUID(ident).hex
        self.db.execute("INSERT INTO jobs VALUES (?,?,?,'RUNNING',NULL)", (ident, b["binding_hash"], name))
        self.db.commit()
        argv = self.ctl + ["run", "--rm", "-i", "--name", name, "--pull=never", "--network", "none",
            "--user", "65534:65534", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--security-opt", "apparmor=nerdctl-default", "--cpus", "0.5", "--memory", "128m", "--pids-limit", "32",
            "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m,mode=1777", "--log-driver", "none",
            "--entrypoint", "/usr/local/bin/python", image, "-I", "/opt/pr8/offline.py"]
        report = self.report(r, "failed", "sandbox_failed")
        try:
            code, output = bounded_process(argv, data=json.dumps(r).encode(), seconds=20)
            if code == 0:
                result = json.loads(output)
                required = {"no_credentials", "network_disabled", "non_root", "read_only_root",
                    "capabilities_dropped", "no_privilege_escalation", "resource_limits", "fixed_tools", "seccomp", "apparmor"}
                if not required <= result["checks"].keys() or not all(result["checks"][k] is True for k in required):
                    raise ValueError("checks_failed")
                if result["tool_version"] != "pr8-offline-1":
                    raise ValueError("tool_mismatch")
                report = self.report(r, "passed", None, result)
        except TimeoutError:
            report = self.report(r, "failed", "sandbox_timeout")
        except Exception:
            report = self.report(r, "failed", "sandbox_failed")
        finally:
            if not self.cleanup(name):
                self.ready = False
                report = self.report(r, "unavailable", "cleanup_unconfirmed")
        if self.ready:
            self.db.execute("UPDATE jobs SET state='DONE',result=? WHERE id=?", (json.dumps(report), ident))
            self.db.commit()
        return report

    def report(self, r, outcome, error, result=None):
        result = result or {}
        return {"validation_id": r["validation_id"], "attempt": r["attempt"], "stage": "sandbox",
            "binding_hash": r["binding"]["binding_hash"], "outcome": outcome, "error_code": error,
            "capability_version": CAPABILITY, "image_digest": self.config["image"].split("@", 1)[1],
            "tool_version": "pr8-offline-1", "checks": result.get("checks", {}),
            "evidence": {**result.get("evidence", {}), "cleanup_confirmed": self.ready}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # Request bodies, certificates and diagnostic context are never logged.

    def do_POST(self):
        self.connection.settimeout(5)
        try:
            if self.path != "/v1/sandbox/validate" or self.headers.get("Transfer-Encoding"):
                raise ValueError("route_encoding")
            if self.headers.get_content_type() != "application/json" or len(self.headers.get_all("Content-Length", [])) != 1:
                raise ValueError("content_type_length")
            size = int(self.headers["Content-Length"])
            if not 0 < size <= MAX_BYTES:
                raise ValueError("input_limit")
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError("short_body")
            result = self.server.runner.execute(parse_request(raw))
            self.respond(200, result)
        except (ValueError, TypeError, KeyError, RecursionError):
            self.respond(400, {"error": "request_rejected"})
        except Exception:
            self.respond(503, {"error": "runner_unavailable"})

    def respond(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True


def main():
    import fcntl
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    if (not isinstance(config["cluster_id"], str) or not config["cluster_id"]
        or not isinstance(config["namespaces"], list) or not config["namespaces"]
        or any(not isinstance(ns, str) or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", ns)
               or len(ns) > 63 for ns in config["namespaces"])):
        raise ValueError("Explicit scope required")
    lock = open(config["database"] + ".lock", "a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    runner = Runner(config)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(config["tls_cert"], config["tls_key"])
    context.load_verify_locations(cafile=config["client_ca"])
    # Dedicated client CA must issue certificates only to authorized control-plane callers.
    server = HTTPServer((config["listen"], config["port"]), Handler)
    server.runner = runner
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    # Bound TLS handshakes too, before an unauthenticated peer can occupy the only worker.
    original_get = server.get_request
    def get_request():
        sock, address = original_get()
        sock.settimeout(5)
        try:
            sock.do_handshake()
            return sock, address
        except Exception:
            sock.close()
            raise
    server.get_request = get_request
    server.serve_forever()


if __name__ == "__main__":
    main()
