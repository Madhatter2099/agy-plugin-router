#!/usr/bin/env python3
"""Zero-dependency Stdio MCP App server for Plugin Router Control Center."""

from __future__ import annotations

import copy
import json
import math
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib import DEFAULT_UPDATE_REPO, PLUGIN_VERSION
from lib.config import (
    DEFAULT_CONFIG,
    REPO_RE,
    ConfigReadError,
    load_effective_config,
    update_persisted_config,
)
from lib.controls import (
    collect_dashboard_snapshot,
    resolve_workspace_paths,
    toggle_mcp_routing,
    toggle_plugin,
    toggle_plugin_routing,
    toggle_standalone_mcp,
)
from lib.updater import apply_update, check_for_updates
from scripts.pre_invocation import run_pre_invocation

APP_URI = "ui://plugin-router/dashboard.html"
DEFAULT_HTML_PATH = PLUGIN_ROOT / "ui" / "dist" / "dashboard.html"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"


def _load_html_bundle() -> str:
    html_path = Path(os.environ.get("AGY_ROUTER_APP_HTML", str(DEFAULT_HTML_PATH)))
    if html_path.is_file():
        return html_path.read_text(encoding="utf-8")
    return (
        "<!doctype html><html><body>"
        "<h3>Plugin Router UI bundle not found</h3>"
        "<p>Run <code>npm install && npm run build</code> inside <code>ui/</code>.</p>"
        "</body></html>"
    )


def _format_summary_text(snapshot: dict[str, Any]) -> str:
    s = snapshot.get("summary", {})
    c = snapshot.get("config", {})
    ver = snapshot.get("pluginVersion") or PLUGIN_VERSION
    ui_mode = "UI" if snapshot.get("clientSupportsUi") else "CLI-only"
    lines = [
        f"Plugin Router Control Center v{ver} ({c.get('effectiveMode', 'native')} / {c.get('effectiveProvider', 'none')} | {ui_mode})",
        f"Plugins: {s.get('pluginsOn', 0)} ON / {s.get('pluginsOff', 0)} OFF (total {s.get('pluginsTotal', 0)})",
        f"MCP Servers: {s.get('mcpsOn', 0)} ON / {s.get('mcpsOff', 0)} OFF (total {s.get('mcpsTotal', 0)})",
        f"Skills: {s.get('skillsOn', 0)} active / {s.get('skillsOff', 0)} inactive (total {s.get('skillsTotal', 0)})",
    ]
    if snapshot.get("reloadRequired"):
        lines.append(
            f"Reload required: running v{ver}, installed v{snapshot.get('diskPluginVersion') or ver}."
        )
    if not snapshot.get("clientSupportsUi"):
        lines.append(
            "Non-UI MCP client detected: app-only mutation tools are disabled; use Antigravity Desktop UI or scripts/cli.py."
        )
        if snapshot.get("clientCapSummary"):
            lines.append(f"Client handshake: {snapshot['clientCapSummary']}")
    if snapshot.get("notice"):
        lines.append(f"Notice: {snapshot['notice']}")
    return "\n".join(lines)


def _tool_ok(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": _format_summary_text(snapshot)}],
        "structuredContent": snapshot,
        "isError": False,
    }


def _tool_err(message: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"ok": False, "error": message}
    if extra:
        payload.update(extra)
    return {
        "content": [{"type": "text", "text": message}],
        "structuredContent": payload,
        "isError": True,
    }


class InvalidParamsError(Exception):
    """Raised when tool arguments fail strict schema/type validation."""


