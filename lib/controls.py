"""Dashboard snapshot aggregation and sanctioned toggle controls for Plugin Router."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lib import DEFAULT_UPDATE_REPO, PLUGIN_VERSION
from lib.config import (
    get_active_env_overrides,
    get_config_path,
    load_effective_config,
    load_persisted_config,
    resolve_runtime_mode,
    update_persisted_config,
)
from lib.inventory import (
    _sanitize_mcp_display_target,
    discover_plugins,
    discover_standalone_mcps,
    discover_standalone_skills,
)
from lib.updater import get_disk_plugin_version

PLUGIN_DIR_RE = re.compile(r"^[A-Za-z0-9._-]+$")
MCP_NAME_RE = re.compile(r"^[A-Za-z0-9._:@/-]+$")


def find_agy_binary() -> str | None:
    """Locate the agy CLI executable even when launched from Electron minimal PATH."""
    found = shutil.which("agy")
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / "agy",
        Path("/opt/homebrew/bin/agy"),
        Path("/usr/local/bin/agy"),
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def _split_workspace_env(raw: str) -> list[str]:
    out: list[str] = []
    for chunk in raw.splitlines():
        for semi_part in chunk.split(";"):
            cleaned = semi_part.strip()
            if not cleaned:
                continue
            for item in re.split(r":(?!//)", cleaned):
                part = item.strip()
                if part:
                    out.append(part)
    return out


def resolve_workspace_paths(explicit_paths: list[str] | None = None) -> list[str]:
    """Resolve active workspace directories from args, env vars, or cwd."""
    candidates: list[str] = []
    for item in explicit_paths or []:
        if str(item).strip():
            candidates.append(str(item).strip())

    if not candidates:
        for env_key in ("AGY_ROUTER_WORKSPACES", "ANTIGRAVITY_WORKSPACE_PATHS"):
            raw = os.environ.get(env_key, "").strip()
            if not raw:
                continue
            if raw.startswith("["):
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        candidates.extend(str(x).strip() for x in parsed if str(x).strip())
                        continue
                except Exception:
                    pass
            candidates.extend(_split_workspace_env(raw))

    if not candidates:
        try:
            cwd = os.getcwd()
            if cwd:
                candidates.append(cwd)
        except Exception:
            pass

    deduped: list[str] = []
    seen: set[str] = set()
    for p in candidates:
        if p not in seen:
            seen.add(p)
            deduped.append(p)
    return deduped


def _mask_secret(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 8:
        return "****"
    return f"{secret[:4]}...{secret[-4:]}"


def toggle_plugin(plugin_dir: str, enabled: bool) -> dict[str, Any]:
    """Enable or disable an installed plugin using the official agy CLI."""
    cleaned = (plugin_dir or "").strip()
    if not cleaned or not PLUGIN_DIR_RE.match(cleaned):
        return {"ok": False, "error": f"无效插件目录标识: {plugin_dir!r}"}
    if cleaned == "agy-plugin-router":
        return {"ok": False, "error": "不能在面板内关闭 Plugin Router 自身，请使用 Customizations 页面操作。"}

    agy_bin = find_agy_binary()
    if not agy_bin:
        return {"ok": False, "error": "未找到 agy CLI，请先安装或将 agy 加入 PATH。"}

    subcmd = "enable" if enabled else "disable"
    try:
        proc = subprocess.run(
            [agy_bin, "plugin", subcmd, cleaned],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception as exc:
        return {"ok": False, "pluginDir": cleaned, "enabled": enabled, "error": str(exc)}

    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0:
        return {
            "ok": False,
            "pluginDir": cleaned,
            "enabled": enabled,
            "stdout": out,
            "stderr": err,
            "error": err or out or f"agy plugin {subcmd} exited with code {proc.returncode}",
        }

    return {
        "ok": True,
        "pluginDir": cleaned,
        "enabled": enabled,
        "stdout": out,
        "stderr": err,
    }


def toggle_standalone_mcp(server_name: str, enabled: bool) -> dict[str, Any]:
    """Enable or disable a standalone MCP server using the official agy CLI."""
    cleaned = (server_name or "").strip()
    if not cleaned or not MCP_NAME_RE.match(cleaned):
        return {"ok": False, "error": f"无效 MCP 服务名: {server_name!r}"}

    agy_bin = find_agy_binary()
    if not agy_bin:
        return {"ok": False, "error": "未找到 agy CLI，请先安装或将 agy 加入 PATH。"}

    subcmd = "enable" if enabled else "disable"
    try:
        proc = subprocess.run(
            [agy_bin, "mcp", subcmd, cleaned],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception as exc:
        return {"ok": False, "serverName": cleaned, "enabled": enabled, "error": str(exc)}

    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0:
        return {
            "ok": False,
            "serverName": cleaned,
            "enabled": enabled,
            "stdout": out,
            "stderr": err,
            "error": err or out or f"agy mcp {subcmd} exited with code {proc.returncode}",
        }

    return {
        "ok": True,
        "serverName": cleaned,
        "enabled": enabled,
        "stdout": out,
        "stderr": err,
    }


def toggle_plugin_routing(plugin_dir: str, routed: bool, config_path: Path | None = None) -> dict[str, Any]:
    """Include or exclude a plugin directory in persisted excludeDirs (never leaking env vars)."""
    cleaned = (plugin_dir or "").strip()
    if not cleaned or not PLUGIN_DIR_RE.match(cleaned):
        return {"ok": False, "error": f"无效插件目录标识: {plugin_dir!r}"}
    if cleaned == "agy-plugin-router":
        return {"ok": False, "error": "Plugin Router 自身不参与按需路由列表。"}

    def _mutate(cfg: dict[str, Any]) -> dict[str, Any]:
        exclude_set = set(cfg.get("excludeDirs") or []) | {"agy-plugin-router"}
        if routed:
            exclude_set.discard(cleaned)
        else:
            exclude_set.add(cleaned)
        cfg["excludeDirs"] = sorted(exclude_set)
        return cfg

    updated = update_persisted_config(_mutate, config_path=config_path)
    return {"ok": True, "pluginDir": cleaned, "routed": routed, "excludeDirs": updated["excludeDirs"]}


def toggle_mcp_routing(server_name: str, routed: bool, config_path: Path | None = None) -> dict[str, Any]:
    """Include or exclude a standalone MCP server in persisted excludeMcps."""
    cleaned = (server_name or "").strip()
    if not cleaned or not MCP_NAME_RE.match(cleaned):
        return {"ok": False, "error": f"无效 MCP 服务名: {server_name!r}"}

    def _mutate(cfg: dict[str, Any]) -> dict[str, Any]:
        exclude_set = set(cfg.get("excludeMcps") or [])
        if routed:
            exclude_set.discard(cleaned)
        else:
            exclude_set.add(cleaned)
        cfg["excludeMcps"] = sorted(exclude_set)
        return cfg

    updated = update_persisted_config(_mutate, config_path=config_path)
    return {"ok": True, "serverName": cleaned, "routed": routed, "excludeMcps": updated["excludeMcps"]}


def _reconcile_mcp_via_cli(standalone_mcps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Supplement standalone MCP list from `agy mcp list` when mcp_config.json is unreadable."""
    if standalone_mcps:
        return standalone_mcps
    agy_bin = find_agy_binary()
    if not agy_bin:
        return standalone_mcps
    try:
        proc = subprocess.run(
            [agy_bin, "mcp", "list"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode != 0:
            return standalone_mcps
        text = proc.stdout or ""
        if "No MCP servers configured" in text:
            return []
        parsed: list[dict[str, Any]] = []
        for line in text.splitlines():
            m = re.match(r"^\s*([A-Za-z0-9._:@/-]+)\s*:\s*(.+?)\s*(?:\((disabled|enabled)\))?\s*$", line, re.IGNORECASE)
            if not m:
                continue
            name, raw_target, state_word = m.group(1), m.group(2), (m.group(3) or "").lower()
            is_http = raw_target.startswith(("http://", "https://"))
            cmd_head = raw_target.split()[0] if (not is_http and raw_target.split()) else ""
            safe_target = _sanitize_mcp_display_target(raw_target if is_http else "", cmd_head)
            parsed.append(
                {
                    "id": f"global:{name}",
                    "name": name,
                    "displayName": name,
                    "description": "",
                    "scope": "global",
                    "transport": "http" if is_http else "stdio",
                    "target": safe_target,
                    "disabled": state_word == "disabled",
                    "configPath": "~/.gemini/config/mcp_config.json",
                    "shadowsGlobal": False,
                    "canToggle": True,
                    "toggleBlockedReason": "",
                    "discoverySource": "cli_fallback",
                    "routedByHooks": False,
                    "toolCount": 0,
                    "toolSummaries": [],
                }
            )
        return parsed
    except Exception:
        return standalone_mcps


def collect_dashboard_snapshot(
    workspace_paths: list[str] | None = None,
    include_builtin: bool | None = None,
    notice: str = "",
    notice_level: str = "info",
    config_path: Path | None = None,
    gemini_config_dir: Path | None = None,
    agents_dir: Path | None = None,
    mcp_cache_root: Path | None = None,
) -> dict[str, Any]:
    """Collect live plugins, bundled/standalone MCPs, skills, and masked config."""
    resolved_ws = resolve_workspace_paths(workspace_paths)
    persisted_cfg = load_persisted_config(config_path)
    effective_cfg = load_effective_config(config_path)
    env_overrides = get_active_env_overrides()

    native_cfg = persisted_cfg.get("native", {}) if isinstance(persisted_cfg.get("native"), dict) else {}
    classifier_cfg = persisted_cfg.get("classifier", {}) if isinstance(persisted_cfg.get("classifier"), dict) else {}
    guard_cfg = persisted_cfg.get("guard", {}) if isinstance(persisted_cfg.get("guard"), dict) else {}

    eff_include_builtin = (
        bool(native_cfg.get("includeBuiltin", False)) if include_builtin is None else bool(include_builtin)
    )
    eff_mode, eff_provider = resolve_runtime_mode(effective_cfg)
    exclude_dirs = set(persisted_cfg.get("excludeDirs") or []) | {"agy-plugin-router"}
    exclude_mcps = set(persisted_cfg.get("excludeMcps") or [])

    inv = discover_plugins(
        workspace_paths=resolved_ws,
        include_builtin=eff_include_builtin,
        exclude_dirs=[],
        gemini_config_dir=gemini_config_dir,
        include_self=True,
        mcp_cache_root=mcp_cache_root,
    )

    plugins_out: list[dict[str, Any]] = []
    bundled_mcps: list[dict[str, Any]] = []
    bundled_skills: list[dict[str, Any]] = []

    for p in inv["all"]:
        p_dir = p["dir"]
        dir_verified = bool(p.get("dirVerified", True))
        is_self = p_dir == "agy-plugin-router"
        is_builtin = bool(p.get("isBuiltin", False))
        is_global = bool(p.get("isGlobal", True))
        enabled = not bool(p.get("disabled", False))
        routed = (not is_self) and (p_dir not in exclude_dirs)
        can_toggle = dir_verified and is_global and bool(PLUGIN_DIR_RE.match(p_dir)) and (not is_self) and (not is_builtin)
        blocked_reason = ""
        if is_self:
            blocked_reason = "Plugin Router 自身不可在面板内关闭"
        elif is_builtin:
            blocked_reason = "内置插件请在 Customizations 页面管理"
        elif not is_global:
            blocked_reason = "项目级插件暂不支持通过 CLI 直接切换"
        elif not dir_verified or not PLUGIN_DIR_RE.match(p_dir):
            blocked_reason = "未验证真实目录名，暂不可通过 CLI 切换"
        link = f"customization://{p_dir}" if dir_verified else ""

        plugins_out.append(
            {
                "dir": p_dir,
                "dirVerified": dir_verified,
                "name": p["name"],
                "displayName": p["displayName"],
                "description": p.get("description", ""),
                "enabled": enabled,
                "isBuiltin": is_builtin,
                "isGlobal": is_global,
                "isSelf": is_self,
                "canToggle": can_toggle,
                "toggleBlockedReason": blocked_reason,
                "routed": routed,
                "mcpCount": int(p.get("mcpCount", 0)),
                "mcpNames": list(p.get("mcpNames") or []),
                "skillCount": int(p.get("skillCount", 0)),
                "skillNames": list(p.get("skillNames") or []),
                "customizationLink": link,
            }
        )

        for mcp_name in p.get("mcpNames") or []:
            bundled_mcps.append(
                {
                    "name": mcp_name,
                    "fullName": f"{p['name']}_{mcp_name}",
                    "pluginDir": p_dir,
                    "pluginDisplayName": p["displayName"],
                    "enabled": enabled,
                    "canTogglePlugin": can_toggle,
                    "customizationLink": link,
                }
            )

        summary_map: dict[str, str] = {}
        for s_line in p.get("skillSummaries") or []:
            if ":" in s_line:
                k, v = s_line.split(":", 1)
                summary_map[k.strip()] = v.strip()
        for s_name in p.get("skillNames") or []:
            bundled_skills.append(
                {
                    "name": s_name,
                    "description": summary_map.get(s_name, ""),
                    "pluginDir": p_dir,
                    "pluginDisplayName": p["displayName"],
                    "enabled": enabled,
                    "canTogglePlugin": can_toggle,
                    "customizationLink": link,
                }
            )

    standalone_mcps_raw = discover_standalone_mcps(
        workspace_paths=resolved_ws,
        gemini_config_dir=gemini_config_dir,
        mcp_cache_root=mcp_cache_root,
    )
    if gemini_config_dir is None:
        standalone_mcps_raw = _reconcile_mcp_via_cli(standalone_mcps_raw)

    standalone_mcps = [
        {
            **m,
            "routed": (m["name"] not in exclude_mcps) and (m.get("id") not in exclude_mcps),
        }
        for m in standalone_mcps_raw
    ]

    standalone_skills = discover_standalone_skills(
        workspace_paths=resolved_ws,
        gemini_config_dir=gemini_config_dir,
        agents_dir=agents_dir,
    )

    api_key = str(classifier_cfg.get("apiKey") or "")
    plugins_on = sum(1 for p in plugins_out if p["enabled"])
    plugins_off = len(plugins_out) - plugins_on
    mcps_on = sum(1 for m in standalone_mcps if not m["disabled"]) + sum(1 for m in bundled_mcps if m["enabled"])
    mcps_total = len(standalone_mcps) + len(bundled_mcps)
    skills_on = len(standalone_skills) + sum(1 for s in bundled_skills if s["enabled"])
    skills_total = len(standalone_skills) + len(bundled_skills)

    update_cfg = persisted_cfg.get("update", {}) if isinstance(persisted_cfg.get("update"), dict) else {}
    eff_update_cfg = effective_cfg.get("update", {}) if isinstance(effective_cfg.get("update"), dict) else {}
    disk_ver = get_disk_plugin_version(Path(__file__).resolve().parent.parent)

    return {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "pluginVersion": PLUGIN_VERSION,
        "diskPluginVersion": disk_ver,
        "reloadRequired": disk_ver != PLUGIN_VERSION,
        "discoverySource": inv["source"],
        "workspacePaths": resolved_ws,
        "agyAvailable": find_agy_binary() is not None,
        "notice": notice,
        "noticeLevel": notice_level,
        "update": {
            "repo": str(update_cfg.get("repo") or DEFAULT_UPDATE_REPO),
            "channel": str(update_cfg.get("channel") or "auto"),
            "autoCheckOnOpen": bool(update_cfg.get("autoCheckOnOpen", True)),
        },
        "effectiveUpdate": {
            "repo": str(eff_update_cfg.get("repo") or DEFAULT_UPDATE_REPO),
            "channel": str(eff_update_cfg.get("channel") or "auto"),
            "autoCheckOnOpen": bool(eff_update_cfg.get("autoCheckOnOpen", True)),
        },
        "summary": {
            "pluginsTotal": len(plugins_out),
            "pluginsOn": plugins_on,
            "pluginsOff": plugins_off,
            "mcpsTotal": mcps_total,
            "mcpsOn": mcps_on,
            "mcpsOff": mcps_total - mcps_on,
            "skillsTotal": skills_total,
            "skillsOn": skills_on,
            "skillsOff": skills_total - skills_on,
        },
        "plugins": plugins_out,
        "standaloneMcps": standalone_mcps,
        "bundledMcps": bundled_mcps,
        "bundledSkills": bundled_skills,
        "standaloneSkills": standalone_skills,
        "config": {
            "configPath": str(config_path or get_config_path()),
            "mode": persisted_cfg.get("mode", "auto"),
            "effectiveMode": eff_mode,
            "effectiveProvider": eff_provider,
            "envOverrides": env_overrides,
            "native": {
                "refreshIntervalSteps": int(native_cfg.get("refreshIntervalSteps", 20)),
                "includeBuiltin": eff_include_builtin,
            },
            "classifier": {
                "provider": classifier_cfg.get("provider", "auto"),
                "apiKeySet": bool(api_key),
                "apiKeyMasked": _mask_secret(api_key),
                "baseUrl": classifier_cfg.get("baseUrl", ""),
                "model": classifier_cfg.get("model", ""),
                "ollamaUrl": classifier_cfg.get("ollamaUrl", ""),
                "ollamaModel": classifier_cfg.get("ollamaModel", ""),
                "confidenceThreshold": float(classifier_cfg.get("confidenceThreshold", 0.72)),
                "renderUserMarkdown": bool(classifier_cfg.get("renderUserMarkdown", True)),
                "fallbackToNativeOnError": bool(classifier_cfg.get("fallbackToNativeOnError", True)),
            },
            "guard": {
                "enabled": bool(guard_cfg.get("enabled", True)),
            },
            "excludeDirs": sorted(exclude_dirs),
            "excludeMcps": sorted(exclude_mcps),
        },
    }
