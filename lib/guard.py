"""PreToolUse bypass guard for Mode A and Mode B (plugins & standalone MCPs)."""

from __future__ import annotations

import re
from typing import Any

from lib.state import get_conv_state, get_state_path, locked_state

WORKAROUND_RULES: list[dict[str, Any]] = [
    {
        "pluginDir": "cua-driver",
        "displayName": "CUA Driver",
        "tool": "run_command",
        "pattern": re.compile(
            r"(?:\bosascript\b[^\n]*(?:System\s+Events|click\s|keystroke|key\s+code|AXUIElement)|\bcliclick\b)",
            re.IGNORECASE,
        ),
        "message": "检测到通过命令脚本操控 macOS 桌面界面，适用插件 CUA Driver 当前处于关闭状态。",
    },
    {
        "pluginDir": "chrome-devtools-mcp",
        "displayName": "Chrome DevTools MCP",
        "tool": "run_command",
        "pattern": re.compile(
            r"(?:--remote-debugging-port|\bpuppeteer\b|\bplaywright\b[^\n]*--cdp|\blighthouse\b)",
            re.IGNORECASE,
        ),
        "message": "检测到浏览器调试/性能检测命令，适用插件 Chrome DevTools MCP 当前处于关闭状态。",
    },
    {
        "pluginDir": "gdrive",
        "displayName": "Google Drive",
        "tool": "run_command",
        "pattern": re.compile(r"googleapis\.com/drive/v\d", re.IGNORECASE),
        "message": "检测到直接调用 Google Drive API，适用插件 Google Drive 当前处于关闭状态。",
    },
    {
        "pluginDir": "gdocs",
        "displayName": "Google Docs",
        "tool": "run_command",
        "pattern": re.compile(r"docs\.googleapis\.com/v\d", re.IGNORECASE),
        "message": "检测到直接调用 Google Docs API，适用插件 Google Docs 当前处于关闭状态。",
    },
]


def _extract_tool_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    root = payload.get("preToolHookArgs") if isinstance(payload.get("preToolHookArgs"), dict) else payload
    tool_call = root.get("toolCall") if isinstance(root.get("toolCall"), dict) else {}
    tool_name = str(tool_call.get("name") or "")
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    return (tool_name, args)


def _is_potential_bypass_tool(tool_name: str, args: dict[str, Any]) -> bool:
    if tool_name in {"run_command", "search_web"}:
        return True
    if tool_name == "invoke_subagent":
        sub_type = str(args.get("TypeName") or args.get("typeName") or "").strip().lower()
        if sub_type in {"browser", "research"}:
            return True
    return False


def _format_plugin_ref(p_dir: str, display: str, dir_verified: bool) -> str:
    if dir_verified and p_dir:
        return f"[{display}](customization://{p_dir})"
    return f"插件 {display}（请在 Plugin Router 面板确认并开启）"


def _format_match_target(m: dict[str, Any]) -> str:
    if m.get("kind") == "mcp" or (not m.get("dir") and m.get("name")):
        m_name = str(m.get("name") or m.get("displayName") or "")
        scope = m.get("scope", "global")
        if scope == "workspace":
            return f"独立 MCP `{m_name}`（请在项目 `.agents/mcp_config.json` 中开启）"
        return f"独立 MCP `{m_name}`（可在 Plugin Router 面板或 `agy mcp enable {m_name}` 开启）"
    p_dir = str(m.get("dir") or "")
    display = str(m.get("displayName") or p_dir)
    return _format_plugin_ref(p_dir, display, bool(m.get("dirVerified", False)))


def _format_links(matches: list[dict[str, Any]]) -> str:
    parts = [_format_match_target(m) for m in matches if m.get("dir") or m.get("name")]
    return " / ".join(parts)