def _require_str(args: dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise InvalidParamsError(f"Parameter '{key}' must be a non-empty string")
    return val.strip()


def _require_bool(args: dict[str, Any], key: str) -> bool:
    val = args.get(key)
    if not isinstance(val, bool):
        raise InvalidParamsError(f"Parameter '{key}' must be a boolean")
    return val


def _optional_bool(args: dict[str, Any], key: str) -> bool | None:
    if key not in args:
        return None
    val = args.get(key)
    if not isinstance(val, bool):
        raise InvalidParamsError(f"Parameter '{key}' must be a boolean")
    return val


def _optional_workspace_paths(args: dict[str, Any]) -> list[str] | None:
    if "workspace_paths" not in args:
        return None
    raw = args.get("workspace_paths")
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise InvalidParamsError("Parameter 'workspace_paths' must be an array of strings")
    return resolve_workspace_paths(raw)


def _tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "open_plugin_router",
            "title": "Plugin Router",
            "description": (
                "Open the Plugin Router Control Center dashboard to manage installed plugins, "
                "standalone & plugin-bundled MCP servers, skills, routing inclusion, and Mode A/B settings."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_builtin": {
                        "type": "boolean",
                        "description": "Optional flag to include built-in Antigravity plugins.",
                    },
                    "workspace_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional workspace paths to inspect project-scoped plugins, MCPs, and skills.",
                    },
                },
                "additionalProperties": False,
            },
            "_meta": {
                "ui": {"resourceUri": APP_URI},
                "com.google.antigravity/ui": {
                    "entrypoints": [
                        {"type": "aux_pane", "title": "Plugin Router"},
                        {"type": "global", "title": "Plugin Router"},
                    ]
                },
            },
        },
        {
            "name": "router_get_snapshot",
            "title": "Get Plugin Router Snapshot",
            "description": "App-only snapshot refresh.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_builtin": {"type": "boolean"},
                    "workspace_paths": {"type": "array", "items": {"type": "string"}},
                },
                "additionalProperties": False,
            },
            "_meta": {"ui": {"visibility": ["app"]}},
        },
        {
            "name": "router_toggle_plugin",
            "title": "Toggle Plugin",
            "description": "App-only plugin enable/disable via agy CLI.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plugin_dir": {"type": "string"},
                    "enabled": {"type": "boolean"},
                    "include_builtin": {"type": "boolean"},
                    "workspace_paths": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["plugin_dir", "enabled"],
                "additionalProperties": False,
            },
            "_meta": {"ui": {"visibility": ["app"]}},
        },
        {
            "name": "router_toggle_mcp",
            "title": "Toggle Standalone MCP",
            "description": "App-only standalone MCP enable/disable via agy CLI.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "server_name": {"type": "string"},
                    "enabled": {"type": "boolean"},
                    "include_builtin": {"type": "boolean"},
                    "workspace_paths": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["server_name", "enabled"],
                "additionalProperties": False,
            },
            "_meta": {"ui": {"visibility": ["app"]}},
        },
        {
            "name": "router_toggle_routing",
            "title": "Toggle Plugin Routing",
            "description": "App-only toggle for whether a plugin is included in on-demand routing.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plugin_dir": {"type": "string"},
                    "routed": {"type": "boolean"},
                    "include_builtin": {"type": "boolean"},
                    "workspace_paths": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["plugin_dir", "routed"],
                "additionalProperties": False,
            },
            "_meta": {"ui": {"visibility": ["app"]}},
        },
        {
            "name": "router_toggle_mcp_routing",
            "title": "Toggle Standalone MCP Routing",
            "description": "App-only toggle for whether a standalone MCP server is included in on-demand routing.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "server_name": {"type": "string"},
                    "routed": {"type": "boolean"},
                    "include_builtin": {"type": "boolean"},
                    "workspace_paths": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["server_name", "routed"],
                "additionalProperties": False,
            },
            "_meta": {"ui": {"visibility": ["app"]}},
        },
        {
            "name": "router_save_config",
            "title": "Save Router Config",
            "description": "App-only save for Plugin Router settings.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string"},
                    "provider": {"type": "string"},
                    "api_key": {"type": "string"},
                    "clear_api_key": {"type": "boolean"},
                    "base_url": {"type": "string"},
                    "model": {"type": "string"},
                    "ollama_url": {"type": "string"},
                    "ollama_model": {"type": "string"},
                    "confidence_threshold": {"type": "number"},
                    "refresh_interval_steps": {"type": "integer"},
                    "render_user_markdown": {"type": "boolean"},
                    "guard_enabled": {"type": "boolean"},
                    "include_builtin": {"type": "boolean"},
                    "update_repo": {"type": "string"},
                    "update_channel": {"type": "string"},
                    "update_auto_check": {"type": "boolean"},
                    "reset": {"type": "boolean"},
                    "workspace_paths": {"type": "array", "items": {"type": "string"}},
                },
                "additionalProperties": False,
            },
            "_meta": {"ui": {"visibility": ["app"]}},
        },
        {
            "name": "router_test_prompt",
            "title": "Dry-Run Prompt Routing",
            "description": "App-only dry-run routing test against live disabled plugins & MCPs.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string"},
                    "mode": {"type": "string"},
                    "workspace_paths": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["prompt"],
                "additionalProperties": False,
            },
            "_meta": {"ui": {"visibility": ["app"]}},
        },
        {
            "name": "router_check_update",
            "title": "Check GitHub Update",
            "description": "App-only check for newer Plugin Router releases or main branch updates on GitHub.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "force": {"type": "boolean"},
                    "channel": {"type": "string"},
                    "workspace_paths": {"type": "array", "items": {"type": "string"}},
                },
                "additionalProperties": False,
            },
            "_meta": {"ui": {"visibility": ["app"]}},
        },
        {
            "name": "router_apply_update",
            "title": "Apply GitHub Update",
            "description": "App-only safe download, strict validation, and atomic installation of Plugin Router update.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "channel": {"type": "string"},
                    "force_reinstall": {"type": "boolean"},
                    "expected_version": {"type": "string"},
                    "expected_repo": {"type": "string"},
                    "expected_channel": {"type": "string"},
                    "workspace_paths": {"type": "array", "items": {"type": "string"}},
                },
                "additionalProperties": False,
            },
            "_meta": {"ui": {"visibility": ["app"]}},
        },
    ]


