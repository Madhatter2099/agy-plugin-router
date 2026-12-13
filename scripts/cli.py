#!/usr/bin/env python3
"""Management CLI for agy-plugin-router (status, audit, test, configure)."""

from __future__ import annotations

import argparse
import copy
import json
import math
import sys
import tempfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib import DEFAULT_UPDATE_REPO, PLUGIN_VERSION
from lib.config import (
    DEFAULT_CONFIG,
    ConfigReadError,
    get_active_env_overrides,
    get_config_path,
    load_effective_config,
    load_persisted_config,
    resolve_runtime_mode,
    update_persisted_config,
)
from lib.controls import resolve_workspace_paths
from lib.inventory import discover_plugins, discover_standalone_mcps
from lib.updater import apply_update, check_for_updates
from scripts.pre_invocation import run_pre_invocation


def _mask_secret(secret: str) -> str:
    if not secret:
        return "(not set)"
    if len(secret) <= 8:
        return "***"
    return f"{secret[:4]}...{secret[-4:]}"


def cmd_status(args: argparse.Namespace) -> int:
    persisted = load_persisted_config()
    cfg = load_effective_config()
    eff_mode, eff_provider = resolve_runtime_mode(cfg)
    ws_paths = resolve_workspace_paths(args.workspace or None)
    exclude_dirs = set(cfg.get("excludeDirs") or []) | {"agy-plugin-router"}
    exclude_mcps = set(cfg.get("excludeMcps") or [])

    inv_all = discover_plugins(
        workspace_paths=ws_paths,
        include_builtin=bool(cfg["native"].get("includeBuiltin", False)),
        exclude_dirs=[],
        include_self=True,
    )
    standalone_all = discover_standalone_mcps(workspace_paths=ws_paths)
    routable_plugins = [p["dir"] for p in inv_all["disabled"] if p["dir"] not in exclude_dirs]
    routable_mcps = [m["name"] for m in standalone_all if m.get("disabled") and m["name"] not in exclude_mcps]
    env_overrides = get_active_env_overrides()
    classifier = cfg["classifier"]
    upd_cfg = cfg.get("update", {}) if isinstance(cfg.get("update"), dict) else {}

    out = {
        "pluginVersion": PLUGIN_VERSION,
        "persistedMode": persisted["mode"],
        "effectiveMode": eff_mode,
        "effectiveProvider": eff_provider,
        "envOverrides": env_overrides,
        "classifierModel": classifier.get("model") or classifier.get("ollamaModel") or "(provider default)",
        "apiKey": _mask_secret(str(classifier.get("apiKey") or "")),
        "ollamaUrl": classifier.get("ollamaUrl") or "(not set)",
        "userMarkdown": classifier.get("renderUserMarkdown"),
        "guardEnabled": cfg["guard"].get("enabled", True),
        "updateRepo": upd_cfg.get("repo") or DEFAULT_UPDATE_REPO,
        "updateChannel": upd_cfg.get("channel") or "auto",
        "configPath": str(get_config_path()),
        "workspacePaths": ws_paths,
        "discoverySource": inv_all["source"],
        "pluginsTotal": len(inv_all["all"]),
        "pluginsEnabled": len(inv_all["enabled"]),
        "pluginsDisabled": len(inv_all["disabled"]),
        "routableDisabledPlugins": routable_plugins,
        "standaloneMcpsTotal": len(standalone_all),
        "routableDisabledMcps": routable_mcps,
    }
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    print(f"Plugin version  : {out['pluginVersion']}")
    print(f"Persisted mode  : {out['persistedMode']}")
    print(f"Effective mode  : {out['effectiveMode']} (provider: {out['effectiveProvider']})")
    if env_overrides:
        print(f"Env overrides   : {json.dumps(env_overrides, ensure_ascii=False)}")
    print(f"Classifier model: {out['classifierModel']}")
    print(f"API key         : {out['apiKey']}")
    print(f"Ollama URL      : {out['ollamaUrl']}")
    print(f"User markdown   : {out['userMarkdown']}")
    print(f"PreToolUse guard: {out['guardEnabled']}")
    print(f"Update source   : {out['updateRepo']} ({out['updateChannel']})")
    print(f"Config file     : {out['configPath']}")
    print(f"Discovery source: {out['discoverySource']}")
    print(f"Plugins         : {out['pluginsEnabled']} ON / {out['pluginsDisabled']} OFF (total {out['pluginsTotal']})")
    print(f"Routed OFF pkgs : {', '.join(out['routableDisabledPlugins']) or '(none)'}")
    print(f"Standalone MCPs : {out['standaloneMcpsTotal']} total | Routed OFF: {', '.join(out['routableDisabledMcps']) or '(none)'}")
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    cfg = load_effective_config()
    ws_paths = resolve_workspace_paths(args.workspace or None)
    exclude_dirs = set(cfg.get("excludeDirs") or []) | {"agy-plugin-router"}
    exclude_mcps = set(cfg.get("excludeMcps") or [])

    inv = discover_plugins(
        workspace_paths=ws_paths,
        include_builtin=bool(args.include_builtin or cfg["native"].get("includeBuiltin", False)),
        exclude_dirs=list(exclude_dirs) if args.routable_only else [],
        include_self=not args.routable_only,
    )
    standalone_mcps = discover_standalone_mcps(workspace_paths=ws_paths)
    if args.routable_only:
        standalone_mcps = [m for m in standalone_mcps if m["name"] not in exclude_mcps]

    if args.json:
        print(json.dumps({"plugins": inv, "standaloneMcps": standalone_mcps}, indent=2, ensure_ascii=False))
        return 0

    print(
        f"Source: {inv['source']} | Plugins ON: {len(inv['enabled'])} | OFF: {len(inv['disabled'])} "
        f"| Standalone MCPs: {len(standalone_mcps)}\n"
    )
    print("| Plugin | Dir | Status | Routed | MCP | Skills | Link |")
    print("| :--- | :--- | :--- | :--- | ---: | ---: | :--- |")
    for p in inv["all"]:
        status = "OFF" if p["disabled"] else "ON"
        routed = "No" if p["dir"] in exclude_dirs else "Yes"
        link = f"[{p['displayName']}](customization://{p['dir']})" if p.get("dirVerified", True) else "(dir unverified)"
        print(f"| {p['displayName']} | `{p['dir']}` | {status} | {routed} | {p['mcpCount']} | {p['skillCount']} | {link} |")

    if standalone_mcps:
        print("\n| Standalone MCP | Scope | Transport | Status | Routed | Tools | Target |")
        print("| :--- | :--- | :--- | :--- | :--- | ---: | :--- |")
        for m in standalone_mcps:
            status = "OFF" if m["disabled"] else "ON"
            routed = "No" if m["name"] in exclude_mcps else "Yes"
            print(
                f"| `{m['name']}` | {m['scope']} | {m['transport']} | {status} | {routed} | "
                f"{m.get('toolCount', 0)} | `{m.get('target', '')}` |"
            )
    return 0


