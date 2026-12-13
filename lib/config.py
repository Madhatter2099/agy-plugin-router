"""Configuration loading, persisted/effective separation, and mode resolution."""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

from lib import DEFAULT_UPDATE_REPO

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class ConfigReadError(ValueError):
    """Raised when an existing config.json cannot be parsed under strict read mode."""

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
    "update": {
        "repo": DEFAULT_UPDATE_REPO,
        "channel": "auto",  # "auto" | "release" | "main"
        "autoCheckOnOpen": True,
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

    upd_repo = env_map.get("AGY_ROUTER_UPDATE_REPO", "").strip()
    if upd_repo and REPO_RE.match(upd_repo):
        active["update.repo"] = upd_repo

    upd_channel = env_map.get("AGY_ROUTER_UPDATE_CHANNEL", "").strip().lower()
    if upd_channel in {"auto", "release", "main"}:
        active["update.channel"] = upd_channel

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

    upd_repo = env_map.get("AGY_ROUTER_UPDATE_REPO", "").strip()
    if upd_repo and REPO_RE.match(upd_repo):
        cfg["update"]["repo"] = upd_repo

    upd_channel = env_map.get("AGY_ROUTER_UPDATE_CHANNEL", "").strip().lower()
    if upd_channel in {"auto", "release", "main"}:
        cfg["update"]["channel"] = upd_channel

    return cfg


def _normalize_config_shape(raw_cfg: dict[str, Any]) -> dict[str, Any]:
    """Ensure top-level sections, types, and exclusions stay well-formed."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if isinstance(raw_cfg, dict):
        merged = _deep_merge(cfg, raw_cfg)
    else:
        merged = cfg

    mode = str(merged.get("mode") or "auto").strip().lower()
    merged["mode"] = mode if mode in {"auto", "native", "classifier"} else "auto"

    for section in ("native", "classifier", "guard", "update"):
        if not isinstance(merged.get(section), dict):
            merged[section] = copy.deepcopy(DEFAULT_CONFIG[section])
        else:
            for k, default_val in DEFAULT_CONFIG[section].items():
                if k not in merged[section]:
                    merged[section][k] = copy.deepcopy(default_val)

    upd = merged["update"]
    repo_val = str(upd.get("repo") or DEFAULT_UPDATE_REPO).strip()
    upd["repo"] = repo_val if REPO_RE.match(repo_val) else DEFAULT_UPDATE_REPO
    ch_val = str(upd.get("channel") or "auto").strip().lower()
    upd["channel"] = ch_val if ch_val in {"auto", "release", "main"} else "auto"
    upd["autoCheckOnOpen"] = bool(upd.get("autoCheckOnOpen", True))

    raw_excl_dirs = merged.get("excludeDirs") if isinstance(merged.get("excludeDirs"), list) else []
    excl = {str(x).strip() for x in raw_excl_dirs if str(x).strip()} | {"agy-plugin-router"}
    merged["excludeDirs"] = sorted(excl)

    raw_excl_mcps = merged.get("excludeMcps") if isinstance(merged.get("excludeMcps"), list) else []
    excl_mcp = {str(x).strip() for x in raw_excl_mcps if str(x).strip()}
    merged["excludeMcps"] = sorted(excl_mcp)
    return merged


def load_persisted_config(config_path: Path | None = None, strict: bool = False) -> dict[str, Any]:
    """Load persisted disk configuration merged with defaults (no env overrides)."""
    path = config_path or get_config_path()
    raw_obj: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            if strict:
                raise ConfigReadError(f"配置文件无法解析（已阻止覆盖）: {path} ({exc})") from exc
            loaded = None
        if isinstance(loaded, dict):
            raw_obj = loaded
        elif strict and loaded is not None:
            raise ConfigReadError(f"配置文件根节点必须为 JSON 对象（已阻止覆盖）: {path}")
    return _normalize_config_shape(raw_obj)


def load_effective_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load persisted configuration and apply runtime environment overrides."""
    persisted = load_persisted_config(config_path=config_path, strict=False)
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
            json.dump(cfg, fh, indent=2, ensure_ascii=False, allow_nan=False)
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
    allow_corrupt_overwrite: bool = False,
) -> dict[str, Any]:
    """Mutate ONLY disk-persisted config under advisory lock (never writing env overrides)."""
    path = config_path or get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_handle = None
    try:
        if fcntl is not None:
            lock_handle = open(path.with_suffix(".lock"), "a+", encoding="utf-8")
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
    except Exception:
        if lock_handle is not None:
            try:
                lock_handle.close()
            except Exception:
                pass
            lock_handle = None

    try:
        persisted = load_persisted_config(config_path=path, strict=not allow_corrupt_overwrite)
        maybe_new = mutator(persisted)
        updated = _normalize_config_shape(maybe_new if isinstance(maybe_new, dict) else persisted)
        save_config(updated, config_path=path)
        return updated
    finally:
        if lock_handle is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                lock_handle.close()
            except Exception:
                pass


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