_TOOL_DEF_MAP = {t["name"]: t for t in _tool_definitions()}
_DEFAULT_SESSION: dict[str, Any] = {"clientSupportsUi": False}


def _client_supports_mcp_apps_ui(params: dict[str, Any]) -> bool:
    caps = params.get("capabilities")
    if not isinstance(caps, dict):
        return False
    for ext_key in ("extensions", "experimental"):
        ext_map = caps.get(ext_key)
        if isinstance(ext_map, dict):
            if "io.modelcontextprotocol/ui" in ext_map or "com.google.antigravity/ui" in ext_map:
                return True
    return False


def _summarize_client_caps(params: dict[str, Any]) -> str:
    cinfo = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
    cname = str(cinfo.get("name") or "unknown")
    caps = params.get("capabilities") if isinstance(params.get("capabilities"), dict) else {}
    cap_keys = sorted(str(k) for k in caps.keys())
    ext = caps.get("extensions") if isinstance(caps.get("extensions"), dict) else {}
    exp = caps.get("experimental") if isinstance(caps.get("experimental"), dict) else {}
    parts = [f"client={cname}", f"caps={','.join(cap_keys) or 'none'}"]
    if ext:
        parts.append(f"ext={','.join(sorted(str(k) for k in ext.keys()))}")
    if exp:
        parts.append(f"exp={','.join(sorted(str(k) for k in exp.keys()))}")
    return "; ".join(parts)


def _validate_known_properties(name: str, args: dict[str, Any]) -> None:
    tool_def = _TOOL_DEF_MAP.get(name)
    if not tool_def:
        raise KeyError(name)
    schema = tool_def.get("inputSchema", {})
    if schema.get("additionalProperties") is False:
        allowed = set((schema.get("properties") or {}).keys())
        unknown = sorted(set(args.keys()) - allowed)
        if unknown:
            raise InvalidParamsError(f"Unknown parameter(s) for '{name}': {', '.join(unknown)}")


