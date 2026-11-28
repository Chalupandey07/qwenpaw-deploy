#!/usr/bin/env python3
"""sync-self-improve.py — Host helper syncing §1.4 Hermes self-improve & §1.1 models into QwenPaw container."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "features" / "self-improve"))
sys.path.insert(0, str(ROOT / "features" / "model-identity"))

import install_self_improve as _inst  # noqa: E402
import setup_test_machine_models as _models  # noqa: E402


def sync_self_improve_docker(container: str) -> dict:
    with tempfile.TemporaryDirectory() as td:
        bundle = _inst.build_bundle(Path(td) / "self-improve")
        targets = (
            "/app/working/workspaces/default/skills/self-improve",
            "/app/working/skill_pool/self-improve",
        )
        for t in targets:
            subprocess.run(["docker", "exec", container, "mkdir", "-p", str(Path(t).parent)], check=True)
            subprocess.run(["docker", "cp", str(bundle), f"{container}:{t}"], check=True)
        return {"container": container, "installed": list(targets)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--container", default="qwenpaw")
    ap.add_argument("--apply-models", action="store_true", help="also configure millionseek + deepseek-v4.1-flash-free default (§1.1)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    out = {"self_improve": sync_self_improve_docker(args.container) if not args.dry_run else {"dry_run": True}}
    if args.apply_models:
        out["models"] = _models.apply_via_docker(args.container, dry_run=args.dry_run)
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