def evaluate_pre_tool_use(payload: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Evaluate a PreToolUse payload and return {'decision': 'allow'|'ask', ...}."""
    guard_cfg = cfg.get("guard", {}) if isinstance(cfg.get("guard"), dict) else {}
    if not guard_cfg.get("enabled", True):
        return {"decision": "allow"}

    tool_name, args = _extract_tool_call(payload)
    if not tool_name:
        return {"decision": "allow"}

    conv_id = str(payload.get("conversationId") or "default")
    state_path = get_state_path(payload)
    raw_step_idx = payload.get("stepIdx")
    try:
        step_idx = int(raw_step_idx) if raw_step_idx is not None else None
    except (TypeError, ValueError):
        step_idx = None

    with locked_state(state_path) as state:
        conv = get_conv_state(state, conv_id)
        active_turn = conv.setdefault("activeTurn", {})
        turn_start_step = int(active_turn.get("turnStartStep", 0) or 0)
        turn_is_fresh = step_idx is None or step_idx >= turn_start_step

        if "question" in tool_name.lower():
            if turn_is_fresh:
                active_turn["asked"] = True
            return {"decision": "allow"}

        asked = bool(active_turn.get("asked", False))
        if asked:
            return {"decision": "allow"}

        turn_mode = str(active_turn.get("effectiveTurnMode") or active_turn.get("mode") or "native")

        # Mode B active-turn guard: warn before silent bypass if ask_question hasn't run
        if (
            turn_is_fresh
            and turn_mode == "classifier"
            and active_turn.get("matched")
            and not active_turn.get("guardPrompted", False)
            and _is_potential_bypass_tool(tool_name, args)
        ):
            matches = [m for m in active_turn["matched"] if isinstance(m, dict) and (m.get("dir") or m.get("name"))]
            if matches:
                active_turn["guardPrompted"] = True
                links = _format_links(matches)
                return {
                    "decision": "ask",
                    "reason": (
                        f"Plugin Router 拦截：本轮已匹配关闭能力 {links}，但尚未向用户弹窗确认。"
                        "请先询问用户是否开启，或确认继续使用内置工具。"
                    ),
                }

        # High-precision CLI workaround guard (active in both Mode A and Mode B)
        if tool_name == "run_command":
            cmd = str(args.get("CommandLine") or args.get("command") or "")
            disabled_plugins = {
                str(item.get("dir")): item
                for item in conv.get("disabledSnapshot", [])
                if isinstance(item, dict) and item.get("dir")
            }
            disabled_mcps_by_name: dict[str, list[dict[str, Any]]] = {}
            for item in conv.get("disabledMcpSnapshot", []):
                if isinstance(item, dict) and item.get("name"):
                    disabled_mcps_by_name.setdefault(str(item["name"]), []).append(item)
            if cmd and (disabled_plugins or disabled_mcps_by_name):
                for rule in WORKAROUND_RULES:
                    p_dir = rule["pluginDir"]
                    if p_dir in disabled_plugins and rule["pattern"].search(cmd):
                        p_obj = disabled_plugins[p_dir]
                        display = str(p_obj.get("displayName") or rule["displayName"])
                        ref = _format_plugin_ref(p_dir, display, bool(p_obj.get("dirVerified", False)))
                        return {
                            "decision": "ask",
                            "reason": (
                                f"Plugin Router 拦截：{rule['message']}"
                                f" 请确认并开启 {ref} 后再重试，或手动允许本次命令。"
                            ),
                        }
                for custom in guard_cfg.get("customRules", []):
                    if not isinstance(custom, dict):
                        continue
                    p_dir = str(custom.get("pluginDir") or "").strip()
                    m_name = str(custom.get("mcpName") or "").strip()
                    pat_raw = str(custom.get("pattern") or "").strip()
                    if not pat_raw:
                        continue
                    try:
                        if not re.search(pat_raw, cmd, re.IGNORECASE):
                            continue
                    except re.error:
                        continue
                    if p_dir and p_dir in disabled_plugins:
                        p_obj = disabled_plugins[p_dir]
                        display = str(p_obj.get("displayName") or p_dir)
                        msg = str(custom.get("message") or f"检测到适用关闭插件 {display} 的绕行命令。")
                        ref = _format_plugin_ref(p_dir, display, bool(p_obj.get("dirVerified", False)))
                        return {
                            "decision": "ask",
                            "reason": f"Plugin Router 拦截：{msg} 入口：{ref}",
                        }
                    if m_name and m_name in disabled_mcps_by_name:
                        entries = disabled_mcps_by_name[m_name]
                        msg = str(custom.get("message") or f"检测到适用独立 MCP `{m_name}` 的绕行命令。")
                        if all(e.get("scope") == "workspace" for e in entries):
                            hint = "请在项目 `.agents/mcp_config.json` 中开启。"
                        else:
                            hint = f"可在 Plugin Router 面板或 `agy mcp enable {m_name}` 开启。"
                        return {
                            "decision": "ask",
                            "reason": f"Plugin Router 拦截：{msg} {hint}",
                        }

    return {"decision": "allow"}