def _handle_tool_call(name: str, args: dict[str, Any], session: dict[str, Any] | None = None) -> dict[str, Any]:
    _validate_known_properties(name, args)
    inc_flag = _optional_bool(args, "include_builtin")
    ws_paths = _optional_workspace_paths(args)
    client_supports_ui = bool((session or {}).get("clientSupportsUi", False))

    if name in {"open_plugin_router", "router_get_snapshot"}:
        snap = collect_dashboard_snapshot(workspace_paths=ws_paths, include_builtin=inc_flag)
        snap["clientSupportsUi"] = client_supports_ui
        if not client_supports_ui and (session or {}).get("clientCapSummary"):
            snap["clientCapSummary"] = str((session or {})["clientCapSummary"])
        return _tool_ok(snap)

    if name == "router_toggle_plugin":
        p_dir = _require_str(args, "plugin_dir")
        target_enabled = _require_bool(args, "enabled")
        pre_snap = collect_dashboard_snapshot(workspace_paths=ws_paths, include_builtin=inc_flag)
        pre_snap["clientSupportsUi"] = client_supports_ui
        matched_pre = next((p for p in pre_snap.get("plugins", []) if p["dir"] == p_dir), None)
        if matched_pre is None or not matched_pre.get("canToggle"):
            msg = str((matched_pre or {}).get("toggleBlockedReason") or f"未发现或不可切换的插件：{p_dir}")
            pre_snap["notice"] = msg
            pre_snap["noticeLevel"] = "warning"
            return _tool_err(msg, pre_snap)

        res = toggle_plugin(p_dir, target_enabled)
        if not res.get("ok"):
            snap = collect_dashboard_snapshot(
                workspace_paths=ws_paths,
                include_builtin=inc_flag,
                notice=str(res.get("error") or "切换插件状态失败"),
                notice_level="error",
            )
            snap["clientSupportsUi"] = client_supports_ui
            return _tool_err(str(res.get("error") or "切换插件状态失败"), snap)

        snap = collect_dashboard_snapshot(workspace_paths=ws_paths, include_builtin=inc_flag)
        snap["clientSupportsUi"] = client_supports_ui
        matched = next((p for p in snap.get("plugins", []) if p["dir"] == p_dir), None)
        action_label = "开启" if target_enabled else "关闭"
        if matched is None:
            snap["toggleStatus"] = "missing"
            snap["notice"] = f"已执行 CLI 切换 `{p_dir}`，但重扫未发现该插件，请检查目标目录或内置筛选开关。"
            snap["noticeLevel"] = "warning"
        elif matched["enabled"] != target_enabled:
            snap["toggleStatus"] = "pending_reload"
            snap["notice"] = (
                f"已执行 `agy plugin {'enable' if target_enabled else 'disable'} {p_dir}`，"
                "但当前生效状态尚未变更，请点击刷新或在 Customizations 页面确认。"
            )
            snap["noticeLevel"] = "warning"
        else:
            snap["toggleStatus"] = "confirmed"
            snap["notice"] = f"已{action_label}插件：{matched['displayName']}（{p_dir}）"
            snap["noticeLevel"] = "success"
        return _tool_ok(snap)

    if name == "router_toggle_mcp":
        srv_name = _require_str(args, "server_name")
        target_enabled = _require_bool(args, "enabled")
        pre_snap = collect_dashboard_snapshot(workspace_paths=ws_paths, include_builtin=inc_flag)
        pre_snap["clientSupportsUi"] = client_supports_ui
        matching_entries = [m for m in pre_snap.get("standaloneMcps", []) if m["name"] == srv_name]
        global_entry = next((m for m in matching_entries if m.get("scope") == "global"), None)
        if not matching_entries:
            msg = f"未发现可切换的独立 MCP：{srv_name}"
            pre_snap["notice"] = msg
            pre_snap["noticeLevel"] = "warning"
            return _tool_err(msg, pre_snap)
        if global_entry is None or not global_entry.get("canToggle"):
            msg = str(
                (matching_entries[0] or {}).get("toggleBlockedReason")
                or f"工作区级独立 MCP `{srv_name}` 暂不支持通过 agy CLI 切换，请在项目 `.agents/mcp_config.json` 中修改。"
            )
            pre_snap["notice"] = msg
            pre_snap["noticeLevel"] = "warning"
            return _tool_err(msg, pre_snap)

        res = toggle_standalone_mcp(srv_name, target_enabled)
        if not res.get("ok"):
            snap = collect_dashboard_snapshot(
                workspace_paths=ws_paths,
                include_builtin=inc_flag,
                notice=str(res.get("error") or "切换 MCP 状态失败"),
                notice_level="error",
            )
            snap["clientSupportsUi"] = client_supports_ui
            return _tool_err(str(res.get("error") or "切换 MCP 状态失败"), snap)

        snap = collect_dashboard_snapshot(workspace_paths=ws_paths, include_builtin=inc_flag)
        snap["clientSupportsUi"] = client_supports_ui
        matched = next(
            (m for m in snap.get("standaloneMcps", []) if m["name"] == srv_name and m.get("scope") == "global"),
            None,
        )
        action_label = "启用" if target_enabled else "停用"
        if matched is None:
            snap["toggleStatus"] = "missing"
            snap["notice"] = f"已执行 CLI 切换独立 MCP `{srv_name}`，但重扫未在全局配置文件中发现该条目。"
            snap["noticeLevel"] = "warning"
        elif bool(not matched["disabled"]) != target_enabled:
            snap["toggleStatus"] = "pending_reload"
            snap["notice"] = (
                f"已执行 `agy mcp {'enable' if target_enabled else 'disable'} {srv_name}`，"
                "重扫状态仍未变更，请检查宿主状态或工作区配置覆盖。"
            )
            snap["noticeLevel"] = "warning"
        else:
            snap["toggleStatus"] = "confirmed"
            snap["notice"] = f"已{action_label}全局独立 MCP：{srv_name}"
            snap["noticeLevel"] = "success"
        return _tool_ok(snap)

    if name == "router_toggle_routing":
        p_dir = _require_str(args, "plugin_dir")
        routed = _require_bool(args, "routed")
        try:
            res = toggle_plugin_routing(p_dir, routed)
        except ConfigReadError as exc:
            return _tool_err(str(exc))
        if not res.get("ok"):
            return _tool_err(str(res.get("error") or "更新按需路由配置失败"))
        notice = f"已将插件 {p_dir} {'纳入' if routed else '排除出'}按需路由。"
        snap = collect_dashboard_snapshot(
            workspace_paths=ws_paths,
            include_builtin=inc_flag,
            notice=notice,
            notice_level="success",
        )
        snap["clientSupportsUi"] = client_supports_ui
        return _tool_ok(snap)

    if name == "router_toggle_mcp_routing":
        srv_name = _require_str(args, "server_name")
        routed = _require_bool(args, "routed")
        try:
            res = toggle_mcp_routing(srv_name, routed)
        except ConfigReadError as exc:
            return _tool_err(str(exc))
        if not res.get("ok"):
            return _tool_err(str(res.get("error") or "更新独立 MCP 路由配置失败"))
        notice = f"已将独立 MCP {srv_name} {'纳入' if routed else '排除出'}按需路由。"
        snap = collect_dashboard_snapshot(
            workspace_paths=ws_paths,
            include_builtin=inc_flag,
            notice=notice,
            notice_level="success",
        )
        snap["clientSupportsUi"] = client_supports_ui
        return _tool_ok(snap)

    if name == "router_save_config":
        reset_flag = _optional_bool(args, "reset")
        clear_key_flag = _optional_bool(args, "clear_api_key")
        render_md_flag = _optional_bool(args, "render_user_markdown")
        guard_flag = _optional_bool(args, "guard_enabled")
        auto_check_flag = _optional_bool(args, "update_auto_check")

        validated_updates: dict[str, Any] = {}
        if "mode" in args:
            if not isinstance(args.get("mode"), str):
                raise InvalidParamsError("Parameter 'mode' must be a string")
            mode = args["mode"].strip().lower()
            if mode not in {"auto", "native", "classifier"}:
                raise InvalidParamsError("Parameter 'mode' must be auto, native, or classifier")
            validated_updates["mode"] = mode

        if "provider" in args:
            if not isinstance(args.get("provider"), str):
                raise InvalidParamsError("Parameter 'provider' must be a string")
            provider = args["provider"].strip().lower()
            if provider not in {"auto", "gemini", "openai", "ollama"}:
                raise InvalidParamsError("Parameter 'provider' must be auto, gemini, openai, or ollama")
            validated_updates["provider"] = provider

        if "api_key" in args and not isinstance(args.get("api_key"), str):
            raise InvalidParamsError("Parameter 'api_key' must be a string")
        new_api_key = str(args.get("api_key") or "").strip() if "api_key" in args else ""
        if clear_key_flag is True and new_api_key:
            raise InvalidParamsError("Cannot combine 'clear_api_key=true' with a non-empty 'api_key'")

        for arg_k in ("base_url", "model", "ollama_url", "ollama_model"):
            if arg_k in args:
                if not isinstance(args[arg_k], str):
                    raise InvalidParamsError(f"Parameter '{arg_k}' must be a string")
                validated_updates[arg_k] = args[arg_k].strip()

        if "confidence_threshold" in args:
            raw_thr = args["confidence_threshold"]
            if isinstance(raw_thr, bool) or not isinstance(raw_thr, (int, float)):
                raise InvalidParamsError("Parameter 'confidence_threshold' must be numeric")
            try:
                val = float(raw_thr)
            except (TypeError, ValueError, OverflowError):
                raise InvalidParamsError("Parameter 'confidence_threshold' must be numeric")
            if not math.isfinite(val):
                raise InvalidParamsError("Parameter 'confidence_threshold' must be finite")
            validated_updates["confidence_threshold"] = round(min(1.0, max(0.0, val)), 2)

        if "refresh_interval_steps" in args:
            raw_steps = args["refresh_interval_steps"]
            if isinstance(raw_steps, bool) or not isinstance(raw_steps, int):
                raise InvalidParamsError("Parameter 'refresh_interval_steps' must be an integer")
            validated_updates["refresh_interval_steps"] = max(1, raw_steps)

        if "update_repo" in args:
            if not isinstance(args["update_repo"], str):
                raise InvalidParamsError("Parameter 'update_repo' must be a string")
            repo_val = args["update_repo"].strip() or DEFAULT_UPDATE_REPO
            if not REPO_RE.match(repo_val):
                raise InvalidParamsError("Parameter 'update_repo' must use owner/repo format")
            validated_updates["update_repo"] = repo_val

        if "update_channel" in args:
            if not isinstance(args["update_channel"], str):
                raise InvalidParamsError("Parameter 'update_channel' must be a string")
            ch_val = args["update_channel"].strip().lower()
            if ch_val not in {"auto", "release", "main"}:
                raise InvalidParamsError("Parameter 'update_channel' must be auto, release, or main")
            validated_updates["update_channel"] = ch_val

        if reset_flag is True:
            update_persisted_config(lambda _old: copy.deepcopy(DEFAULT_CONFIG), allow_corrupt_overwrite=True)
            snap = collect_dashboard_snapshot(
                workspace_paths=ws_paths,
                include_builtin=inc_flag,
                notice="已重置 Plugin Router 持久化配置为默认值。",
                notice_level="success",
            )
            snap["clientSupportsUi"] = client_supports_ui
            return _tool_ok(snap)

        def _mutate_persisted(cfg: dict[str, Any]) -> dict[str, Any]:
            if "mode" in validated_updates:
                cfg["mode"] = validated_updates["mode"]
            if "provider" in validated_updates:
                cfg["classifier"]["provider"] = validated_updates["provider"]
            if clear_key_flag is True:
                cfg["classifier"]["apiKey"] = ""
            elif new_api_key:
                cfg["classifier"]["apiKey"] = new_api_key

            for arg_k, cfg_k in (
                ("base_url", "baseUrl"),
                ("model", "model"),
                ("ollama_url", "ollamaUrl"),
                ("ollama_model", "ollamaModel"),
            ):
                if arg_k in validated_updates:
                    cfg["classifier"][cfg_k] = validated_updates[arg_k]

            if "confidence_threshold" in validated_updates:
                cfg["classifier"]["confidenceThreshold"] = validated_updates["confidence_threshold"]
            if "refresh_interval_steps" in validated_updates:
                cfg["native"]["refreshIntervalSteps"] = validated_updates["refresh_interval_steps"]
            if render_md_flag is not None:
                cfg["classifier"]["renderUserMarkdown"] = render_md_flag
            if guard_flag is not None:
                cfg["guard"]["enabled"] = guard_flag
            if inc_flag is not None:
                cfg["native"]["includeBuiltin"] = inc_flag
            if "update_repo" in validated_updates:
                cfg.setdefault("update", {})["repo"] = validated_updates["update_repo"]
            if "update_channel" in validated_updates:
                cfg.setdefault("update", {})["channel"] = validated_updates["update_channel"]
            if auto_check_flag is not None:
                cfg.setdefault("update", {})["autoCheckOnOpen"] = auto_check_flag
            return cfg

        try:
            update_persisted_config(_mutate_persisted)
        except ConfigReadError as exc:
            return _tool_err(str(exc))
        snap = collect_dashboard_snapshot(
            workspace_paths=ws_paths,
            include_builtin=inc_flag,
            notice="已保存 Plugin Router 持久化配置。",
            notice_level="success",
        )
        snap["clientSupportsUi"] = client_supports_ui
        return _tool_ok(snap)

    if name == "router_test_prompt":
        prompt = _require_str(args, "prompt")
        cfg = load_effective_config()
        if "mode" in args:
            if not isinstance(args.get("mode"), str):
                raise InvalidParamsError("Parameter 'mode' must be a string")
            override_mode = args["mode"].strip().lower()
            if override_mode:
                if override_mode not in {"auto", "native", "classifier"}:
                    raise InvalidParamsError("Parameter 'mode' must be auto, native, or classifier")
                cfg["mode"] = override_mode

        effective_ws = resolve_workspace_paths(ws_paths)
        with tempfile.TemporaryDirectory(prefix="agy_router_ui_test_") as tmp_dir:
            payload = {
                "conversationId": "ui-dry-run",
                "workspacePaths": effective_ws,
                "artifactDirectoryPath": tmp_dir,
                "invocationNum": 0,
                "initialNumSteps": 0,
                "lastUserInput": prompt,
            }
            hook_out, meta = run_pre_invocation(payload, cfg=cfg)

        result = {"ok": True, "meta": meta, "hookOutput": hook_out}
        return {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
            "structuredContent": result,
            "isError": False,
        }

    if name == "router_check_update":
        force = bool(_optional_bool(args, "force") or False)
        ch_override = ""
        if "channel" in args:
            if not isinstance(args.get("channel"), str):
                raise InvalidParamsError("Parameter 'channel' must be a string")
            ch_override = args["channel"].strip().lower()
            if ch_override and ch_override not in {"auto", "release", "main"}:
                raise InvalidParamsError("Parameter 'channel' must be auto, release, or main")
        eff_cfg = load_effective_config()
        upd_cfg = eff_cfg.get("update", {}) if isinstance(eff_cfg.get("update"), dict) else {}
        res = check_for_updates(
            repo=str(upd_cfg.get("repo") or DEFAULT_UPDATE_REPO),
            channel=ch_override or str(upd_cfg.get("channel") or "auto"),
            force=force,
            plugin_root=PLUGIN_ROOT,
        )
        return {
            "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
            "structuredContent": res,
            "isError": not bool(res.get("ok")),
        }

    if name == "router_apply_update":
        force_reinstall = bool(_optional_bool(args, "force_reinstall") or False)
        ch_override = ""
        if "channel" in args:
            if not isinstance(args.get("channel"), str):
                raise InvalidParamsError("Parameter 'channel' must be a string")
            ch_override = args["channel"].strip().lower()
            if ch_override and ch_override not in {"auto", "release", "main"}:
                raise InvalidParamsError("Parameter 'channel' must be auto, release, or main")
        for opt_k in ("expected_version", "expected_repo", "expected_channel"):
            if opt_k in args and not isinstance(args.get(opt_k), str):
                raise InvalidParamsError(f"Parameter '{opt_k}' must be a string")

        eff_cfg = load_effective_config()
        upd_cfg = eff_cfg.get("update", {}) if isinstance(eff_cfg.get("update"), dict) else {}
        res = apply_update(
            repo=str(upd_cfg.get("repo") or DEFAULT_UPDATE_REPO),
            channel=ch_override or str(upd_cfg.get("channel") or "auto"),
            force_reinstall=force_reinstall,
            expected_version=str(args.get("expected_version") or ""),
            expected_repo=str(args.get("expected_repo") or ""),
            expected_channel=str(args.get("expected_channel") or ""),
            plugin_root=PLUGIN_ROOT,
        )
        return {
            "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
            "structuredContent": res,
            "isError": not bool(res.get("ok")),
        }

    raise KeyError(name)


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _is_valid_req_id(req_id: Any) -> bool:
    return not isinstance(req_id, bool) and isinstance(req_id, (str, int))


