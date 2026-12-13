#!/usr/bin/env python3
"""PreInvocation hook: routes user turns in Native (Mode A) or Classifier (Mode B) mode."""

from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib.classifier import classify_intent
from lib.config import load_effective_config, resolve_runtime_mode
from lib.inventory import build_catalog_cleared_instruction, build_native_instruction, discover_routable_targets
from lib.state import get_conv_state, get_state_path, locked_state

HOOK_BUDGET_SEC = 5.2


def _snapshot_plugins(disabled_plugins: list[dict]) -> list[dict]:
    return [
        {
            "dir": p["dir"],
            "dirVerified": bool(p.get("dirVerified", False)),
            "displayName": p["displayName"],
        }
        for p in disabled_plugins
    ]


def _snapshot_mcps(disabled_mcps: list[dict]) -> list[dict]:
    return [
        {
            "id": m.get("id", m["name"]),
            "name": m["name"],
            "scope": m.get("scope", "global"),
        }
        for m in disabled_mcps
    ]


def _safe_int(raw: object, default: int = 0) -> int:
    try:
        return int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


def _build_classifier_step(matches: list[dict], render_markdown: bool) -> dict:
    lines = [
        "[Plugin Router — Classifier Match]",
        "The intent router detected disabled capability target(s) matching the user's request:",
    ]
    md_links: list[str] = []
    for item in matches:
        conf = float(item.get("confidence", 0.0))
        reason = item.get("reason") or "Capability match"
        if item.get("kind") == "mcp":
            m_name = str(item.get("name") or item.get("displayName") or "")
            scope = item.get("scope", "global")
            if scope == "workspace":
                lines.append(
                    f"- Standalone MCP `{m_name}` (workspace, confidence={conf:.2f}): {reason} "
                    "— enable in project `.agents/mcp_config.json`"
                )
                md_links.append(f"独立 MCP `{m_name}`（请在项目 `.agents/mcp_config.json` 开启）— {reason}")
            else:
                lines.append(
                    f"- Standalone MCP `{m_name}` (confidence={conf:.2f}): {reason} "
                    f"— enable in Plugin Router sidebar UI or `agy mcp enable {m_name}`"
                )
                md_links.append(f"独立 MCP `{m_name}`（请在 Plugin Router 面板或 CLI 开启）— {reason}")
        else:
            p_dir = str(item.get("dir") or "")
            display = str(item.get("displayName") or p_dir)
            if item.get("dirVerified", True):
                link = f"[{display}](customization://{p_dir})"
                lines.append(f"- {link} (confidence={conf:.2f}): {reason}")
                md_links.append(f"{link} — {reason}")
            else:
                lines.append(f"- Plugin {display} (confidence={conf:.2f}): {reason} — open Plugin Router UI to inspect/enable")
                md_links.append(f"插件 {display}（请在 Plugin Router 面板开启）— {reason}")

    lines.append(
        "\nAction required BEFORE calling workaround tools (such as search_web, browser, or run_command): "
        "present the matching plugin link(s) or standalone MCP enable guidance above and call `ask_question` with options "
        '"Enable matched capability (Recommended)" and "Continue with built-in tools".'
    )

    sys_msg_obj: dict = {"systemMessage": "\n".join(lines)}
    if render_markdown:
        banner = "检测到可使用的已关闭能力：" + "；".join(md_links)
        sys_msg_obj["metadata"] = {"user_markdown": banner}
    return {"systemMessage": sys_msg_obj}


