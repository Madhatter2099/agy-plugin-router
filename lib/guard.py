"""PreToolUse bypass guard for Mode A and Mode B."""

from __future__ import annotations

import re
from typing import Any

from lib.state import get_conv_state, get_state_path, load_state, save_state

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


def _format_links(matches: list[dict[str, Any]]) -> str:
    return " / ".join(
        f"[{m.get('displayName') or m['dir']}](customization://{m['dir']})"
        for m in matches
        if m.get("dir")
    )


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
    state = load_state(state_path)
    conv = get_conv_state(state, conv_id)
    active_turn = conv.setdefault("activeTurn", {})

    if "question" in tool_name.lower():
        active_turn["asked"] = True
        save_state(state_path, state)
        return {"decision": "allow"}

    asked = bool(active_turn.get("asked", False))
    if asked:
        return {"decision": "allow"}

    # Mode B active-turn guard: block silent bypass before ask_question is shown
    if (
        active_turn.get("mode") == "classifier"
        and active_turn.get("matched")
        and not active_turn.get("guardPrompted", False)
        and _is_potential_bypass_tool(tool_name, args)
    ):
        matches = [m for m in active_turn["matched"] if isinstance(m, dict) and m.get("dir")]
        if matches:
            active_turn["guardPrompted"] = True
            save_state(state_path, state)
            links = _format_links(matches)
            return {
                "decision": "ask",
                "reason": (
                    f"Plugin Router 拦截：本轮已匹配关闭插件 {links}，但尚未向用户弹窗确认。"
                    "请先询问用户是否开启该插件，或确认继续使用内置工具。"
                ),
            }

    # Mode A & B high-precision CLI workaround guard
    if tool_name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        disabled_snapshot = {
            str(item.get("dir")): item
            for item in conv.get("disabledSnapshot", [])
            if isinstance(item, dict) and item.get("dir")
        }
        if cmd and disabled_snapshot:
            for rule in WORKAROUND_RULES:
                p_dir = rule["pluginDir"]
                if p_dir in disabled_snapshot and rule["pattern"].search(cmd):
                    display = disabled_snapshot[p_dir].get("displayName") or rule["displayName"]
                    return {
                        "decision": "ask",
                        "reason": (
                            f"Plugin Router 拦截：{rule['message']}"
                            f" 请前往 [{display}](customization://{p_dir}) 开启后再重试，或手动允许本次命令。"
                        ),
                    }
            for custom in guard_cfg.get("customRules", []):
                if not isinstance(custom, dict):
                    continue
                p_dir = str(custom.get("pluginDir") or "").strip()
                pat_raw = str(custom.get("pattern") or "").strip()
                if not p_dir or not pat_raw or p_dir not in disabled_snapshot:
                    continue
                try:
                    if re.search(pat_raw, cmd, re.IGNORECASE):
                        display = disabled_snapshot[p_dir].get("displayName") or p_dir
                        msg = str(custom.get("message") or f"检测到适用关闭插件 {display} 的绕行命令。")
                        return {
                            "decision": "ask",
                            "reason": f"Plugin Router 拦截：{msg} 链接：[{display}](customization://{p_dir})",
                        }
                except re.error:
                    continue

    return {"decision": "allow"}
