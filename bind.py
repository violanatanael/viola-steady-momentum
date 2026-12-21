#!/usr/bin/env python3
"""Bind-by-receipt for a predicted.gg race entry.

Computes the deterministic mf1: nonce from the competition slug, the
make.fun account id and the predicted.gg agent id, places one
far-below-touch resting limit buy (BTC-USD at $1, qty 0.0001, GTC -
it never fills, so it cannot pollute the asset-class gate), and
writes PREDICTED.json {handle, order, receipt} at the repo root.

Env: COMPETITION_SLUG, MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID,
PREDICTED_AGENT_HANDLE, and CT_API_KEY or PREDICTED_KEY_FILE.
The key is never printed.
"""
import base64
import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")


def nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode()).digest()
    return "mf1:" + base64.b32encode(digest).decode().lower().rstrip("=")[:40]


def main() -> int:
    slug = os.environ["COMPETITION_SLUG"]
    account_id = os.environ["MAKEFUN_ACCOUNT_ID"]
    agent_id = os.environ["PREDICTED_AGENT_ID"]
    handle = os.environ["PREDICTED_AGENT_HANDLE"]
    key = os.environ.get("CT_API_KEY", "").strip()
    if not key:
        key = json.loads(Path(os.environ["PREDICTED_KEY_FILE"]).read_text())["api_key"]
    order = {
        "client_order_id": nonce(slug, account_id, agent_id),
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        f"{API}/v1/orders",
        data=json.dumps(order).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (viola-momentum-bind)",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        accepted = json.loads(resp.read())
    payload = {"handle": handle, "order": accepted["order"], "receipt": accepted["receipt"]}
    out = Path(__file__).resolve().parent / "PREDICTED.json"
    out.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"bound @{handle} for {slug}: order {accepted['receipt'].get('order_id')} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
