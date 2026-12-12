"""Configuration loading, persisted/effective separation, and mode resolution."""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable

DEFAULT_CONFIG: dict[str, Any] = {
    "mode": "auto",  # "auto" | "native" | "classifier"
    "native": {
        "refreshIntervalSteps": 20,
        "maxDescChars": 110,
        "maxSkillsListed": 4,
        "includeBuiltin": False,
    },
    "classifier": {
        "provider": "auto",  # "auto" | "gemini" | "openai" | "ollama"
        "apiKey": "",
        "baseUrl": "",
        "model": "",
        "ollamaUrl": "",
        "ollamaModel": "",
        "confidenceThreshold": 0.72,
        "timeoutSec": 3.0,
        "renderUserMarkdown": True,
        "fallbackToNativeOnError": True,
    },
    "guard": {
        "enabled": True,
        "customRules": [],
    },
    "excludeDirs": ["agy-plugin-router"],
    "excludeMcps": [],
}


def get_plugin_data_dir() -> Path:
    """Return persistent plugin data directory path isolated to agy-plugin-router."""
    explicit_dir = os.environ.get("AGY_ROUTER_DATA_DIR", "").strip()
    if explicit_dir:
        return Path(explicit_dir).expanduser()
    env_dir = os.environ.get("PLUGIN_DATA", "").strip()
    if env_dir:
        candidate = Path(env_dir).expanduser()
        if candidate.name == "agy-plugin-router":
            return candidate
    return Path.home() / ".gemini" / "antigravity" / "plugin_data" / "agy-plugin-router"


def get_config_path() -> Path:
    """Return path to the user-level router config.json."""
    return get_plugin_data_dir() / "config.json"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def _parse_bool(raw: str) -> bool | None:
    norm = raw.strip().lower()
    if norm in {"1", "true", "yes", "on"}:
        return True
    if norm in {"0", "false", "no", "off"}:
        return False
    return None


