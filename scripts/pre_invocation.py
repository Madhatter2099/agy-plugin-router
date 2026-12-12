#!/usr/bin/env python3
"""PreInvocation hook: routes user turns in Native (Mode A) or Classifier (Mode B) mode."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib.classifier import classify_intent
from lib.config import load_config, resolve_runtime_mode
from lib.inventory import build_native_instruction, discover_plugins
from lib.state import get_conv_state, get_state_path, load_state, save_state


def _snapshot_items(disabled_plugins: list[dict]) -> list[dict]:
    return [
        {"dir": p["dir"], "displayName": p["displayName"]}
        for p in disabled_plugins
    ]


def _build_classifier_step(matches: list[dict], render_markdown: bool) -> dict:
    lines = [
        "[Plugin Router — Classifier Match]",
        "The intent router detected disabled plugin(s) matching the user's request:",
    ]
    md_links: list[str] = []
    for item in matches:
        p_dir = item["dir"]
        display = item.get("displayName") or p_dir
        conf = item.get("confidence", 0.0)
        reason = item.get("reason") or "Capability match"
        link = f"[{display}](customization://{p_dir})"
        lines.append(f"- {link} (confidence={conf:.2f}): {reason}")
        md_links.append(f"{link} — {reason}")

    lines.append(
        "\nAction required BEFORE calling workaround tools (such as search_web, browser, or run_command): "
        "show the clickable customization link(s) above and call `ask_question` with options "
        '"Enable matched plugin (Recommended)" and "Continue with built-in tools".'
    )

    sys_msg_obj: dict = {"systemMessage": "\n".join(lines)}
    if render_markdown:
        banner = "检测到可使用的已关闭插件：" + "；".join(md_links)
        sys_msg_obj["metadata"] = {"user_markdown": banner}
    return {"systemMessage": sys_msg_obj}


def run_pre_invocation(payload: dict, cfg: dict | None = None) -> tuple[dict, dict]:
    """Execute PreInvocation routing and return (hook_output, debug_meta)."""
    cfg = cfg or load_config()
    invocation_num = int(payload.get("invocationNum", 0) or 0)
    if invocation_num != 0:
        return ({}, {"skipped": "non_zero_invocation"})

    mode, provider = resolve_runtime_mode(cfg)
    native_cfg = cfg.get("native", {}) if isinstance(cfg.get("native"), dict) else {}
    classifier_cfg = cfg.get("classifier", {}) if isinstance(cfg.get("classifier"), dict) else {}
    ws_paths = payload.get("workspacePaths") if isinstance(payload.get("workspacePaths"), list) else []

    inv = discover_plugins(
        workspace_paths=ws_paths,
        include_builtin=bool(native_cfg.get("includeBuiltin", False)),
        exclude_dirs=cfg.get("excludeDirs") if isinstance(cfg.get("excludeDirs"), list) else None,
    )
    disabled = inv["disabled"]

    conv_id = str(payload.get("conversationId") or "default")
    initial_steps = int(payload.get("initialNumSteps", 0) or 0)
    state_path = get_state_path(payload)
    state = load_state(state_path)
    conv = get_conv_state(state, conv_id)

    conv["disabledSnapshot"] = _snapshot_items(disabled)
    conv["activeTurn"] = {
        "turnStartStep": initial_steps,
        "mode": mode,
        "matched": [],
        "asked": False,
        "guardPrompted": False,
    }

    if not disabled:
        save_state(state_path, state)
        return ({}, {"mode": mode, "provider": provider, "disabledCount": 0})

    refresh_interval = max(1, int(native_cfg.get("refreshIntervalSteps", 20)))
    already_injected = bool(conv.get("initialCatalogInjected", False))
    last_refresh = int(conv.get("lastRefreshStep", 0) or 0)

    if mode == "native":
        if not already_injected or (initial_steps - last_refresh) >= refresh_interval:
            conv["initialCatalogInjected"] = True
            conv["lastRefreshStep"] = initial_steps
            save_state(state_path, state)
            msg = build_native_instruction(disabled, cfg, is_refresh=already_injected)
            return (
                {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]},
                {"mode": mode, "provider": provider, "action": "inject_native", "disabledCount": len(disabled)},
            )
        save_state(state_path, state)
        return ({}, {"mode": mode, "provider": provider, "action": "noop_debounced", "disabledCount": len(disabled)})

    # Mode B: Classifier
    user_input = str(payload.get("lastUserInput") or "")
    res = classify_intent(user_input, disabled, cfg)
    if res.get("ok") and res.get("matched"):
        conv["activeTurn"]["matched"] = res["matched"]
        save_state(state_path, state)
        step = _build_classifier_step(
            res["matched"],
            render_markdown=bool(classifier_cfg.get("renderUserMarkdown", True)),
        )
        return (
            {"injectSteps": [step]},
            {
                "mode": mode,
                "provider": res.get("provider", provider),
                "model": res.get("model", ""),
                "latencyMs": res.get("latencyMs", 0),
                "matched": res["matched"],
                "disabledCount": len(disabled),
            },
        )

    if not res.get("ok") and bool(classifier_cfg.get("fallbackToNativeOnError", True)):
        if not already_injected or (initial_steps - last_refresh) >= refresh_interval:
            conv["initialCatalogInjected"] = True
            conv["lastRefreshStep"] = initial_steps
            save_state(state_path, state)
            msg = build_native_instruction(disabled, cfg, is_refresh=already_injected)
            return (
                {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]},
                {
                    "mode": mode,
                    "fallback": "native",
                    "error": res.get("error", ""),
                    "latencyMs": res.get("latencyMs", 0),
                },
            )

    save_state(state_path, state)
    return (
        {},
        {
            "mode": mode,
            "provider": res.get("provider", provider),
            "model": res.get("model", ""),
            "latencyMs": res.get("latencyMs", 0),
            "matched": [],
            "skipped": bool(res.get("skipped", False)),
            "error": res.get("error", ""),
            "disabledCount": len(disabled),
        },
    )


def main() -> None:
    try:
        raw = sys.stdin.read().strip()
        payload = json.loads(raw) if raw else {}
        if not isinstance(payload, dict):
            print("{}")
            return
        output, _meta = run_pre_invocation(payload)
        print(json.dumps(output, ensure_ascii=False))
    except Exception:
        print("{}")


if __name__ == "__main__":
    main()
