"""Operator-invoked in-Pod acceptance probe. Never outputs tokens or token hashes."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import time

from server.pr8_validator.kube import KubeClient, json_object, projected_token
from server.pr8_validator.service import load_config


def observation(token):
    part = token.split(".")[1]
    claims = json_object(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    uid = claims.get("kubernetes.io", {}).get("pod", {}).get("uid")
    if not isinstance(uid, str) or not uid:
        raise ValueError("Pod-bound projected token is required")
    return {"pod_uid": uid, "token_hash": hashlib.sha256(token.encode()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["record", "check"])
    parser.add_argument("--config", default="/etc/pr8-validator/config.json")
    parser.add_argument("--state", default="/var/lib/pr8-validator/credential-probe.json")
    args = parser.parse_args()
    config = load_config(args.config)
    observed = observation(projected_token(config["token_file"]))
    state = Path(args.state)
    if args.mode == "check":
        old = json_object(state.read_bytes())
        if old["pod_uid"] != observed["pod_uid"]:
            raise RuntimeError("Pod changed; record a new rotation baseline")
        if old["token_hash"] == observed["token_hash"]:
            raise RuntimeError("Token has not rotated yet; keep this Pod running and retry later")
    api = KubeClient(endpoint=config["api_server"], ca_file=config["api_ca"], token_file=config["token_file"])
    value = api.get("/api/v1/namespaces/k8sagentsystem", deadline=time.monotonic() + 10)
    if value.get("metadata", {}).get("name") != "k8sagentsystem":
        raise RuntimeError("Unexpected API response")
    if args.mode == "record":
        # State contains only a one-way fingerprint plus Pod UID, never the credential.
        with open(state, "w", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
            json.dump(observed, stream)
        print("PROJECTED_CREDENTIAL_BASELINE_RECORDED_API_AUTHENTICATED")
    else:
        print("PROJECTED_CREDENTIAL_ROTATED_SAME_POD_API_AUTHENTICATED")


if __name__ == "__main__":
    main()