def _mask_env_secret(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 8:
        return "****"
    return f"{secret[:4]}...{secret[-4:]}"


def get_active_env_overrides() -> dict[str, str]:
    """Return active AGY_ROUTER_* environment overrides with secrets masked."""
    env_map = os.environ
    active: dict[str, str] = {}
    mode = env_map.get("AGY_ROUTER_MODE", "").strip().lower()
    if mode in {"auto", "native", "classifier"}:
        active["mode"] = mode

    provider = env_map.get("AGY_ROUTER_PROVIDER", "").strip().lower()
    if provider in {"auto", "gemini", "openai", "ollama"}:
        active["classifier.provider"] = provider

    api_key = env_map.get("AGY_ROUTER_API_KEY", "").strip()
    if api_key:
        active["classifier.apiKey"] = _mask_env_secret(api_key)

    for env_key, label in (
        ("AGY_ROUTER_BASE_URL", "classifier.baseUrl"),
        ("AGY_ROUTER_MODEL", "classifier.model"),
        ("AGY_ROUTER_OLLAMA_URL", "classifier.ollamaUrl"),
        ("AGY_ROUTER_OLLAMA_MODEL", "classifier.ollamaModel"),
    ):
        val = env_map.get(env_key, "").strip()
        if val:
            active[label] = val

    raw_threshold = env_map.get("AGY_ROUTER_THRESHOLD", "").strip()
    if raw_threshold:
        try:
            threshold = float(raw_threshold)
            if 0.0 <= threshold <= 1.0:
                active["classifier.confidenceThreshold"] = str(threshold)
        except ValueError:
            pass

    raw_md = env_map.get("AGY_ROUTER_USER_MARKDOWN", "")
    if raw_md.strip():
        parsed = _parse_bool(raw_md)
        if parsed is not None:
            active["classifier.renderUserMarkdown"] = str(parsed).lower()

    raw_guard = env_map.get("AGY_ROUTER_GUARD", "")
    if raw_guard.strip():
        parsed = _parse_bool(raw_guard)
        if parsed is not None:
            active["guard.enabled"] = str(parsed).lower()

    return active


def _apply_env_overrides(cfg: dict[str, Any]) -> dict[str, Any]:
    env_map = os.environ
    mode = env_map.get("AGY_ROUTER_MODE", "").strip().lower()
    if mode in {"auto", "native", "classifier"}:
        cfg["mode"] = mode

    classifier = cfg["classifier"]
    provider = env_map.get("AGY_ROUTER_PROVIDER", "").strip().lower()
    if provider in {"auto", "gemini", "openai", "ollama"}:
        classifier["provider"] = provider

    for env_key, cfg_key in (
        ("AGY_ROUTER_API_KEY", "apiKey"),
        ("AGY_ROUTER_BASE_URL", "baseUrl"),
        ("AGY_ROUTER_MODEL", "model"),
        ("AGY_ROUTER_OLLAMA_URL", "ollamaUrl"),
        ("AGY_ROUTER_OLLAMA_MODEL", "ollamaModel"),
    ):
        val = env_map.get(env_key, "").strip()
        if val:
            classifier[cfg_key] = val

    raw_threshold = env_map.get("AGY_ROUTER_THRESHOLD", "").strip()
    if raw_threshold:
        try:
            threshold = float(raw_threshold)
            if 0.0 <= threshold <= 1.0:
                classifier["confidenceThreshold"] = threshold
        except ValueError:
            pass

    raw_md = env_map.get("AGY_ROUTER_USER_MARKDOWN", "")
    if raw_md.strip():
        parsed = _parse_bool(raw_md)
        if parsed is not None:
            classifier["renderUserMarkdown"] = parsed

    raw_guard = env_map.get("AGY_ROUTER_GUARD", "")
    if raw_guard.strip():
        parsed = _parse_bool(raw_guard)
        if parsed is not None:
            cfg["guard"]["enabled"] = parsed

    return cfg


def load_persisted_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load persisted disk configuration merged with defaults (no env overrides)."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    path = config_path or get_config_path()
    try:
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg = _deep_merge(cfg, raw)
    except Exception:
        pass
    # Always ensure self-exclusion stays present on persisted config
    excl = set(cfg.get("excludeDirs") or []) | {"agy-plugin-router"}
    cfg["excludeDirs"] = sorted(str(x) for x in excl if str(x).strip())
    excl_mcp = set(cfg.get("excludeMcps") or [])
    cfg["excludeMcps"] = sorted(str(x) for x in excl_mcp if str(x).strip())
    return cfg


def load_effective_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load persisted configuration and apply runtime environment overrides."""
    persisted = load_persisted_config(config_path=config_path)
    return _apply_env_overrides(persisted)


# Backward-compatible alias for read-only consumers
load_config = load_effective_config


def save_config(cfg: dict[str, Any], config_path: Path | None = None) -> Path:
    """Atomically save persisted configuration with 0600 permissions."""
    path = config_path or get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".config_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    return path


def update_persisted_config(
    mutator: Callable[[dict[str, Any]], dict[str, Any] | None],
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Mutate ONLY disk-persisted config (never writing env overrides to disk)."""
    persisted = load_persisted_config(config_path=config_path)
    maybe_new = mutator(persisted)
    updated = maybe_new if isinstance(maybe_new, dict) else persisted
    excl = set(updated.get("excludeDirs") or []) | {"agy-plugin-router"}
    updated["excludeDirs"] = sorted(str(x) for x in excl if str(x).strip())
    excl_mcp = set(updated.get("excludeMcps") or [])
    updated["excludeMcps"] = sorted(str(x) for x in excl_mcp if str(x).strip())
    save_config(updated, config_path=config_path)
    return updated


def resolve_provider(classifier_cfg: dict[str, Any]) -> str:
    """Resolve effective classifier provider name."""
    explicit = str(classifier_cfg.get("provider", "auto")).strip().lower()
    if explicit in {"gemini", "openai", "ollama"}:
        return explicit

    api_key = str(classifier_cfg.get("apiKey", "")).strip()
    base_url = str(classifier_cfg.get("baseUrl", "")).strip().lower()
    ollama_url = str(classifier_cfg.get("ollamaUrl", "")).strip()
    ollama_model = str(classifier_cfg.get("ollamaModel", "")).strip()

    if ollama_url and ollama_model and not api_key:
        return "ollama"
    if api_key.startswith("AIza") or "generativelanguage.googleapis.com" in base_url:
        return "gemini"
    return "openai"


def is_classifier_configured(classifier_cfg: dict[str, Any]) -> bool:
    """Return True if credentials or local Ollama endpoint are configured."""
    provider = resolve_provider(classifier_cfg)
    if provider == "ollama":
        return bool(
            str(classifier_cfg.get("ollamaUrl", "")).strip()
            and str(classifier_cfg.get("ollamaModel", "")).strip()
        )
    return bool(str(classifier_cfg.get("apiKey", "")).strip())


def resolve_runtime_mode(cfg: dict[str, Any]) -> tuple[str, str]:
    """Return (effective_mode, effective_provider)."""
    configured_mode = str(cfg.get("mode", "auto")).strip().lower()
    classifier_cfg = cfg.get("classifier", {}) if isinstance(cfg.get("classifier"), dict) else {}

    if configured_mode == "native":
        return ("native", "none")

    if is_classifier_configured(classifier_cfg):
        return ("classifier", resolve_provider(classifier_cfg))

    return ("native", "none")