def handle_rpc_request(req: dict[str, Any], session: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 request with strict validation and UI capability gating."""
    active_session = session if session is not None else _DEFAULT_SESSION
    has_id = "id" in req
    req_id = req.get("id")
    err_id = req_id if (has_id and _is_valid_req_id(req_id)) else None

    if req.get("jsonrpc") != "2.0":
        return _rpc_error(err_id, -32600, "Invalid Request: jsonrpc must be '2.0'")

    method = req.get("method")
    if not isinstance(method, str) or not method:
        return _rpc_error(err_id, -32600, "Invalid Request: method must be a non-empty string")

    raw_params = req.get("params")
    if "params" in req and not isinstance(raw_params, dict):
        if not has_id:
            return None
        return _rpc_error(err_id, -32602, "Invalid params: expected JSON object")
    params = raw_params or {}

    if not has_id:
        return None

    if not _is_valid_req_id(req_id):
        return _rpc_error(None, -32600, "Invalid Request: request id must be a non-null string or integer")

    if method == "initialize":
        client_proto = str(params.get("protocolVersion") or "")
        negotiated = client_proto if client_proto in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
        active_session["clientSupportsUi"] = _client_supports_mcp_apps_ui(params)
        active_session["clientCapSummary"] = _summarize_client_caps(params)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                },
                "serverInfo": {
                    "name": "agy-plugin-router",
                    "version": PLUGIN_VERSION,
                },
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        all_tools = _tool_definitions()
        if active_session.get("clientSupportsUi"):
            tools_out = all_tools
        else:
            tools_out = [t for t in all_tools if t["name"] == "open_plugin_router"]
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": tools_out},
        }

    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return _rpc_error(req_id, -32602, "Invalid params: 'name' must be a non-empty string")
        if tool_name not in _TOOL_DEF_MAP:
            return _rpc_error(req_id, -32602, f"Unknown tool: {tool_name}")
        if tool_name != "open_plugin_router" and not active_session.get("clientSupportsUi"):
            return _rpc_error(
                req_id,
                -32602,
                f"Tool '{tool_name}' is app-only and disabled for non-UI MCP clients; use Antigravity Desktop UI or scripts/cli.py.",
            )
        raw_args = params.get("arguments")
        if "arguments" in params and not isinstance(raw_args, dict):
            return _rpc_error(req_id, -32602, "Invalid params: 'arguments' must be an object")
        args = raw_args or {}
        try:
            res = _handle_tool_call(tool_name, args, session=active_session)
        except InvalidParamsError as exc:
            return _rpc_error(req_id, -32602, str(exc))
        except Exception as exc:
            return _rpc_error(req_id, -32603, f"Internal error: {exc}")
        return {"jsonrpc": "2.0", "id": req_id, "result": res}

    if method == "resources/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "resources": [
                    {
                        "uri": APP_URI,
                        "name": "Plugin Router Control Center",
                        "description": "Interactive dashboard for plugins, MCP servers, skills, and routing settings.",
                        "mimeType": "text/html;profile=mcp-app",
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        }

    if method == "resources/read":
        uri = params.get("uri")
        if not isinstance(uri, str) or uri != APP_URI:
            return _rpc_error(req_id, -32602, f"Resource not found: {uri!r}")
        html_text = _load_html_bundle()
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "contents": [
                    {
                        "uri": APP_URI,
                        "mimeType": "text/html;profile=mcp-app",
                        "text": html_text,
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        }

    return _rpc_error(req_id, -32601, f"Method not found: {method}")


def _write_json_line(obj: dict[str, Any]) -> bool:
    try:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return True
    except BrokenPipeError:
        return False


def main() -> None:
    session: dict[str, Any] = {"clientSupportsUi": False}
    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            req = json.loads(text)
        except Exception as exc:
            if not _write_json_line(_rpc_error(None, -32700, f"Parse error: {exc}")):
                return
            continue

        if not isinstance(req, dict):
            if not _write_json_line(_rpc_error(None, -32600, "Invalid Request: expected JSON object")):
                return
            continue

        try:
            resp = handle_rpc_request(req, session=session)
        except Exception as exc:
            req_id = req.get("id")
            err_id = req_id if _is_valid_req_id(req_id) else None
            resp = _rpc_error(err_id, -32603, f"Internal error: {exc}")

        if resp is not None:
            if not _write_json_line(resp):
                return


if __name__ == "__main__":
    main()
