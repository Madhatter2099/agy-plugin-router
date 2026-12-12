"""Dashboard snapshot aggregation and sanctioned toggle controls for Plugin Router."""

from __future__ import annotations

import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lib.config import get_config_path, load_config, resolve_runtime_mode, save_config
from lib.inventory import (
    discover_plugins,
    discover_standalone_mcps,
    discover_standalone_skills,
)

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
    """Include or exclude a plugin directory in Plugin Router's excludeDirs list."""
    cleaned = (plugin_dir or "").strip()
    if not cleaned or not PLUGIN_DIR_RE.match(cleaned):
        return {"ok": False, "error": f"无效插件目录标识: {plugin_dir!r}"}
    if cleaned == "agy-plugin-router":
        return {"ok": False, "error": "Plugin Router 自身不参与按需路由列表。"}

    cfg = load_config(config_path)
    exclude_set = set(cfg.get("excludeDirs") or []) | {"agy-plugin-router"}
    if routed:
        exclude_set.discard(cleaned)
    else:
        exclude_set.add(cleaned)
    cfg["excludeDirs"] = sorted(exclude_set)
    save_config(cfg, config_path)
    return {"ok": True, "pluginDir": cleaned, "routed": routed, "excludeDirs": cfg["excludeDirs"]}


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
            name, target, state_word = m.group(1), m.group(2), (m.group(3) or "").lower()
            parsed.append(
                {
                    "name": name,
                    "scope": "global",
                    "transport": "http" if target.startswith(("http://", "https://")) else "stdio",
                    "target": target[:100],
                    "disabled": state_word == "disabled",
                    "configPath": "~/.gemini/config/mcp_config.json",
                    "canToggle": True,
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
) -> dict[str, Any]:
    """Collect live plugins, bundled/standalone MCPs, skills, and masked router config."""
    cfg = load_config(config_path)
    native_cfg = cfg.get("native", {}) if isinstance(cfg.get("native"), dict) else {}
    classifier_cfg = cfg.get("classifier", {}) if isinstance(cfg.get("classifier"), dict) else {}
    guard_cfg = cfg.get("guard", {}) if isinstance(cfg.get("guard"), dict) else {}

    eff_include_builtin = bool(native_cfg.get("includeBuiltin", False)) if include_builtin is None else bool(include_builtin)
    eff_mode, eff_provider = resolve_runtime_mode(cfg)
    exclude_dirs = set(cfg.get("excludeDirs") or []) | {"agy-plugin-router"}

    inv = discover_plugins(
        workspace_paths=workspace_paths,
        include_builtin=eff_include_builtin,
        exclude_dirs=[],
        gemini_config_dir=gemini_config_dir,
        include_self=True,
    )

    plugins_out: list[dict[str, Any]] = []
    bundled_mcps: list[dict[str, Any]] = []
    bundled_skills: list[dict[str, Any]] = []

    for p in inv["all"]:
        p_dir = p["dir"]
        is_self = p_dir == "agy-plugin-router"
        is_builtin = bool(p.get("isBuiltin", False))
        enabled = not bool(p.get("disabled", False))
        routed = (not is_self) and (p_dir not in exclude_dirs)
        can_toggle = (not is_self) and (not is_builtin)

        plugins_out.append(
            {
                "dir": p_dir,
                "name": p["name"],
                "displayName": p["displayName"],
                "description": p.get("description", ""),
                "enabled": enabled,
                "isBuiltin": is_builtin,
                "isGlobal": bool(p.get("isGlobal", True)),
                "isSelf": is_self,
                "canToggle": can_toggle,
                "routed": routed,
                "mcpCount": int(p.get("mcpCount", 0)),
                "mcpNames": list(p.get("mcpNames") or []),
                "skillCount": int(p.get("skillCount", 0)),
                "skillNames": list(p.get("skillNames") or []),
                "customizationLink": f"customization://{p_dir}",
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
                    "customizationLink": f"customization://{p_dir}",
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
                    "customizationLink": f"customization://{p_dir}",
                }
            )

    standalone_mcps = discover_standalone_mcps(workspace_paths=workspace_paths, gemini_config_dir=gemini_config_dir)
    if gemini_config_dir is None:
        standalone_mcps = _reconcile_mcp_via_cli(standalone_mcps)

    standalone_skills = discover_standalone_skills(
        workspace_paths=workspace_paths,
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

    return {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "discoverySource": inv["source"],
        "agyAvailable": find_agy_binary() is not None,
        "notice": notice,
        "noticeLevel": notice_level,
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
            "mode": cfg.get("mode", "auto"),
            "effectiveMode": eff_mode,
            "effectiveProvider": eff_provider,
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
        },
    }
