#!/usr/bin/env python3
"""Management CLI for agy-plugin-router (status, audit, test, configure)."""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import tempfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib.config import (
    DEFAULT_CONFIG,
    get_config_path,
    load_config,
    resolve_runtime_mode,
    save_config,
)
from lib.inventory import discover_plugins
from scripts.pre_invocation import run_pre_invocation


def _mask_secret(secret: str) -> str:
    if not secret:
        return "(not set)"
    if len(secret) <= 8:
        return "***"
    return f"{secret[:4]}...{secret[-4:]}"


def cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config()
    eff_mode, eff_provider = resolve_runtime_mode(cfg)
    ws_paths = [args.workspace] if args.workspace else []
    inv = discover_plugins(
        workspace_paths=ws_paths,
        include_builtin=bool(cfg["native"].get("includeBuiltin", False)),
        exclude_dirs=cfg.get("excludeDirs"),
    )
    classifier = cfg["classifier"]
    out = {
        "configuredMode": cfg["mode"],
        "effectiveMode": eff_mode,
        "effectiveProvider": eff_provider,
        "classifierModel": classifier.get("model") or classifier.get("ollamaModel") or "(provider default)",
        "apiKey": _mask_secret(str(classifier.get("apiKey") or "")),
        "ollamaUrl": classifier.get("ollamaUrl") or "(not set)",
        "confidenceThreshold": classifier.get("confidenceThreshold"),
        "renderUserMarkdown": classifier.get("renderUserMarkdown"),
        "guardEnabled": cfg["guard"].get("enabled", True),
        "configPath": str(get_config_path()),
        "discoverySource": inv["source"],
        "enabledCount": len(inv["enabled"]),
        "disabledCount": len(inv["disabled"]),
        "disabledDirs": [p["dir"] for p in inv["disabled"]],
    }
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    print(f"Configured mode : {out['configuredMode']}")
    print(f"Effective mode  : {out['effectiveMode']} (provider: {out['effectiveProvider']})")
    print(f"Classifier model: {out['classifierModel']}")
    print(f"API key         : {out['apiKey']}")
    print(f"Ollama URL      : {out['ollamaUrl']}")
    print(f"User markdown   : {out['renderUserMarkdown']}")
    print(f"PreToolUse guard: {out['guardEnabled']}")
    print(f"Config file     : {out['configPath']}")
    print(f"Discovery source: {out['discoverySource']}")
    print(f"Enabled plugins : {out['enabledCount']}")
    print(f"Disabled plugins: {out['disabledCount']} -> {', '.join(out['disabledDirs']) or '(none)'}")
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws_paths = [args.workspace] if args.workspace else []
    inv = discover_plugins(
        workspace_paths=ws_paths,
        include_builtin=bool(args.include_builtin or cfg["native"].get("includeBuiltin", False)),
        exclude_dirs=cfg.get("excludeDirs"),
    )
    if args.json:
        print(json.dumps(inv, indent=2, ensure_ascii=False))
        return 0

    print(f"Source: {inv['source']} | Enabled: {len(inv['enabled'])} | Disabled: {len(inv['disabled'])}\n")
    print("| Plugin | Dir | Status | MCP | Skills | Link |")
    print("| :--- | :--- | :--- | ---: | ---: | :--- |")
    for p in inv["all"]:
        status = "OFF" if p["disabled"] else "ON"
        link = f"[{p['displayName']}](customization://{p['dir']})"
        print(f"| {p['displayName']} | `{p['dir']}` | {status} | {p['mcpCount']} | {p['skillCount']} | {link} |")
    return 0


