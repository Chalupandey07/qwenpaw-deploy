#!/usr/bin/env python3
"""setup_test_machine_models.py — Provision DeepSeek (100milionseek) + Mosicn + default model.

Implements §1.1 from the live 2026-11-28 audit cleanly without inventing any API keys:
  - Creates/updates `working.secret/providers/custom/millionseek.json` with:
      base_url: "https://100milionseek.top/v1"
      extra_models: [{"id": "deepseek-v4.1-flash-free", "name": "deepseek-v4.1-flash-free"}]
      default_thinking_control: {"kind": "effort", "efforts": ["low", "medium", "high", "xhigh"],
                                 "supports_off": true, "wire": "compat_effort"}
  - Creates/updates `working.secret/providers/custom/mosicn.json` with:
      extra_models: [{"id": "nex-n2.6", "name": "nex-n2.6"}]
  - Sets `agent.json` `active_model` to `{"provider_id": "millionseek", "model": "deepseek-v4.1-flash-free"}`
  - Never uses "AgentX-1-Mini" display labels and never modifies `envs.json` secrets.

Usage:
  python3 features/model-identity/setup_test_machine_models.py --root /data/home/qwenpaw --apply
  python3 features/model-identity/setup_test_machine_models.py --docker-container qwenpaw --apply
  python3 features/model-identity/setup_test_machine_models.py --selftest
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

MILLIONSEEK_CFG = {
    "id": "millionseek",
    "name": "DeepSeek (100milionseek)",
    "base_url": "https://100milionseek.top/v1",
    "api_type": "openai",
    "extra_models": [
        {
            "id": "deepseek-v4.1-flash-free",
            "name": "deepseek-v4.1-flash-free",
        }
    ],
    "default_thinking_control": {
        "kind": "effort",
        "efforts": ["low", "medium", "high", "xhigh"],
        "supports_off": True,
        "wire": "compat_effort",
    },
}

MOSICN_CFG = {
    "id": "mosicn",
    "name": "Mosicn",
    "api_type": "openai",
    "extra_models": [
        {
            "id": "nex-n2.6",
            "name": "nex-n2.6",
        }
    ],
}

DEFAULT_ACTIVE_MODEL = {
    "provider_id": "millionseek",
    "model": "deepseek-v4.1-flash-free",
}


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def apply_to_root(root: Path, *, dry_run: bool = False) -> dict:
    """Apply §1.1 custom provider configs + server active_model under a QwenPaw data root."""
    root = Path(root)
    custom_dir = root / "working.secret" / "providers" / "custom"
    million_path = custom_dir / "millionseek.json"
    mosicn_path = custom_dir / "mosicn.json"
    agent_path = root / "working" / "workspaces" / "default" / "agent.json"
    config_path = root / "working" / "config.json"

    m_cur = _read_json(million_path)
    m_new = {**m_cur, **MILLIONSEEK_CFG}

    s_cur = _read_json(mosicn_path)
    s_new = {**s_cur, **MOSICN_CFG}

    a_cur = _read_json(agent_path)
    a_new = {**a_cur, "active_model": dict(DEFAULT_ACTIVE_MODEL)}

    c_cur = _read_json(config_path)
    c_new = {**c_cur, "active_model": dict(DEFAULT_ACTIVE_MODEL)} if config_path.is_file() else None

    if not dry_run:
        _write_json(million_path, m_new)
        _write_json(mosicn_path, s_new)
        _write_json(agent_path, a_new)
        if c_new is not None:
            _write_json(config_path, c_new)

    return {
        "dry_run": dry_run,
        "millionseek_json": str(million_path),
        "mosicn_json": str(mosicn_path),
        "agent_json": str(agent_path),
        "active_model": DEFAULT_ACTIVE_MODEL,
        "config_updated": c_new is not None,
    }


def apply_via_docker(container: str, *, dry_run: bool = False) -> dict:
    """Sync provider configs + active_model directly into a running container via `docker cp`."""
    if dry_run:
        return {
            "dry_run": True,
            "container": container,
            "active_model": DEFAULT_ACTIVE_MODEL,
        }
    with tempfile.TemporaryDirectory() as td:
        tmp_root = Path(td)
        custom_dst = "/app/working.secret/providers/custom"
        agent_dst = "/app/working/workspaces/default/agent.json"
        subprocess.run(["docker", "exec", container, "mkdir", "-p", custom_dst], check=True)
        # Copy existing agent.json / provider JSONs if present so unrelated fields survive.
        agent_local = tmp_root / "working" / "workspaces" / "default" / "agent.json"
        agent_local.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["docker", "cp", f"{container}:{agent_dst}", str(agent_local)], check=False)

        custom_local = tmp_root / "working.secret" / "providers" / "custom"
        custom_local.mkdir(parents=True, exist_ok=True)
        for fn in ("millionseek.json", "mosicn.json"):
            subprocess.run(["docker", "cp", f"{container}:{custom_dst}/{fn}", str(custom_local / fn)], check=False)

        res = apply_to_root(tmp_root, dry_run=False)
        for fn in ("millionseek.json", "mosicn.json"):
            subprocess.run(["docker", "cp", str(custom_local / fn), f"{container}:{custom_dst}/{fn}"], check=True)
        subprocess.run(["docker", "cp", str(agent_local), f"{container}:{agent_dst}"], check=True)
        res["container"] = container
        return res


def _selftest() -> int:
    passed = 0
    failed = 0

    def chk(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"  PASS  {name}")
        else:
            failed += 1
            print(f"  FAIL  {name} {detail}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # Seed unrelated existing config fields & verify they are preserved
        _write_json(root / "working" / "workspaces" / "default" / "agent.json", {"name": "default", "approval_level": "SMART"})
        _write_json(root / "working" / "config.json", {"theme": "dark"})

        dry = apply_to_root(root, dry_run=True)
        chk("dry-run leaves millionseek.json absent", dry["dry_run"] and not (root / "working.secret/providers/custom/millionseek.json").exists())

        res = apply_to_root(root, dry_run=False)
        m = _read_json(Path(res["millionseek_json"]))
        s = _read_json(Path(res["mosicn_json"]))
        a = _read_json(Path(res["agent_json"]))
        c = _read_json(root / "working" / "config.json")

        chk("millionseek base_url exact", m.get("base_url") == "https://100milionseek.top/v1")
        chk("millionseek model id==name exact (no AgentX-1)", m.get("extra_models") == [{"id": "deepseek-v4.1-flash-free", "name": "deepseek-v4.1-flash-free"}])
        chk("thinking control configured", m.get("default_thinking_control", {}).get("wire") == "compat_effort" and "xhigh" in m.get("default_thinking_control", {}).get("efforts", []))
        chk("mosicn fallback model configured", s.get("extra_models") == [{"id": "nex-n2.6", "name": "nex-n2.6"}])
        chk("agent.json active_model set + preserves existing fields", a.get("active_model") == DEFAULT_ACTIVE_MODEL and a.get("approval_level") == "SMART")
        chk("config.json active_model updated cleanly", c.get("active_model") == DEFAULT_ACTIVE_MODEL and c.get("theme") == "dark")

    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", help="QwenPaw root directory containing working/ and working.secret/")
    ap.add_argument("--docker-container", help="Target container name (e.g. qwenpaw)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)

    if args.selftest:
        return _selftest()
    dry = not args.apply or args.dry_run
    if args.docker_container:
        print(json.dumps(apply_via_docker(args.docker_container, dry_run=dry), indent=2))
        return 0
    if args.root:
        print(json.dumps(apply_to_root(Path(args.root), dry_run=dry), indent=2))
        return 0
    ap.error("provide --selftest, --root, or --docker-container")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
