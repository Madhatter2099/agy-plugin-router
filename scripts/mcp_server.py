#!/usr/bin/env python3
"""Zero-dependency Stdio MCP App server for Plugin Router Control Center."""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib import PLUGIN_VERSION
from lib.config import DEFAULT_CONFIG, load_config, save_config
from lib.controls import (
    collect_dashboard_snapshot,
    toggle_plugin,
    toggle_plugin_routing,
    toggle_standalone_mcp,
)
from scripts.pre_invocation import run_pre_invocation

APP_URI = "ui://plugin-router/dashboard.html"
DEFAULT_HTML_PATH = PLUGIN_ROOT / "ui" / "dist" / "dashboard.html"
PROTOCOL_VERSION = "2024-11-05"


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
    lines = [
        f"Plugin Router Control Center ({c.get('effectiveMode', 'native')} / {c.get('effectiveProvider', 'none')})",
        f"Plugins: {s.get('pluginsOn', 0)} ON / {s.get('pluginsOff', 0)} OFF (total {s.get('pluginsTotal', 0)})",
        f"MCP Servers: {s.get('mcpsOn', 0)} ON / {s.get('mcpsOff', 0)} OFF (total {s.get('mcpsTotal', 0)})",
        f"Skills: {s.get('skillsOn', 0)} active / {s.get('skillsOff', 0)} inactive (total {s.get('skillsTotal', 0)})",
    ]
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
                    }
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
                },
                "required": ["plugin_dir", "routed"],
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
                    "reset": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
            "_meta": {"ui": {"visibility": ["app"]}},
        },
        {
            "name": "router_test_prompt",
            "title": "Dry-Run Prompt Routing",
            "description": "App-only dry-run routing test against live disabled plugins.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string"},
                    "mode": {"type": "string"},
                },
                "required": ["prompt"],
                "additionalProperties": False,
            },
            "_meta": {"ui": {"visibility": ["app"]}},
        },
    ]


