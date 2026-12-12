#!/usr/bin/env python3
"""PreToolUse hook: enforces confirmation before silent bypasses."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib.config import load_config
from lib.guard import evaluate_pre_tool_use


def main() -> None:
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            print(json.dumps({"decision": "allow"}))
            return
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            print(json.dumps({"decision": "allow"}))
            return
        cfg = load_config()
        result = evaluate_pre_tool_use(payload, cfg)
        print(json.dumps(result, ensure_ascii=False))
    except Exception:
        print(json.dumps({"decision": "allow"}))


if __name__ == "__main__":
    main()