def cmd_test(args: argparse.Namespace) -> int:
    cfg = load_effective_config()
    if args.mode:
        cfg["mode"] = args.mode
    ws_paths = resolve_workspace_paths(args.workspace or None)

    with tempfile.TemporaryDirectory(prefix="agy_router_test_") as tmp_dir:
        payload = {
            "conversationId": "cli-dry-run",
            "workspacePaths": ws_paths,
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
    if args.threshold is not None and (not math.isfinite(args.threshold) or args.threshold < 0.0 or args.threshold > 1.0):
        print("Error: --threshold must be a finite number between 0.0 and 1.0", file=sys.stderr)
        return 1

    try:
        if args.reset:
            updated = update_persisted_config(
                lambda _old: copy.deepcopy(DEFAULT_CONFIG),
                allow_corrupt_overwrite=True,
            )
        else:
            def _mutate(cfg: dict) -> dict:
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
                    cfg["classifier"]["confidenceThreshold"] = round(float(args.threshold), 2)
                if args.user_markdown is not None:
                    cfg["classifier"]["renderUserMarkdown"] = args.user_markdown == "on"
                if args.guard is not None:
                    cfg["guard"]["enabled"] = args.guard == "on"
                if args.refresh_steps is not None:
                    cfg["native"]["refreshIntervalSteps"] = max(1, args.refresh_steps)
                return cfg

            updated = update_persisted_config(_mutate)
    except ConfigReadError as exc:
        print(f"Error: {exc} (pass --reset to overwrite corrupted config)", file=sys.stderr)
        return 1

    eff_cfg = load_effective_config()
    eff_mode, eff_provider = resolve_runtime_mode(eff_cfg)
    print(f"Saved persisted config: {get_config_path()}")
    print(f"Persisted mode: {updated['mode']} -> Effective mode: {eff_mode} (provider={eff_provider})")
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    cfg = load_effective_config()
    upd_cfg = cfg.get("update", {}) if isinstance(cfg.get("update"), dict) else {}
    repo = str(upd_cfg.get("repo") or DEFAULT_UPDATE_REPO)
    channel = args.channel or str(upd_cfg.get("channel") or "auto")
    if args.check:
        res = check_for_updates(
            repo=repo,
            channel=channel,
            force=args.force,
            plugin_root=PLUGIN_ROOT,
        )
    else:
        res = apply_update(
            repo=repo,
            channel=channel,
            force_reinstall=args.force,
            plugin_root=PLUGIN_ROOT,
        )
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif not res.get("ok"):
        print(f"Update error: {res.get('error')}")
    elif args.check:
        if res.get("updateAvailable"):
            print(f"Update available: v{res['currentVersion']} -> v{res['latestVersion']} ({res.get('channel')})")
            print(f"URL: {res.get('htmlUrl')}")
        elif res.get("status") == "ahead":
            print(f"Local ahead of remote: local v{res['currentVersion']} > remote v{res.get('latestVersion')} ({res.get('channel')})")
        else:
            print(f"Up to date: v{res['currentVersion']} (latest v{res.get('latestVersion')}, source={res.get('channel')})")
    elif res.get("updated"):
        print(f"Updated v{res['previousVersion']} -> v{res['newVersion']} at {res['targetDir']}")
        print(res.get("restartHint", ""))
    else:
        print(f"Already up to date: v{res.get('currentVersion')}")
    return 0 if res.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agy-plugin-router", description="Plugin Router management CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show active mode, provider, and plugin/MCP counts")
    p_status.add_argument("--workspace", action="append", default=[], help="Optional workspace path (repeatable)")
    p_status.add_argument("--json", action="store_true", help="Output JSON")
    p_status.set_defaults(func=cmd_status)

    p_audit = sub.add_parser("audit", help="List installed plugins and standalone MCPs")
    p_audit.add_argument("--workspace", action="append", default=[], help="Optional workspace path (repeatable)")
    p_audit.add_argument("--include-builtin", action="store_true", help="Include built-in plugins")
    p_audit.add_argument("--routable-only", action="store_true", help="Show only non-excluded routing candidates")
    p_audit.add_argument("--json", action="store_true", help="Output JSON")
    p_audit.set_defaults(func=cmd_audit)

    p_test = sub.add_parser("test", help="Dry-run PreInvocation routing on a sample prompt")
    p_test.add_argument("prompt", help="Sample user prompt")
    p_test.add_argument("--mode", choices=["auto", "native", "classifier"], default="", help="Override mode for test")
    p_test.add_argument("--workspace", action="append", default=[], help="Optional workspace path (repeatable)")
    p_test.add_argument("--json", action="store_true", help="Output JSON")
    p_test.set_defaults(func=cmd_test)

    p_cfg = sub.add_parser("configure", help="Update persisted configuration in $PLUGIN_DATA/config.json")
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

    p_upd = sub.add_parser("update", help="Check or apply Plugin Router updates from GitHub")
    p_upd.add_argument("--check", action="store_true", help="Only check for newer versions without installing")
    p_upd.add_argument("--force", action="store_true", help="Bypass cache (--check) or force reinstall")
    p_upd.add_argument("--channel", choices=["auto", "release", "main"], default="", help="Override update channel")
    p_upd.add_argument("--json", action="store_true", help="Output JSON")
    p_upd.set_defaults(func=cmd_update)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
