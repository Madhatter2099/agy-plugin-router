#!/usr/bin/env python3
"""SessionStart hook: discovers disabled plugins & standalone MCPs and seeds Mode A/B state."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib.config import load_effective_config, resolve_runtime_mode
from lib.inventory import build_native_instruction, discover_routable_targets
from lib.state import get_conv_state, get_state_path, locked_state


def _snapshot_plugins(disabled_plugins: list[dict]) -> list[dict]:
    return [
        {
            "dir": p["dir"],
            "dirVerified": bool(p.get("dirVerified", False)),
            "displayName": p["displayName"],
        }
        for p in disabled_plugins
    ]


def _snapshot_mcps(disabled_mcps: list[dict]) -> list[dict]:
    return [
        {
            "id": m.get("id", m["name"]),
            "name": m["name"],
            "scope": m.get("scope", "global"),
        }
        for m in disabled_mcps
    ]


def main() -> None:
    try:
        raw = sys.stdin.read().strip()
        payload = json.loads(raw) if raw else {}
        if not isinstance(payload, dict):
            print("{}")
            return

        cfg = load_effective_config()
        mode, _provider = resolve_runtime_mode(cfg)
        ws_paths = payload.get("workspacePaths") if isinstance(payload.get("workspacePaths"), list) else []

        targets = discover_routable_targets(workspace_paths=ws_paths, cfg=cfg)
        disabled_plugins = targets["disabledPlugins"]
        disabled_mcps = targets["disabledMcps"]
        catalog_digest = targets["catalogDigest"]

        conv_id = str(payload.get("conversationId") or "default")
        state_path = get_state_path(payload)

        with locked_state(state_path) as state:
            conv = get_conv_state(state, conv_id)
            conv["disabledSnapshot"] = _snapshot_plugins(disabled_plugins)
            conv["disabledMcpSnapshot"] = _snapshot_mcps(disabled_mcps)
            conv["lastRefreshStep"] = 0
            conv["lastObservedStep"] = 0
            conv["lastEffectiveMode"] = mode
            conv["activeTurn"] = {
                "turnId": "session_start:0",
                "turnStartStep": 0,
                "mode": mode,
                "effectiveTurnMode": mode,
                "fallbackReason": "",
                "matched": [],
                "asked": False,
                "guardPrompted": False,
            }

            if mode == "native" and (disabled_plugins or disabled_mcps):
                conv["initialCatalogInjected"] = True
                conv["lastCatalogDigest"] = catalog_digest
                msg = build_native_instruction(
                    disabled_plugins,
                    cfg,
                    is_refresh=False,
                    disabled_mcps=disabled_mcps,
                )
                out = {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}
            else:
                conv["initialCatalogInjected"] = False
                conv["lastCatalogDigest"] = ""
                out = {}

        print(json.dumps(out, ensure_ascii=False))
    except Exception:
        print("{}")


if __name__ == "__main__":
    main()
