"""Contract test sender for DAGGER ingress; does not implement the actual DAGGER producer."""
import argparse
import json
import time
from pathlib import Path
from uuid import uuid4

import httpx

from app.security.config import SecuritySettings
from app.security.ingress import signature


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event", type=Path, help="Canonical RootCauseEventCreate JSON file")
    parser.add_argument("--url", default="http://127.0.0.1:38889")
    args = parser.parse_args()
    config = SecuritySettings.from_environment()
    if not config.dagger_keys:
        parser.error("Configure DAGGER_SIGNING_KEYS in the local environment")
    body = json.dumps(json.loads(args.event.read_text(encoding="utf-8")), ensure_ascii=False, separators=(",", ":")).encode()
    key_id, secret = config.dagger_keys[0]
    timestamp, nonce = str(int(time.time())), str(uuid4())
    headers = {"Content-Type": "application/json", "X-Dagger-Key-Id": key_id,
        "X-Dagger-Timestamp": timestamp, "X-Dagger-Request-Id": nonce,
        "X-Dagger-Signature": signature(secret, key_id, timestamp, nonce, body)}
    response = httpx.post(args.url.rstrip("/") + "/api/v1/root-cause-events", content=body,
                          headers=headers, timeout=15, trust_env=False, follow_redirects=False)
    print(f"HTTP {response.status_code}")
    if response.is_success:
        receipt = response.json()
        print(json.dumps({key: receipt.get(key) for key in ("event_id", "work_order_id", "status", "deduplicated")}))
    raise SystemExit(0 if response.is_success else 1)


if __name__ == "__main__":
    main()
