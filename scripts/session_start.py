#!/usr/bin/env python3
"""SessionStart hook: discovers disabled plugins and seeds Mode A or Mode B state."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib.config import load_config, resolve_runtime_mode
from lib.inventory import build_native_instruction, discover_plugins
from lib.state import get_conv_state, get_state_path, load_state, save_state


def _snapshot_items(disabled_plugins: list[dict]) -> list[dict]:
    return [
        {"dir": p["dir"], "displayName": p["displayName"]}
        for p in disabled_plugins
    ]


def main() -> None:
    try:
        raw = sys.stdin.read().strip()
        payload = json.loads(raw) if raw else {}
        if not isinstance(payload, dict):
            print("{}")
            return

        cfg = load_config()
        mode, _provider = resolve_runtime_mode(cfg)
        native_cfg = cfg.get("native", {}) if isinstance(cfg.get("native"), dict) else {}
        ws_paths = payload.get("workspacePaths") if isinstance(payload.get("workspacePaths"), list) else []

        inv = discover_plugins(
            workspace_paths=ws_paths,
            include_builtin=bool(native_cfg.get("includeBuiltin", False)),
            exclude_dirs=cfg.get("excludeDirs") if isinstance(cfg.get("excludeDirs"), list) else None,
        )
        disabled = inv["disabled"]

        conv_id = str(payload.get("conversationId") or "default")
        state_path = get_state_path(payload)
        state = load_state(state_path)
        conv = get_conv_state(state, conv_id)
        conv["disabledSnapshot"] = _snapshot_items(disabled)
        conv["lastRefreshStep"] = 0
        conv["activeTurn"] = {
            "turnStartStep": 0,
            "mode": mode,
            "matched": [],
            "asked": False,
            "guardPrompted": False,
        }

        if mode == "native" and disabled:
            conv["initialCatalogInjected"] = True
            save_state(state_path, state)
            msg = build_native_instruction(disabled, cfg, is_refresh=False)
            print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}, ensure_ascii=False))
            return

        conv["initialCatalogInjected"] = False
        save_state(state_path, state)
        print("{}")
    except Exception:
        print("{}")


if __name__ == "__main__":
    main()
