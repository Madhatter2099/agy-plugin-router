"""Per-conversation atomic & locked state management for agy-plugin-router."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

from lib.config import get_plugin_data_dir


def _sanitize_id(raw_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", (raw_id or "").strip())
    return cleaned or "default"


def _hashed_filename_stem(raw_id: str) -> str:
    base = _sanitize_id(raw_id)[:40]
    digest = hashlib.sha256((raw_id or "default").encode("utf-8")).hexdigest()[:12]
    return f"{base}_{digest}"


def get_state_path(payload: dict[str, Any]) -> Path:
    """Resolve state file path inside artifact scratch dir or collision-safe plugin data dir."""
    artifact_dir = str(payload.get("artifactDirectoryPath") or "").strip()
    if artifact_dir:
        return Path(artifact_dir) / "scratch" / ".agy_plugin_router_state.json"
    raw_conv_id = str(payload.get("conversationId") or "default")
    return get_plugin_data_dir() / "state" / f"{_hashed_filename_stem(raw_conv_id)}.json"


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


@contextmanager
def locked_state(path: Path, lock_timeout_sec: float = 1.0) -> Iterator[dict[str, Any]]:
    """Load and atomically persist state under a bounded-wait advisory file lock."""
    lock_handle = None
    lock_acquired = fcntl is None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if fcntl is not None:
            lock_path = path.with_suffix(".lock")
            lock_handle = open(lock_path, "a+", encoding="utf-8")
            deadline = time.monotonic() + max(0.05, float(lock_timeout_sec))
            while True:
                try:
                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    lock_acquired = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.02)
    except Exception:
        if lock_handle is not None:
            try:
                lock_handle.close()
            except Exception:
                pass
            lock_handle = None

    state = load_state(path)
    before_dump = json.dumps(state, sort_keys=True, ensure_ascii=False)
    try:
        yield state
        if lock_acquired:
            after_dump = json.dumps(state, sort_keys=True, ensure_ascii=False)
            if after_dump != before_dump:
                save_state(path, state)
    finally:
        if lock_handle is not None:
            try:
                if fcntl is not None and lock_acquired:
                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                lock_handle.close()
            except Exception:
                pass


def get_conv_state(state: dict[str, Any], conv_id: str) -> dict[str, Any]:
    """Return mutable conversation sub-dict keyed by raw conversationId."""
    convs = state.setdefault("conversations", {})
    key = (conv_id or "default").strip() or "default"
    conv = convs.get(key)
    if not isinstance(conv, dict):
        conv = {
            "disabledSnapshot": [],
            "disabledMcpSnapshot": [],
            "initialCatalogInjected": False,
            "lastCatalogDigest": "",
            "lastRefreshStep": 0,
            "lastObservedStep": 0,
            "lastEffectiveMode": "native",
            "activeTurn": {
                "turnId": "",
                "turnStartStep": 0,
                "mode": "native",
                "effectiveTurnMode": "native",
                "fallbackReason": "",
                "matched": [],
                "asked": False,
                "guardPrompted": False,
            },
        }
        convs[key] = conv
    return conv
