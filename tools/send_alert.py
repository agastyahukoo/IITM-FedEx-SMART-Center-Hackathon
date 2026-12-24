import argparse
import hashlib
import hmac
import json
import os
import sys
import urllib.request
from pathlib import Path

from tracer.common.timeutil import iso, utcnow


def headers(secret: str, body: bytes) -> dict[str, str]:
    stamp = iso(utcnow())
    signature = hmac.new(secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
    return {"X-Tracer-Timestamp": stamp, "X-Tracer-Signature": signature, "Content-Type": "application/json"}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Sign an alert with WEBHOOK_SECRET and post it to a running Tracer API."
    )
    parser.add_argument("alert", type=Path)
    parser.add_argument("--api", default="http://127.0.0.1:8080/api/v1")
    args = parser.parse_args()
    secret = os.environ.get("WEBHOOK_SECRET")
    if not secret:
        sys.exit("set WEBHOOK_SECRET to the value the API was started with")
    alert = json.loads(args.alert.read_text())
    alert.setdefault("source_event_id", f"alert-{int(utcnow().timestamp())}")
    body = json.dumps(alert).encode()
    request = urllib.request.Request(f"{args.api}/alerts", body, headers(secret, body), method="POST")
    with urllib.request.urlopen(request) as response:
        print(response.read().decode())


if __name__ == "__main__":
    main()
