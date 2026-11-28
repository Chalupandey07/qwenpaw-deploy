#!/usr/bin/env python3
"""publish_live_page.py — Publish structured live dashboards & docs to /p/<slug>.

Usage:
  python3 features/botpages/publish_live_page.py \
    --base-url https://qwenpawx.pages.dev \
    --spec report.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def publish_spec(
    base_url: str,
    spec: dict,
    *,
    broker_token: str = "",
    sync_token: str = "",
) -> dict:
    """POST a dashboard/doc JSON spec to `/pages/api/publish` cleanly (stdlib only)."""
    endpoint = base_url.rstrip("/") + "/pages/api/publish"
    body = json.dumps(spec).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "QwenPaw-PagesPublisher/1.0",
    }
    if broker_token:
        headers["X-Vault-Broker-Token"] = broker_token
    elif sync_token:
        headers["X-Sync-Token"] = sync_token
    else:
        raise ValueError("Missing VAULT_BROKER_TOKEN or COMPUTER_SYNC_TOKEN")

    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"publish failed ({exc.code}): {detail[:240]}") from exc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base-url", default="https://qwenpawx.pages.dev")
    ap.add_argument("--spec", required=True, help="JSON file with slug, title, kind, blocks")
    args = ap.parse_args(argv)
    raw = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    out = publish_spec(
        args.base_url,
        raw,
        broker_token=os.environ.get("VAULT_BROKER_TOKEN", ""),
        sync_token=os.environ.get("COMPUTER_SYNC_TOKEN", ""),
    )
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
