"""Per-conversation atomic state management for agy-plugin-router."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from lib.config import get_plugin_data_dir


def _sanitize_id(raw_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", (raw_id or "").strip())
    return cleaned or "default"


def get_state_path(payload: dict[str, Any]) -> Path:
    """Resolve state file path inside artifact scratch dir or plugin data dir."""
    artifact_dir = str(payload.get("artifactDirectoryPath") or "").strip()
    if artifact_dir:
        return Path(artifact_dir) / "scratch" / ".agy_plugin_router_state.json"
    conv_id = _sanitize_id(str(payload.get("conversationId") or "default"))
    return get_plugin_data_dir() / "state" / f"{conv_id}.json"


def load_state(path: Path) -> dict[str, Any]:
    """Load state JSON safely, returning an empty dict on error."""
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    """Atomically write state JSON without failing the hook on I/O errors."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".router_state_", suffix=".tmp", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, indent=2, ensure_ascii=False)
            os.replace(tmp_path, path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        pass


def get_conv_state(state: dict[str, Any], conv_id: str) -> dict[str, Any]:
    """Return mutable conversation sub-dict inside state."""
    convs = state.setdefault("conversations", {})
    key = _sanitize_id(conv_id)
    conv = convs.get(key)
    if not isinstance(conv, dict):
        conv = {
            "disabledSnapshot": [],
            "initialCatalogInjected": False,
            "lastRefreshStep": 0,
            "activeTurn": {
                "turnStartStep": 0,
                "mode": "native",
                "matched": [],
                "asked": False,
                "guardPrompted": False,
            },
        }
        convs[key] = conv
    return conv