def run_pre_invocation(payload: dict, cfg: dict | None = None) -> tuple[dict, dict]:
    """Execute PreInvocation routing with unified monotonic deadline and turnId guard."""
    hook_started = time.monotonic()
    deadline = hook_started + HOOK_BUDGET_SEC
    cfg = cfg or load_effective_config()
    invocation_num = _safe_int(payload.get("invocationNum", 0), 0)
    if invocation_num != 0:
        return ({}, {"skipped": "non_zero_invocation"})

    mode, provider = resolve_runtime_mode(cfg)
    native_cfg = cfg.get("native", {}) if isinstance(cfg.get("native"), dict) else {}
    classifier_cfg = cfg.get("classifier", {}) if isinstance(cfg.get("classifier"), dict) else {}
    ws_paths = payload.get("workspacePaths") if isinstance(payload.get("workspacePaths"), list) else []

    lsrpc_budget = min(1.2, max(0.3, deadline - time.monotonic() - 1.5))
    targets = discover_routable_targets(workspace_paths=ws_paths, cfg=cfg, lsrpc_timeout=lsrpc_budget)
    disabled_plugins = targets["disabledPlugins"]
    disabled_mcps = targets["disabledMcps"]
    catalog_digest = targets["catalogDigest"]

    conv_id = str(payload.get("conversationId") or "default")
    initial_steps = _safe_int(payload.get("initialNumSteps", 0), 0)
    state_path = get_state_path(payload)
    refresh_interval = max(1, _safe_int(native_cfg.get("refreshIntervalSteps", 20), 20))
    turn_id = f"{initial_steps}:{uuid.uuid4().hex[:8]}"

    lock1_budget = min(0.8, max(0.2, deadline - time.monotonic() - 0.5))
    with locked_state(state_path, lock_timeout_sec=lock1_budget) as state:
        conv = get_conv_state(state, conv_id)
        already_injected = bool(conv.get("initialCatalogInjected", False))
        last_refresh = _safe_int(conv.get("lastRefreshStep", 0), 0)
        last_observed = _safe_int(conv.get("lastObservedStep", last_refresh), last_refresh)
        last_digest = str(conv.get("lastCatalogDigest") or "")
        last_eff_mode = str(conv.get("lastEffectiveMode") or "")

        conv["disabledSnapshot"] = _snapshot_plugins(disabled_plugins)
        conv["disabledMcpSnapshot"] = _snapshot_mcps(disabled_mcps)
        conv["lastObservedStep"] = initial_steps
        conv["activeTurn"] = {
            "turnId": turn_id,
            "turnStartStep": initial_steps,
            "mode": mode,
            "effectiveTurnMode": mode,
            "fallbackReason": "",
            "matched": [],
            "asked": False,
            "guardPrompted": False,
        }

        if not disabled_plugins and not disabled_mcps:
            conv["initialCatalogInjected"] = False
            conv["lastCatalogDigest"] = ""
            conv["lastEffectiveMode"] = mode
            if already_injected:
                return (
                    {"injectSteps": [{"systemMessage": {"systemMessage": build_catalog_cleared_instruction()}}]},
                    {
                        "mode": mode,
                        "provider": provider,
                        "action": "clear_catalog",
                        "disabledCount": 0,
                        "disabledMcpCount": 0,
                    },
                )
            return ({}, {"mode": mode, "provider": provider, "disabledCount": 0, "disabledMcpCount": 0})

        digest_changed = catalog_digest != last_digest
        step_rolled_back = (initial_steps < last_refresh) or (initial_steps < last_observed)
        interval_due = (initial_steps - last_refresh) >= refresh_interval
        mode_switched_to_native = last_eff_mode != "native"

        if mode == "native":
            conv["lastEffectiveMode"] = "native"
            if not already_injected or digest_changed or step_rolled_back or interval_due or mode_switched_to_native:
                is_refresh = already_injected
                conv["initialCatalogInjected"] = True
                conv["lastRefreshStep"] = initial_steps
                conv["lastCatalogDigest"] = catalog_digest
                msg = build_native_instruction(
                    disabled_plugins,
                    cfg,
                    is_refresh=is_refresh,
                    disabled_mcps=disabled_mcps,
                )
                return (
                    {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]},
                    {
                        "mode": mode,
                        "provider": provider,
                        "action": "inject_native",
                        "digestChanged": digest_changed,
                        "stepRolledBack": step_rolled_back,
                        "disabledCount": len(disabled_plugins),
                        "disabledMcpCount": len(disabled_mcps),
                    },
                )
            return (
                {},
                {
                    "mode": mode,
                    "provider": provider,
                    "action": "noop_debounced",
                    "disabledCount": len(disabled_plugins),
                    "disabledMcpCount": len(disabled_mcps),
                },
            )

    # Mode B: Execute external/local network request OUTSIDE the state file lock under remaining budget
    remaining_budget = deadline - time.monotonic() - 0.5
    user_input = str(payload.get("lastUserInput") or "")
    if remaining_budget < 0.35:
        res = {
            "ok": False,
            "errorType": "budget_exhausted",
            "error": "Hook time budget exhausted before classifier request",
            "matched": [],
            "provider": provider,
            "model": "",
            "latencyMs": 0,
        }
    else:
        res = classify_intent(
            user_input,
            disabled_plugins,
            cfg,
            disabled_mcps=disabled_mcps,
            timeout_override=remaining_budget,
        )

    lock2_budget = min(0.8, max(0.2, deadline - time.monotonic()))
    with locked_state(state_path, lock_timeout_sec=lock2_budget) as state:
        conv = get_conv_state(state, conv_id)
        active_turn = conv.setdefault("activeTurn", {})
        if active_turn.get("turnId") != turn_id:
            return (
                {},
                {
                    "mode": mode,
                    "provider": res.get("provider", provider),
                    "staleTurnDiscarded": True,
                    "latencyMs": res.get("latencyMs", 0),
                },
            )

        if res.get("ok") and res.get("matched"):
            active_turn["matched"] = res["matched"]
            conv["lastEffectiveMode"] = "classifier"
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
                    "disabledCount": len(disabled_plugins),
                    "disabledMcpCount": len(disabled_mcps),
                },
            )

        if not res.get("ok") and bool(classifier_cfg.get("fallbackToNativeOnError", True)):
            active_turn["effectiveTurnMode"] = "native"
            active_turn["fallbackReason"] = str(res.get("errorType") or "error")
            need_catalog = (
                (not already_injected)
                or digest_changed
                or step_rolled_back
                or interval_due
                or mode_switched_to_native
            )
            conv["lastEffectiveMode"] = "native"
            if need_catalog:
                is_refresh = already_injected
                conv["initialCatalogInjected"] = True
                conv["lastRefreshStep"] = initial_steps
                conv["lastCatalogDigest"] = catalog_digest
                msg = build_native_instruction(
                    disabled_plugins,
                    cfg,
                    is_refresh=is_refresh,
                    disabled_mcps=disabled_mcps,
                )
                return (
                    {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]},
                    {
                        "mode": mode,
                        "effectiveTurnMode": "native",
                        "fallback": "native",
                        "errorType": res.get("errorType", "error"),
                        "error": res.get("error", ""),
                        "latencyMs": res.get("latencyMs", 0),
                    },
                )
            return (
                {},
                {
                    "mode": mode,
                    "effectiveTurnMode": "native",
                    "fallback": "native_reused_recent_catalog",
                    "errorType": res.get("errorType", "error"),
                    "error": res.get("error", ""),
                    "latencyMs": res.get("latencyMs", 0),
                },
            )

        conv["lastEffectiveMode"] = "classifier"
        return (
            {},
            {
                "mode": mode,
                "provider": res.get("provider", provider),
                "model": res.get("model", ""),
                "latencyMs": res.get("latencyMs", 0),
                "matched": [],
                "skipped": bool(res.get("skipped", False)),
                "errorType": res.get("errorType", ""),
                "error": res.get("error", ""),
                "disabledCount": len(disabled_plugins),
                "disabledMcpCount": len(disabled_mcps),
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