def _handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    include_builtin = args.get("include_builtin")
    inc_flag = bool(include_builtin) if isinstance(include_builtin, bool) else None

    if name == "open_plugin_router":
        return _tool_ok(collect_dashboard_snapshot(include_builtin=inc_flag))

    if name == "router_get_snapshot":
        return _tool_ok(collect_dashboard_snapshot(include_builtin=inc_flag))

    if name == "router_toggle_plugin":
        p_dir = str(args.get("plugin_dir") or "").strip()
        target_enabled = bool(args.get("enabled", True))
        res = toggle_plugin(p_dir, target_enabled)
        if not res.get("ok"):
            snap = collect_dashboard_snapshot(
                include_builtin=inc_flag,
                notice=str(res.get("error") or "切换插件状态失败"),
                notice_level="error",
            )
            return _tool_err(str(res.get("error") or "切换插件状态失败"), snap)

        snap = collect_dashboard_snapshot(include_builtin=inc_flag)
        matched = next((p for p in snap.get("plugins", []) if p["dir"] == p_dir), None)
        action_label = "开启" if target_enabled else "关闭"
        if matched is not None and matched["enabled"] != target_enabled:
            notice = (
                f"已执行 agy plugin {'enable' if target_enabled else 'disable'} {p_dir}，"
                "如页面状态未即时刷新，请点击刷新或在 Customizations 切换。"
            )
            snap["notice"] = notice
            snap["noticeLevel"] = "warning"
        else:
            display = matched["displayName"] if matched else p_dir
            snap["notice"] = f"已{action_label}插件：{display}（{p_dir}）"
            snap["noticeLevel"] = "success"
        return _tool_ok(snap)

    if name == "router_toggle_mcp":
        srv_name = str(args.get("server_name") or "").strip()
        target_enabled = bool(args.get("enabled", True))
        res = toggle_standalone_mcp(srv_name, target_enabled)
        if not res.get("ok"):
            snap = collect_dashboard_snapshot(
                include_builtin=inc_flag,
                notice=str(res.get("error") or "切换 MCP 状态失败"),
                notice_level="error",
            )
            return _tool_err(str(res.get("error") or "切换 MCP 状态失败"), snap)
        action_label = "启用" if target_enabled else "停用"
        snap = collect_dashboard_snapshot(
            include_builtin=inc_flag,
            notice=f"已{action_label}独立 MCP：{srv_name}",
            notice_level="success",
        )
        return _tool_ok(snap)

    if name == "router_toggle_routing":
        p_dir = str(args.get("plugin_dir") or "").strip()
        routed = bool(args.get("routed", True))
        res = toggle_plugin_routing(p_dir, routed)
        if not res.get("ok"):
            return _tool_err(str(res.get("error") or "更新按需路由配置失败"))
        notice = f"已将 {p_dir} {'纳入' if routed else '排除出'}按需路由监测。"
        snap = collect_dashboard_snapshot(include_builtin=inc_flag, notice=notice, notice_level="success")
        return _tool_ok(snap)

    if name == "router_save_config":
        if args.get("reset"):
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            save_config(cfg)
            snap = collect_dashboard_snapshot(
                include_builtin=inc_flag,
                notice="已重置 Plugin Router 配置为默认值。",
                notice_level="success",
            )
            return _tool_ok(snap)

        cfg = load_config()
        mode = str(args.get("mode") or "").strip().lower()
        if mode in {"auto", "native", "classifier"}:
            cfg["mode"] = mode

        provider = str(args.get("provider") or "").strip().lower()
        if provider in {"auto", "gemini", "openai", "ollama"}:
            cfg["classifier"]["provider"] = provider

        if args.get("clear_api_key"):
            cfg["classifier"]["apiKey"] = ""
        elif isinstance(args.get("api_key"), str) and args["api_key"].strip():
            cfg["classifier"]["apiKey"] = args["api_key"].strip()

        for arg_k, cfg_k in (
            ("base_url", "baseUrl"),
            ("model", "model"),
            ("ollama_url", "ollamaUrl"),
            ("ollama_model", "ollamaModel"),
        ):
            if isinstance(args.get(arg_k), str):
                cfg["classifier"][cfg_k] = args[arg_k].strip()

        if args.get("confidence_threshold") is not None:
            try:
                val = float(args["confidence_threshold"])
                cfg["classifier"]["confidenceThreshold"] = round(min(1.0, max(0.0, val)), 2)
            except (TypeError, ValueError):
                pass

        if args.get("refresh_interval_steps") is not None:
            try:
                cfg["native"]["refreshIntervalSteps"] = max(1, int(args["refresh_interval_steps"]))
            except (TypeError, ValueError):
                pass

        if isinstance(args.get("render_user_markdown"), bool):
            cfg["classifier"]["renderUserMarkdown"] = args["render_user_markdown"]

        if isinstance(args.get("guard_enabled"), bool):
            cfg["guard"]["enabled"] = args["guard_enabled"]

        if isinstance(args.get("include_builtin"), bool):
            cfg["native"]["includeBuiltin"] = args["include_builtin"]

        save_config(cfg)
        snap = collect_dashboard_snapshot(
            include_builtin=inc_flag,
            notice="已保存 Plugin Router 配置。",
            notice_level="success",
        )
        return _tool_ok(snap)

    if name == "router_test_prompt":
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return _tool_err("请输入测试提示词。")
        cfg = load_config()
        override_mode = str(args.get("mode") or "").strip().lower()
        if override_mode in {"auto", "native", "classifier"}:
            cfg["mode"] = override_mode

        with tempfile.TemporaryDirectory(prefix="agy_router_ui_test_") as tmp_dir:
            payload = {
                "conversationId": "ui-dry-run",
                "workspacePaths": [os.getcwd()],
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

    return _tool_err(f"Unknown tool: {name}")


def handle_rpc_request(req: dict[str, Any]) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 request and return response dict (or None for notifications)."""
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    # Notifications have no id
    if req_id is None:
        return None

    if method == "initialize":
        client_proto = str(params.get("protocolVersion") or PROTOCOL_VERSION)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_proto,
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
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": _tool_definitions()},
        }

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        raw_args = params.get("arguments")
        args = raw_args if isinstance(raw_args, dict) else {}
        try:
            res = _handle_tool_call(tool_name, args)
        except Exception as exc:
            res = _tool_err(f"Server error: {exc}")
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
        uri = str(params.get("uri") or "")
        if uri != APP_URI:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Resource not found: {uri}"},
            }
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

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            req = json.loads(text)
            if not isinstance(req, dict):
                continue
            resp = handle_rpc_request(req)
        except Exception as exc:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
