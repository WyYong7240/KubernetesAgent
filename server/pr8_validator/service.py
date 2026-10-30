"""Serial mTLS validator with durable idempotency and projected-token rotation."""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import sqlite3
import ssl
import time
from uuid import UUID

import yaml

from app.operations.policy import parse_policy
from app.operations.registry import digest
from app.validation.contracts import DRY_RUN_CHECKS
from server.pr8_validator.kube import KubeClient, Rejected, json_object, projected_token
from server.pr8_validator.validation import (
    GUARD_NAMES, check_facts, collect, reviewed_request, run_validation, verify_guards,
)

CAPABILITY = "pr8-cluster-validator-1"
TOOL = "pr8-fixed-dry-run-1"
MAX_BYTES = 65536


def parse_request(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("input_limit")
    value = json_object(raw)
    if set(value) != {"validation_id", "attempt", "stage", "binding"}:
        raise ValueError("request_keys")
    value["validation_id"] = str(UUID(value["validation_id"]))
    if (value["stage"] != "dry_run" or type(value["attempt"]) is not int
            or not 1 <= value["attempt"] <= 10000):
        raise ValueError("stage_attempt")
    binding = value["binding"]
    if (not isinstance(binding, dict) or not isinstance(binding.get("binding_hash"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", binding["binding_hash"])
            or digest({k: v for k, v in binding.items() if k != "binding_hash"}) != binding["binding_hash"]):
        raise ValueError("binding_hash")
    return value


def load_config(path):
    config = json_object(Path(path).read_bytes())
    required = {"cluster_id", "api_server", "api_ca", "token_file", "policy_file", "guard_directory",
                "database", "tls_cert", "tls_key", "client_ca"}
    if (set(config) != required or any(not isinstance(v, str) or not v for v in config.values())
            or any(not Path(config[k]).is_absolute() for k in required - {"cluster_id", "api_server"})):
        raise ValueError("invalid_operator_config")
    return config


def load_guards(directory):
    result = []
    for filename in ("20-dry-run-scope.yaml", "25-deployment-fields.yaml"):
        result.extend(yaml.safe_load_all((Path(directory) / filename).read_text(encoding="utf-8")))
    keys = {(d["kind"], d["metadata"]["name"]) for d in result}
    if len(result) != 4 or keys != {(kind, name) for name in GUARD_NAMES
                                    for kind in ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding")}:
        raise ValueError("invalid_guard_bundle")
    return result


def tls_context(config):
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=config["client_ca"])
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(config["tls_cert"], config["tls_key"])
    return context


class Validator:
    def __init__(self, config, *, api=None, guards=None):
        self.config = config
        self.api = api or KubeClient(endpoint=config["api_server"], ca_file=config["api_ca"],
                                     token_file=config["token_file"])
        self.guards = load_guards(config["guard_directory"]) if guards is None else guards
        self.db = sqlite3.connect(config["database"])
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, binding TEXT NOT NULL, "
                        "state TEXT NOT NULL, finished REAL, result TEXT)")
        # Unknown response delivery is never interpreted as permission to repeat PATCH.
        self.db.execute("UPDATE jobs SET state='INTERRUPTED' WHERE state='RUNNING'")
        self.db.commit()

    def policy(self):
        policy = parse_policy(Path(self.config["policy_file"]).read_text(encoding="utf-8"))
        if policy.namespaces != ("k8sagentsystem",) or policy.cluster_ids != (self.config["cluster_id"],):
            raise Rejected("operator_policy_scope_invalid", unavailable=True)
        return policy

    def report(self, request, *, error=None, evidence=None):
        return {"validation_id": request["validation_id"], "attempt": request["attempt"], "stage": "dry_run",
                "binding_hash": request["binding"]["binding_hash"],
                "outcome": ("unavailable" if error.unavailable else "failed") if error else "passed",
                "error_code": error.code if error else None, "capability_version": CAPABILITY,
                "tool_version": TOOL, "checks": {} if error else {key: True for key in sorted(DRY_RUN_CHECKS)},
                "evidence": evidence or {}}

    def execute(self, request):
        # Defend callers other than the HTTPS handler too.
        request = parse_request(json.dumps(request, allow_nan=False).encode())
        binding = request["binding"]
        command = binding.get("command_spec")
        if (binding.get("cluster") != self.config["cluster_id"] or not isinstance(command, dict)
                or command.get("namespace") != "k8sagentsystem"):
            raise ValueError("scope_denied")
        old = self.db.execute("SELECT binding,state,finished,result FROM jobs WHERE id=?",
                              (request["validation_id"],)).fetchone()
        if old and old[0] != binding["binding_hash"]:
            raise ValueError("idempotency_conflict")
        deadline = time.monotonic() + 45
        if old and old[1] != "DONE":
            return self.report(request, error=Rejected("previous_attempt_interrupted", unavailable=True))
        if not old:
            self.db.execute("INSERT INTO jobs VALUES (?,?,'RUNNING',NULL,NULL)",
                            (request["validation_id"], binding["binding_hash"]))
            self.db.commit()
        try:
            policy = self.policy()  # Reload operator policy on retries as well as new work.
            spec, expected = reviewed_request(binding, self.config, policy)
            if old:
                cached = json.loads(old[3])
                if cached["outcome"] != "passed":
                    cached["attempt"] = request["attempt"]
                    return cached
                if not 0 <= time.time() - old[2] <= 60:
                    raise Rejected("cached_report_expired", unavailable=True)
                guards = verify_guards(self.api, self.guards, deadline)
                facts = collect(self.api, spec, expected, deadline)
                check_facts(facts, spec, binding, policy)
                if (digest(facts) != cached["evidence"]["facts_hash"]
                        or digest(guards) != cached["evidence"]["guard_hash"]):
                    raise Rejected("cached_report_facts_changed")
                if self.policy().policy_digest != policy.policy_digest:
                    raise Rejected("operator_policy_changed", unavailable=True)
                reviewed_request(binding, self.config, policy)
                cached["attempt"] = request["attempt"]
                return cached
            evidence = run_validation(self.api, binding, spec, expected, policy, self.guards, deadline=deadline)
            if self.policy().policy_digest != policy.policy_digest:
                raise Rejected("operator_policy_changed", unavailable=True)
            reviewed_request(binding, self.config, policy)
            result = self.report(request, evidence=evidence)
        except Rejected as error:
            result = self.report(request, error=error)
        except (KeyError, TypeError, ValueError):
            result = self.report(request, error=Rejected("validator_input_or_facts_invalid", unavailable=True))
        except Exception:
            result = self.report(request, error=Rejected("validator_internal_unavailable", unavailable=True))
        if not old:
            self.db.execute("UPDATE jobs SET state='DONE',finished=?,result=? WHERE id=?",
                            (time.time(), json.dumps(result, allow_nan=False), request["validation_id"]))
            self.db.commit()
        return result


class Server(HTTPServer):
    request_queue_size = 8
    allow_reuse_address = True

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(10)
        try:
            # Projected Secret updates use symlink replacement. Reopen all files for
            # each NEW connection; invalid/half-updated cert pairs fail closed.
            return tls_context(self.validator.config).wrap_socket(sock, server_side=True), address
        except Exception:
            sock.close()
            raise OSError("TLS unavailable") from None

    def handle_error(self, request, client_address):
        # No traceback containing bindings, headers, tokens or Kubernetes errors.
        print("VALIDATOR_CONNECTION_FAILED", flush=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        status, result = 400, {"error": "request_rejected"}
        try:
            if (self.path != "/v1/dry-run/validate" or self.headers.get("Transfer-Encoding")
                    or len(self.headers.get_all("Content-Length", [])) != 1
                    or self.headers.get("Content-Type") != "application/json"):
                raise ValueError()
            size = int(self.headers["Content-Length"])
            if not 0 < size <= MAX_BYTES:
                raise ValueError()
            raw = bytearray()
            until = time.monotonic() + 10
            while len(raw) < size:
                remaining = until - time.monotonic()
                if remaining <= 0:
                    raise ValueError()
                self.connection.settimeout(remaining)
                block = self.rfile.read1(min(8192, size - len(raw)))
                if not block:
                    raise ValueError()
                raw.extend(block)
            request = parse_request(raw)
            result = self.server.validator.execute(request)
            status = 200
        except (ValueError, TypeError, KeyError, RecursionError, OSError):
            pass
        except Exception:
            status, result = 503, {"error": "validator_unavailable"}
        data = json.dumps(result, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True


def readiness(config):
    # Local readiness only; API authentication/guards are checked on each real job.
    projected_token(config["token_file"])
    tls_context(config)
    parse_policy(Path(config["policy_file"]).read_text(encoding="utf-8"))
    load_guards(config["guard_directory"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="/etc/pr8-validator/config.json")
    parser.add_argument("--ready", action="store_true")
    args = parser.parse_args()
    config = load_config(args.config)
    readiness(config)
    if args.ready:
        return
    validator = Validator(config)
    server = Server(("0.0.0.0", 9444), Handler)
    server.validator = validator
    print("PR8_VALIDATOR_READY", flush=True)
    try:
        server.serve_forever(poll_interval=.2)
    finally:
        server.server_close()
        validator.db.close()


if __name__ == "__main__":
    main()