def cmd_test(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.mode:
        cfg["mode"] = args.mode

    with tempfile.TemporaryDirectory(prefix="agy_router_test_") as tmp_dir:
        payload = {
            "conversationId": "cli-dry-run",
            "workspacePaths": [args.workspace] if args.workspace else [os.getcwd()],
            "artifactDirectoryPath": tmp_dir,
            "invocationNum": 0,
            "initialNumSteps": 0,
            "lastUserInput": args.prompt,
        }
        hook_out, meta = run_pre_invocation(payload, cfg=cfg)

    result = {"meta": meta, "hookOutput": hook_out}
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    print(f"Mode     : {meta.get('mode')} (provider={meta.get('provider', 'none')})")
    if "latencyMs" in meta:
        print(f"Latency  : {meta['latencyMs']} ms")
    if meta.get("error"):
        print(f"Error    : {meta['error']}")
    print("Hook JSON:")
    print(json.dumps(hook_out, indent=2, ensure_ascii=False))
    return 0


def cmd_configure(args: argparse.Namespace) -> int:
    if args.reset:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
    else:
        cfg = load_config()

    if args.mode:
        cfg["mode"] = args.mode
    if args.provider:
        cfg["classifier"]["provider"] = args.provider
    if args.api_key is not None:
        cfg["classifier"]["apiKey"] = args.api_key
    if args.base_url is not None:
        cfg["classifier"]["baseUrl"] = args.base_url
    if args.model is not None:
        cfg["classifier"]["model"] = args.model
    if args.ollama_url is not None:
        cfg["classifier"]["ollamaUrl"] = args.ollama_url
    if args.ollama_model is not None:
        cfg["classifier"]["ollamaModel"] = args.ollama_model
    if args.threshold is not None:
        cfg["classifier"]["confidenceThreshold"] = args.threshold
    if args.user_markdown is not None:
        cfg["classifier"]["renderUserMarkdown"] = args.user_markdown == "on"
    if args.guard is not None:
        cfg["guard"]["enabled"] = args.guard == "on"
    if args.refresh_steps is not None:
        cfg["native"]["refreshIntervalSteps"] = max(1, args.refresh_steps)

    saved = save_config(cfg)
    eff_mode, eff_provider = resolve_runtime_mode(cfg)
    print(f"Saved config: {saved}")
    print(f"Configured mode: {cfg['mode']} -> Effective mode: {eff_mode} (provider={eff_provider})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agy-plugin-router", description="Plugin Router management CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show active mode, provider, and plugin counts")
    p_status.add_argument("--workspace", default="", help="Optional workspace path")
    p_status.add_argument("--json", action="store_true", help="Output JSON")
    p_status.set_defaults(func=cmd_status)

    p_audit = sub.add_parser("audit", help="List installed plugins with MCP/skill counts")
    p_audit.add_argument("--workspace", default="", help="Optional workspace path")
    p_audit.add_argument("--include-builtin", action="store_true", help="Include built-in plugins")
    p_audit.add_argument("--json", action="store_true", help="Output JSON")
    p_audit.set_defaults(func=cmd_audit)

    p_test = sub.add_parser("test", help="Dry-run PreInvocation routing on a sample prompt")
    p_test.add_argument("prompt", help="Sample user prompt")
    p_test.add_argument("--mode", choices=["auto", "native", "classifier"], default="", help="Override mode for test")
    p_test.add_argument("--workspace", default="", help="Optional workspace path")
    p_test.add_argument("--json", action="store_true", help="Output JSON")
    p_test.set_defaults(func=cmd_test)

    p_cfg = sub.add_parser("configure", help="Update router configuration in $PLUGIN_DATA/config.json")
    p_cfg.add_argument("--mode", choices=["auto", "native", "classifier"])
    p_cfg.add_argument("--provider", choices=["auto", "gemini", "openai", "ollama"])
    p_cfg.add_argument("--api-key")
    p_cfg.add_argument("--base-url")
    p_cfg.add_argument("--model")
    p_cfg.add_argument("--ollama-url")
    p_cfg.add_argument("--ollama-model")
    p_cfg.add_argument("--threshold", type=float)
    p_cfg.add_argument("--user-markdown", choices=["on", "off"])
    p_cfg.add_argument("--guard", choices=["on", "off"])
    p_cfg.add_argument("--refresh-steps", type=int)
    p_cfg.add_argument("--reset", action="store_true", help="Reset config to defaults")
    p_cfg.set_defaults(func=cmd_configure)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
