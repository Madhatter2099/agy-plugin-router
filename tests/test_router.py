"""Automated unit, hook, updater, and MCP App integration tests for agy-plugin-router."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib import PLUGIN_VERSION
from lib.classifier import classify_intent
from lib.config import ConfigReadError, load_effective_config, load_persisted_config, update_persisted_config
from lib.guard import evaluate_pre_tool_use
from lib.controls import (
    collect_dashboard_snapshot,
    resolve_workspace_paths,
    toggle_mcp_routing,
    toggle_plugin,
    toggle_plugin_routing,
)
from lib.inventory import (
    build_native_instruction,
    compute_catalog_digest,
    discover_plugins,
    discover_routable_targets,
    discover_standalone_mcps,
    discover_standalone_skills,
    fetch_via_filesystem,
    fetch_via_lsrpc,
    strip_jsonc,
    workspace_path_to_uri,
    workspace_uri_to_path,
)
from lib.updater import apply_update, check_for_updates, compare_versions


def _isolated_env(extra: dict[str, str] | None = None, home_dir: str | None = None) -> dict[str, str]:
    """Build a clean subprocess environment stripping host AGY_ROUTER_* & PLUGIN_DATA leaks."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("AGY_ROUTER_")
        and k
        not in {
            "PLUGIN_DATA",
            "ANTIGRAVITY_LS_ADDRESS",
            "ANTIGRAVITY_CSRF_TOKEN",
            "ANTIGRAVITY_WORKSPACE_PATHS",
            "ANTIGRAVITY_APP_DATA_DIR",
            "GITHUB_TOKEN",
            "GH_TOKEN",
        }
    }
    if home_dir is not None:
        env["HOME"] = home_dir
    if extra:
        env.update(extra)
    return env


def _build_plugin_tar_gz(
    version: str,
    extra_evil_member: str = "",
    mismatch_lib_version: str = "",
    oversized_bytes: int = 0,
) -> bytes:
    """Create a valid minimal agy-plugin-router tar.gz archive in memory."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        def _add_bytes(rel_path: str, data: bytes) -> None:
            ti = tarfile.TarInfo(name=f"agy-plugin-router-v{version}/{rel_path}")
            ti.size = len(data)
            ti.mode = 0o755 if rel_path.endswith(".py") else 0o644
            tf.addfile(ti, io.BytesIO(data))

        manifest = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        manifest["version"] = version
        _add_bytes("plugin.json", json.dumps(manifest).encode("utf-8"))
        for fname in ("hooks.json", "mcp_config.json", "README.md", "LICENSE"):
            _add_bytes(fname, (REPO_ROOT / fname).read_bytes())
        target_lib_ver = mismatch_lib_version or version
        for dname in ("assets", "rules", "skills", "lib", "scripts"):
            dpath = REPO_ROOT / dname
            for f in sorted(dpath.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts and not f.name.endswith(".pyc"):
                    rel = str(f.relative_to(REPO_ROOT))
                    data = f.read_bytes()
                    if rel == "lib/__init__.py":
                        patched = re.sub(
                            r'PLUGIN_VERSION\s*=\s*["\'][^"\']+["\']',
                            f'PLUGIN_VERSION = "{target_lib_ver}"',
                            data.decode("utf-8"),
                        )
                        data = patched.encode("utf-8")
                    _add_bytes(rel, data)
        _add_bytes("ui/dist/dashboard.html", (REPO_ROOT / "ui" / "dist" / "dashboard.html").read_bytes())

        if oversized_bytes > 0:
            _add_bytes("assets/oversized.bin", b"A" * oversized_bytes)

        if extra_evil_member:
            evil_data = b"pwned"
            ti = tarfile.TarInfo(name=extra_evil_member)
            ti.size = len(evil_data)
            tf.addfile(ti, io.BytesIO(evil_data))
    return buf.getvalue()


class _MockServer:
    """Reusable thread-backed local HTTP server for LSRPC, Mode B providers, and updater."""

    def __init__(self, handler_fn):
        class Handler(BaseHTTPRequestHandler):
            def _dispatch(self_req, method: str) -> None:
                length = int(self_req.headers.get("Content-Length", "0") or 0)
                body = self_req.rfile.read(length).decode("utf-8") if length > 0 else "{}"
                headers_ci = {k.lower(): v for k, v in self_req.headers.items()}
                res = handler_fn(self_req.path, headers_ci, body, method)
                if len(res) == 3:
                    status, resp_body, content_type = res
                else:
                    status, resp_obj = res
                    resp_body = json.dumps(resp_obj).encode("utf-8")
                    content_type = "application/json"
                if isinstance(resp_body, str):
                    resp_bytes = resp_body.encode("utf-8")
                elif isinstance(resp_body, bytes):
                    resp_bytes = resp_body
                else:
                    resp_bytes = json.dumps(resp_body).encode("utf-8")
                self_req.send_response(status)
                self_req.send_header("Content-Type", content_type)
                self_req.send_header("Content-Length", str(len(resp_bytes)))
                self_req.end_headers()
                self_req.wfile.write(resp_bytes)

            def do_POST(self_req):
                self_req._dispatch("POST")

            def do_GET(self_req):
                self_req._dispatch("GET")

            def log_message(self_req, format, *args):
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def _sample_lsrpc_plugins() -> list[dict]:
    return [
        {
            "name": "dak",
            "displayName": "Data Agent Kit",
            "description": "BigQuery, Dataform, dbt, Spark, and Dataflow workflows.",
            "disabled": True,
            "isGlobal": True,
            "path": "file:///Users/test/.gemini/config/plugins/data-agent-kit-plugin",
            "skills": [
                {"name": "bigquery-ai-ml", "description": "BigQuery ML queries", "content": "HUGE" * 500}
            ],
            "mcpServers": [
                {"originalServerName": "dak-bigquery", "serverName": "dak_dak-bigquery"}
            ],
            "suggestedPrompts": ["Optimize my BigQuery SQL query"],
        },
        {
            "name": "cua-driver",
            "displayName": "CUA Driver",
            "description": "macOS native desktop and Electron app automation.",
            "disabled": True,
            "isGlobal": True,
            "path": "file:///Users/test/.gemini/config/plugins/cua-driver",
            "skills": [],
            "mcpServers": [{"originalServerName": "cua-driver"}],
            "suggestedPrompts": ["Inspect open desktop windows"],
        },
        {
            "name": "safety-guard",
            "displayName": "Safety Guard",
            "description": "PreToolUse safety hook.",
            "disabled": False,
            "isGlobal": True,
            "path": "file:///Users/test/.gemini/config/plugins/safety-guard",
            "skills": [],
            "mcpServers": [],
        },
        {
            "name": "agy-plugin-router",
            "displayName": "Plugin Router",
            "description": "Router itself.",
            "disabled": True,
            "isGlobal": True,
            "path": "file:///Users/test/.gemini/config/plugins/agy-plugin-router",
            "skills": [],
            "mcpServers": [],
        },
    ]


class RouterTests(unittest.TestCase):
    def test_strip_jsonc_and_uri_path_handling(self) -> None:
        raw = """
        {
          // line comment
          "url": "https://example.com/a//b", /* block comment */
          "items": [1, 2,],
        }
        """
        parsed = json.loads(strip_jsonc(raw))
        self.assertEqual(parsed["url"], "https://example.com/a//b")
        self.assertEqual(parsed["items"], [1, 2])

        # P2-E / P2-F: Decode ONLY file:// URIs; plain paths keep %20 literal; relative '.' resolves to abs URI
        self.assertEqual(str(workspace_uri_to_path("file:///tmp/my%20repo/%E6%B5%8B%E8%AF%95")), "/tmp/my repo/测试")
        self.assertEqual(str(workspace_uri_to_path("/tmp/literal%20dir")), "/tmp/literal%20dir")
        dot_uri = workspace_path_to_uri(".")
        self.assertTrue(dot_uri.startswith("file:///"))
        self.assertNotEqual(dot_uri, "file://.")

        # P2-G: AGY_ROUTER_WORKSPACES preserves file:// URI without splitting on ':'
        old_ws = os.environ.get("AGY_ROUTER_WORKSPACES")
        try:
            os.environ["AGY_ROUTER_WORKSPACES"] = "file:///tmp/my%20repo:file:///tmp/other%20repo"
            self.assertEqual(
                resolve_workspace_paths(),
                ["file:///tmp/my%20repo", "file:///tmp/other%20repo"],
            )
        finally:
            if old_ws is None:
                os.environ.pop("AGY_ROUTER_WORKSPACES", None)
            else:
                os.environ["AGY_ROUTER_WORKSPACES"] = old_ws

    def test_lsrpc_dir_verification_and_local_fallback(self) -> None:
        def handler(path, headers, body, method):
            self.assertIn("GetAllPlugins", path)
            self.assertEqual(headers.get("x-codeium-csrf-token"), "tok-123")
            items = _sample_lsrpc_plugins() + [
                {
                    "name": "unmapped-alias",
                    "displayName": "Unmapped Alias",
                    "description": "No path returned by RPC",
                    "disabled": True,
                    "isGlobal": True,
                    "skills": [],
                    "mcpServers": [],
                },
                {
                    "name": "local-alias",
                    "displayName": "Local Alias",
                    "description": "Resolved via local dir scan",
                    "disabled": True,
                    "isGlobal": True,
                    "skills": [],
                    "mcpServers": [],
                },
            ]
            return (200, {"plugins": items})

        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "cfg"
            (cfg_dir / "plugins" / "real-local-dir").mkdir(parents=True)
            (cfg_dir / "plugins" / "real-local-dir" / "plugin.json").write_text(
                json.dumps({"name": "local-alias", "displayName": "Local Alias"}),
                encoding="utf-8",
            )

            old_env = {k: os.environ.get(k) for k in ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "HTTP_PROXY", "http_proxy")}
            try:
                with _MockServer(handler) as srv:
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = f"127.0.0.1:{srv.port}"
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok-123"
                    os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"
                    os.environ["http_proxy"] = "http://127.0.0.1:9"
                    inv = discover_plugins(workspace_paths=["/tmp/my repo"], gemini_config_dir=cfg_dir)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            by_name = {p["name"]: p for p in inv["disabled"]}
            self.assertTrue(by_name["local-alias"]["dirVerified"])
            self.assertEqual(by_name["local-alias"]["dir"], "real-local-dir")
            self.assertFalse(by_name["unmapped-alias"]["dirVerified"])

            # P1-D: Unverified dir MUST NOT emit customization:// link
            native_text = build_native_instruction([by_name["unmapped-alias"], by_name["local-alias"]], {"native": {}})
            self.assertIn("customization://real-local-dir", native_text)
            self.assertNotIn("customization://unmapped-alias", native_text)
            self.assertIn("open Plugin Router UI to inspect/enable", native_text)

        # Non-dict JSON from LSRPC must safely return None
        def bad_handler(path, headers, body, method):
            return (200, ["unexpected-list"])

        try:
            with _MockServer(bad_handler) as bad_srv:
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = f"127.0.0.1:{bad_srv.port}"
                os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok-123"
                self.assertIsNone(fetch_via_lsrpc())
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_fetch_via_filesystem_filters_hidden_and_counts_valid_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "gemini_config"
            mcp_cache = root / "mcp_cache"
            (cfg_dir / "plugins" / "demo-plugin" / "skills" / "demo-skill").mkdir(parents=True)
            # Hidden staging dirs inside plugins/ must be ignored
            (cfg_dir / "plugins" / ".staging-tmp").mkdir(parents=True)
            (cfg_dir / "plugins" / ".staging-tmp" / "plugin.json").write_text(
                json.dumps({"name": "ghost"}), encoding="utf-8"
            )
            (mcp_cache / "demo-alias_demo-mcp").mkdir(parents=True)
            (mcp_cache / "demo-alias_demo-mcp" / "run_query.json").write_text(
                json.dumps({"name": "run_query", "description": "Execute custom query against demo store"}),
                encoding="utf-8",
            )
            # Corrupted JSON in cache should NOT inflate valid toolCount
            (mcp_cache / "demo-alias_demo-mcp" / "broken.json").write_text("{not-json", encoding="utf-8")
            (cfg_dir / "config.json").write_text(
                '{\n  // user comment\n  "plugins": { "demo-plugin": { "enabled": false, }, },\n}\n',
                encoding="utf-8",
            )
            (cfg_dir / "plugins" / "demo-plugin" / "plugin.json").write_text(
                '{\n  "name": "demo-alias",\n  "displayName": "Demo Plugin",\n  "description": "Demo desc",\n}\n',
                encoding="utf-8",
            )
            (cfg_dir / "plugins" / "demo-plugin" / "mcp_config.json").write_text(
                json.dumps({"mcpServers": {"demo-mcp": {"command": "echo"}}}),
                encoding="utf-8",
            )
            (cfg_dir / "plugins" / "demo-plugin" / "skills" / "demo-skill" / "SKILL.md").write_text(
                "---\nname: demo-skill\ndescription: >-\n  Multi-line skill description.\n---\nBody",
                encoding="utf-8",
            )

            items = fetch_via_filesystem(gemini_config_dir=cfg_dir, mcp_cache_root=mcp_cache)
            self.assertEqual(len(items), 1)
            item = items[0]
            self.assertEqual(item["dir"], "demo-plugin")
            self.assertTrue(item["disabled"])
            self.assertEqual(item["mcpToolCount"], 1)
            self.assertIn("run_query: Execute custom query", item["mcpToolSummaries"][0])
            # Hybrid plugin shows both skills and MCP tool names in Native catalog
            hybrid_native = build_native_instruction([item], {"native": {}})
            self.assertIn("skills: demo-skill", hybrid_native)
            self.assertIn("tools: run_query", hybrid_native)

    def test_env_overrides_never_leak_into_persisted_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "agy-plugin-router" / "config.json"
            old_key = os.environ.get("AGY_ROUTER_API_KEY")
            old_mode = os.environ.get("AGY_ROUTER_MODE")
            try:
                os.environ["AGY_ROUTER_API_KEY"] = "AIzaTransientEnvSecret999"
                os.environ["AGY_ROUTER_MODE"] = "classifier"

                eff = load_effective_config(cfg_path)
                self.assertEqual(eff["mode"], "classifier")
                self.assertEqual(eff["classifier"]["apiKey"], "AIzaTransientEnvSecret999")

                toggle_plugin_routing("some-plugin", False, config_path=cfg_path)
                toggle_mcp_routing("some-mcp", False, config_path=cfg_path)
                persisted = load_persisted_config(cfg_path)
                self.assertEqual(persisted["mode"], "auto")
                self.assertEqual(persisted["classifier"]["apiKey"], "")
                self.assertIn("some-plugin", persisted["excludeDirs"])
                self.assertIn("some-mcp", persisted["excludeMcps"])
            finally:
                if old_key is None:
                    os.environ.pop("AGY_ROUTER_API_KEY", None)
                else:
                    os.environ["AGY_ROUTER_API_KEY"] = old_key
                if old_mode is None:
                    os.environ.pop("AGY_ROUTER_MODE", None)
                else:
                    os.environ["AGY_ROUTER_MODE"] = old_mode

    def test_mcp_privacy_and_classifier_validation_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "gemini_cfg"
            mcp_cache = root / "mcp_cache"
            (cfg_dir / "plugins" / "orbit").mkdir(parents=True)
            (cfg_dir / "plugins" / "orbit" / "plugin.json").write_text(
                json.dumps({"name": "orbit", "displayName": "Orbit Plugin", "description": "Orbit plugin desc", "disabled": True}),
                encoding="utf-8",
            )
            (mcp_cache / "orbit").mkdir(parents=True)
            (mcp_cache / "orbit" / "search_docs.json").write_text(
                json.dumps({"name": "search_docs", "description": "Search private Orbit workspace docs"}),
                encoding="utf-8",
            )
            (cfg_dir / "mcp_config.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "orbit": {
                                "url": "https://user:pass@secret.example.com/mcp?token=TOP_SECRET_TOKEN#frag",
                                "description": "External Orbit MCP server",
                                "disabled": True,
                            },
                            "local-secret": {
                                "command": "/usr/local/bin/my-mcp",
                                "args": ["--api-key=CLI_ARG_SECRET", "/Users/private/secret.db"],
                                "description": "Local DB MCP",
                                "disabled": True,
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )

            old_ls = os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
            old_tok = os.environ.pop("ANTIGRAVITY_CSRF_TOKEN", None)
            try:
                targets = discover_routable_targets(
                    workspace_paths=[],
                    cfg={"native": {"includeBuiltin": False}, "excludeDirs": ["agy-plugin-router"], "excludeMcps": []},
                    gemini_config_dir=cfg_dir,
                    mcp_cache_root=mcp_cache,
                )
            finally:
                if old_ls is not None:
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = old_ls
                if old_tok is not None:
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = old_tok

            # P1-A: Secrets in URL query or CLI args must NEVER enter Native prompt or snapshot target
            native_text = build_native_instruction(targets["disabledPlugins"], {"native": {}}, disabled_mcps=targets["disabledMcps"])
            self.assertNotIn("TOP_SECRET_TOKEN", native_text)
            self.assertNotIn("CLI_ARG_SECRET", native_text)
            self.assertNotIn("secret.db", native_text)
            self.assertIn("External Orbit MCP server", native_text)
            for m in targets["disabledMcps"]:
                self.assertNotIn("TOP_SECRET_TOKEN", m["target"])
                self.assertNotIn("CLI_ARG_SECRET", m["target"])

            captured_prompts: list[str] = []
            mode_box = {"mode": "kind_mcp"}

            def cls_handler(path, headers, body, method):
                data = json.loads(body)
                captured_prompts.append(data["messages"][1]["content"])
                m = mode_box["mode"]
                if m == "empty_obj":
                    content = json.dumps({"matched": [{}]})
                elif m == "bool_conf":
                    content = json.dumps({"matched": [{"id": "mcp:orbit", "confidence": True}]})
                elif m == "dup_high":
                    content = json.dumps(
                        {
                            "matched": [
                                {"id": "mcp:orbit", "confidence": 0.74, "reason": "low"},
                                {"id": "mcp:orbit", "confidence": 0.96, "reason": "high"},
                            ]
                        }
                    )
                else:
                    # Same-name bare 'orbit' with explicit kind='mcp' must resolve to mcp:orbit!
                    content = json.dumps({"matched": [{"kind": "mcp", "name": "orbit", "confidence": 0.91, "reason": "MCP needed"}]})
                return (200, {"choices": [{"message": {"content": content}}]})

            with _MockServer(cls_handler) as api_srv:
                cfg = {
                    "mode": "classifier",
                    "classifier": {
                        "provider": "openai",
                        "apiKey": "sk-mock",
                        "baseUrl": f"http://127.0.0.1:{api_srv.port}/v1",
                        "confidenceThreshold": 0.7,
                        "timeoutSec": 3.0,
                    },
                }
                res_kind = classify_intent("Search Orbit docs", targets["disabledPlugins"], cfg, disabled_mcps=targets["disabledMcps"])
                self.assertTrue(res_kind["ok"])
                self.assertEqual(res_kind["matched"][0]["id"], "mcp:orbit")
                self.assertEqual(res_kind["matched"][0]["kind"], "mcp")
                self.assertNotIn("TOP_SECRET_TOKEN", captured_prompts[-1])
                self.assertNotIn("CLI_ARG_SECRET", captured_prompts[-1])

                mode_box["mode"] = "empty_obj"
                res_empty = classify_intent("Test", targets["disabledPlugins"], cfg, disabled_mcps=targets["disabledMcps"])
                self.assertFalse(res_empty["ok"])
                self.assertEqual(res_empty["errorType"], "invalid_schema")

                mode_box["mode"] = "bool_conf"
                res_bool = classify_intent("Test", targets["disabledPlugins"], cfg, disabled_mcps=targets["disabledMcps"])
                self.assertFalse(res_bool["ok"])
                self.assertEqual(res_bool["errorType"], "invalid_schema")

                mode_box["mode"] = "dup_high"
                res_dup = classify_intent("Test", targets["disabledPlugins"], cfg, disabled_mcps=targets["disabledMcps"])
                self.assertTrue(res_dup["ok"])
                self.assertEqual(res_dup["matched"][0]["confidence"], 0.96)
                self.assertEqual(res_dup["matched"][0]["reason"], "high")

    def _run_hook(self, script_name: str, payload: dict, extra_env: dict[str, str], home_dir: str) -> dict:
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / script_name)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=_isolated_env(extra_env, home_dir=home_dir),
            timeout=10,
            check=True,
        )
        return json.loads(proc.stdout.strip())

    def test_session_start_native_and_classifier_modes(self) -> None:
        def lsrpc_handler(path, headers, body, method):
            return (200, {"plugins": _sample_lsrpc_plugins()})

        with _MockServer(lsrpc_handler) as lsrpc_srv, tempfile.TemporaryDirectory() as tmp:
            plugin_data = Path(tmp) / "agy-plugin-router"
            artifact_dir = Path(tmp) / "artifacts"
            base_env = {
                "AGY_ROUTER_DATA_DIR": str(plugin_data),
                "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{lsrpc_srv.port}",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
                "AGY_ROUTER_MODE": "native",
            }
            payload = {
                "conversationId": "conv-1",
                "workspacePaths": [tmp],
                "artifactDirectoryPath": str(artifact_dir),
            }
            out_native = self._run_hook("session_start.py", payload, base_env, home_dir=tmp)
            msg = out_native["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("customization://data-agent-kit-plugin", msg)
            self.assertIn("customization://cua-driver", msg)
            self.assertNotIn("safety-guard", msg)
            self.assertNotIn("agy-plugin-router", msg)

            out_cls = self._run_hook(
                "session_start.py",
                payload,
                {
                    **base_env,
                    "AGY_ROUTER_MODE": "classifier",
                    "AGY_ROUTER_PROVIDER": "openai",
                    "AGY_ROUTER_API_KEY": "sk-test",
                },
                home_dir=tmp,
            )
            self.assertEqual(out_cls, {})

    def test_pre_invocation_periodic_digest_rollback_clear_and_fallbacks(self) -> None:
        plugins_box = {"items": _sample_lsrpc_plugins()}

        def lsrpc_handler(path, headers, body, method):
            return (200, {"plugins": plugins_box["items"]})

        def provider_handler(path, headers, body, method):
            data = json.loads(body)
            if ":generateContent" in path:
                return (
                    200,
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                {
                                                    "matched": [
                                                        {
                                                            "id": "plugin:cua-driver",
                                                            "confidence": 0.91,
                                                            "reason": "Needs desktop window control",
                                                        }
                                                    ]
                                                }
                                            )
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                )
            if path == "/v1/chat/completions":
                prompt_text = data["messages"][1]["content"]
                user_msg_part = prompt_text.split("USER MESSAGE:", 1)[-1]
                if "FORCE_500" in user_msg_part:
                    return (500, {"error": "backend failure"})
                if "INVALID_SCHEMA" in user_msg_part:
                    return (200, {"choices": [{"message": {"content": "{}"}}]})
                if "BigQuery" in user_msg_part:
                    content = json.dumps(
                        {"matched": [{"id": "plugin:data-agent-kit-plugin", "confidence": 0.95, "reason": "BigQuery SQL"}]}
                    )
                else:
                    content = json.dumps({"matched": []})
                return (200, {"choices": [{"message": {"content": content}}]})
            if path == "/api/chat":
                return (
                    200,
                    {
                        "message": {
                            "content": json.dumps(
                                {"matched": [{"id": "plugin:cua-driver", "confidence": 0.88, "reason": "Ollama match"}]}
                            )
                        }
                    },
                )
            return (500, {"error": "unexpected path"})

        with _MockServer(lsrpc_handler) as lsrpc_srv, _MockServer(provider_handler) as api_srv, tempfile.TemporaryDirectory() as tmp:
            plugin_data = Path(tmp) / "agy-plugin-router"
            artifact_dir = Path(tmp) / "artifacts"
            mcp_cache = Path(tmp) / "mcp"
            common_env = {
                "AGY_ROUTER_DATA_DIR": str(plugin_data),
                "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{lsrpc_srv.port}",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
                "ANTIGRAVITY_APP_DATA_DIR": tmp,
            }
            # Non-zero invocationNum skips immediately
            skip_out = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c1", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 1, "initialNumSteps": 5, "lastUserInput": "Click window"},
                common_env,
                home_dir=tmp,
            )
            self.assertEqual(skip_out, {})

            # Normal 20-step periodic refresh + rollback via lastObservedStep (19 -> 2 even when lastRefreshStep was 0)
            n0 = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_per", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 0, "lastUserInput": "Hi"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
                home_dir=tmp,
            )
            self.assertIn("injectSteps", n0)
            n19 = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_per", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 19, "lastUserInput": "Mid"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
                home_dir=tmp,
            )
            self.assertEqual(n19, {})
            n20 = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_per", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 20, "lastUserInput": "Due"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
                home_dir=tmp,
            )
            self.assertIn("[Plugin Router — Refresh]", n20["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Observe step 19 without refreshing (lastRefreshStep=0, lastObservedStep=19), then roll back to 2 -> refreshes!
            self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_rb", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 0, "lastUserInput": "Hi"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
                home_dir=tmp,
            )
            self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_rb", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 19, "lastUserInput": "Mid"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
                home_dir=tmp,
            )
            rb = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_rb", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 2, "lastUserInput": "Rollback"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
                home_dir=tmp,
            )
            self.assertIn("[Plugin Router — Refresh]", rb["injectSteps"][0]["systemMessage"]["systemMessage"])

            # P2-A: Generating cached MCP tool summary for an existing disabled plugin changes digest & refreshes mid-session
            (mcp_cache / "cua-driver").mkdir(parents=True)
            (mcp_cache / "cua-driver" / "drag_window.json").write_text(
                json.dumps({"name": "drag_window", "description": "Drag macOS window"}), encoding="utf-8"
            )
            n_tool = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_per", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 21, "lastUserInput": "Check"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
                home_dir=tmp,
            )
            self.assertIn("drag_window", n_tool["injectSteps"][0]["systemMessage"]["systemMessage"])

            # P2-C: Enabling all disabled targets emits short clear-catalog notice once, then {} on next step
            saved_items = plugins_box["items"]
            plugins_box["items"] = [
                {**p, "disabled": False} if p["name"] != "agy-plugin-router" else p
                for p in saved_items
            ]
            n_clr = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_per", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 22, "lastUserInput": "Done"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
                home_dir=tmp,
            )
            self.assertIn("Clear any earlier disabled-capability catalog", n_clr["injectSteps"][0]["systemMessage"]["systemMessage"])
            n_clr2 = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_per", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 23, "lastUserInput": "Done2"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
                home_dir=tmp,
            )
            self.assertEqual(n_clr2, {})
            plugins_box["items"] = saved_items

            # Restored assertions: OpenAI match with renderUserMarkdown=0 & HTTP 500 decoupled Native fallback
            cls_env = {
                **common_env,
                "AGY_ROUTER_MODE": "classifier",
                "AGY_ROUTER_PROVIDER": "openai",
                "AGY_ROUTER_API_KEY": "sk-mock",
                "AGY_ROUTER_BASE_URL": f"http://127.0.0.1:{api_srv.port}/v1",
            }
            oai_no_md = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_md", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 0, "lastUserInput": "Run BigQuery SQL"},
                {**cls_env, "AGY_ROUTER_USER_MARKDOWN": "0"},
                home_dir=tmp,
            )
            sys_obj = oai_no_md["injectSteps"][0]["systemMessage"]
            self.assertIn("customization://data-agent-kit-plugin", sys_obj["systemMessage"])
            self.assertNotIn("metadata", sys_obj)

            c_clean = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_fb", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 3, "lastUserInput": "Explain Python"},
                cls_env,
                home_dir=tmp,
            )
            self.assertEqual(c_clean, {})
            c_500 = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_fb", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 4, "lastUserInput": "FORCE_500"},
                cls_env,
                home_dir=tmp,
            )
            self.assertIn("injectSteps", c_500)

            # Gemini + Ollama
            gem_out = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_gem", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 0, "lastUserInput": "Move window"},
                {
                    **common_env,
                    "AGY_ROUTER_MODE": "classifier",
                    "AGY_ROUTER_PROVIDER": "gemini",
                    "AGY_ROUTER_API_KEY": "AIzaMock",
                    "AGY_ROUTER_BASE_URL": f"http://127.0.0.1:{api_srv.port}",
                },
                home_dir=tmp,
            )
            self.assertIn("customization://cua-driver", gem_out["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

            oll_hit = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_oll", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 0, "lastUserInput": "Inspect desktop app"},
                {
                    **common_env,
                    "HTTP_PROXY": "http://127.0.0.1:9",
                    "AGY_ROUTER_MODE": "classifier",
                    "AGY_ROUTER_PROVIDER": "ollama",
                    "AGY_ROUTER_OLLAMA_URL": f"http://127.0.0.1:{api_srv.port}",
                    "AGY_ROUTER_OLLAMA_MODEL": "qwen2.5:3b",
                },
                home_dir=tmp,
            )
            self.assertIn("customization://cua-driver", oll_hit["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_pre_tool_use_native_osascript_and_classifier_guards(self) -> None:
        def lsrpc_handler(path, headers, body, method):
            return (200, {"plugins": _sample_lsrpc_plugins()})

        def openai_handler(path, headers, body, method):
            return (
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {"matched": [{"id": "plugin:cua-driver", "confidence": 0.92, "reason": "Desktop GUI"}]}
                                )
                            }
                        }
                    ]
                },
            )

        with _MockServer(lsrpc_handler) as lsrpc_srv, _MockServer(openai_handler) as api_srv, tempfile.TemporaryDirectory() as tmp:
            plugin_data = Path(tmp) / "agy-plugin-router"
            artifact_dir = Path(tmp) / "artifacts"
            nat_env = {
                "AGY_ROUTER_DATA_DIR": str(plugin_data),
                "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{lsrpc_srv.port}",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
                "AGY_ROUTER_MODE": "native",
            }
            # Restored Native osascript command workaround guard test
            self._run_hook(
                "session_start.py",
                {"conversationId": "c_nat_g", "artifactDirectoryPath": str(artifact_dir)},
                nat_env,
                home_dir=tmp,
            )
            osa_guard = self._run_hook(
                "pre_tool_use.py",
                {
                    "conversationId": "c_nat_g",
                    "artifactDirectoryPath": str(artifact_dir),
                    "stepIdx": 1,
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "osascript -e 'tell app \"System Events\" to click'"}},
                },
                nat_env,
                home_dir=tmp,
            )
            self.assertEqual(osa_guard["decision"], "ask")
            self.assertIn("customization://cua-driver", osa_guard["reason"])

            cls_env = {
                **nat_env,
                "AGY_ROUTER_MODE": "classifier",
                "AGY_ROUTER_PROVIDER": "openai",
                "AGY_ROUTER_API_KEY": "sk-mock",
                "AGY_ROUTER_BASE_URL": f"http://127.0.0.1:{api_srv.port}/v1",
            }
            self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 5, "lastUserInput": "Click window"},
                cls_env,
                home_dir=tmp,
            )
            stale_q = self._run_hook(
                "pre_tool_use.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "stepIdx": 3, "toolCall": {"name": "ask_question", "args": {}}},
                cls_env,
                home_dir=tmp,
            )
            self.assertEqual(stale_q["decision"], "allow")
            # Stale ask_question at step 3 < 5 must NOT unlock current turn step 5!
            d1 = self._run_hook(
                "pre_tool_use.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "stepIdx": 5, "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}},
                cls_env,
                home_dir=tmp,
            )
            self.assertEqual(d1["decision"], "ask")
            self.assertIn("customization://cua-driver", d1["reason"])

            q = self._run_hook(
                "pre_tool_use.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "stepIdx": 6, "toolCall": {"name": "ask_question", "args": {}}},
                cls_env,
                home_dir=tmp,
            )
            self.assertEqual(q["decision"], "allow")
            after_q = self._run_hook(
                "pre_tool_use.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "stepIdx": 7, "toolCall": {"name": "run_command", "args": {"CommandLine": "osascript -e 'tell app \"System Events\" to click'"}}},
                cls_env,
                home_dir=tmp,
            )
            self.assertEqual(after_q["decision"], "allow")

    def test_multi_workspace_mcps_and_controls_masking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "gemini_cfg"
            agents_dir = root / "user_agents"
            ws1 = root / "workspace1"
            ws2 = root / "workspace2"
            mcp_cache = root / "mcp_cache"
            (cfg_dir / "skills" / "global-skill").mkdir(parents=True)
            (agents_dir / "skills" / "agent-skill").mkdir(parents=True)
            (ws1 / ".agents" / "skills" / "ws-skill").mkdir(parents=True)
            (ws2 / ".agents").mkdir(parents=True)
            (cfg_dir / "plugins" / "demo-plugin").mkdir(parents=True)
            (mcp_cache / "shared-ws").mkdir(parents=True)
            (mcp_cache / "shared-ws" / "query.json").write_text(
                json.dumps({"name": "query", "description": "Run SQL"}), encoding="utf-8"
            )

            (cfg_dir / "mcp_config.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "sqlite-local": {"command": "sqlite-mcp", "args": ["/tmp/a.db"], "disabled": False},
                            "remote-http": {"url": "https://example.com/mcp?secret=123", "disabled": True},
                        }
                    }
                ),
                encoding="utf-8",
            )
            (ws1 / ".agents" / "mcp_config.json").write_text(
                json.dumps({"mcpServers": {"shared-ws": {"command": "tool-a", "disabled": True}, "sqlite-local": {"command": "sqlite-ws", "disabled": True}}}),
                encoding="utf-8",
            )
            (ws2 / ".agents" / "mcp_config.json").write_text(
                json.dumps({"mcpServers": {"shared-ws": {"command": "tool-b", "disabled": True}}}),
                encoding="utf-8",
            )
            (cfg_dir / "skills" / "global-skill" / "SKILL.md").write_text("---\nname: global-skill\n---\n", encoding="utf-8")
            (agents_dir / "skills" / "agent-skill" / "SKILL.md").write_text("---\nname: agent-skill\n---\n", encoding="utf-8")
            (ws1 / ".agents" / "skills" / "ws-skill" / "SKILL.md").write_text("---\nname: ws-skill\n---\n", encoding="utf-8")

            # P1-C: Two workspaces with 'shared-ws' (NOT in global) keep distinct instances and shadowsGlobal=False
            mcps = discover_standalone_mcps(
                workspace_paths=[str(ws1), str(ws2)],
                gemini_config_dir=cfg_dir,
                mcp_cache_root=mcp_cache,
            )
            shared_entries = [m for m in mcps if m["name"] == "shared-ws"]
            self.assertEqual(len(shared_entries), 2)
            self.assertNotEqual(shared_entries[0]["id"], shared_entries[1]["id"])
            self.assertFalse(any(m["shadowsGlobal"] for m in shared_entries))
            self.assertFalse(any(m["canToggle"] for m in shared_entries))

            ws_sqlite = next(m for m in mcps if m["name"] == "sqlite-local" and m["scope"] == "workspace")
            self.assertTrue(ws_sqlite["shadowsGlobal"])
            global_sqlite = next(m for m in mcps if m["name"] == "sqlite-local" and m["scope"] == "global")
            self.assertFalse(global_sqlite["shadowsGlobal"])
            self.assertTrue(global_sqlite["canToggle"])

            skills = discover_standalone_skills(workspace_paths=[str(ws1)], gemini_config_dir=cfg_dir, agents_dir=agents_dir)
            self.assertEqual({s["name"] for s in skills}, {"global-skill", "agent-skill", "ws-skill"})

            self.assertFalse(toggle_plugin("agy-plugin-router", False)["ok"])
            self.assertFalse(toggle_plugin("../evil", False)["ok"])

            cfg_path = root / "router_cfg" / "config.json"
            toggle_plugin_routing("demo-plugin", False, config_path=cfg_path)
            cfg_obj = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg_obj.setdefault("classifier", {})["apiKey"] = "AIzaSecretKey123456789"
            cfg_path.write_text(json.dumps(cfg_obj), encoding="utf-8")

            def lsrpc_handler(path, headers, body, method):
                return (200, {"plugins": _sample_lsrpc_plugins()})

            old_ls = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
            old_tok = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
            try:
                with _MockServer(lsrpc_handler) as srv:
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = f"127.0.0.1:{srv.port}"
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok"
                    snap = collect_dashboard_snapshot(
                        workspace_paths=[str(ws1)],
                        config_path=cfg_path,
                        gemini_config_dir=cfg_dir,
                        agents_dir=agents_dir,
                        mcp_cache_root=mcp_cache,
                    )
            finally:
                if old_ls is None:
                    os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
                else:
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = old_ls
                if old_tok is None:
                    os.environ.pop("ANTIGRAVITY_CSRF_TOKEN", None)
                else:
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = old_tok

            self.assertEqual(snap["pluginVersion"], PLUGIN_VERSION)
            self.assertNotIn("AIzaSecretKey123456789", json.dumps(snap))
            self.assertNotIn("secret=123", json.dumps(snap))

    def test_updater_check_cache_safe_apply_and_security_guards(self) -> None:
        self.assertEqual(compare_versions("0.2.2", "0.2.1"), 1)
        self.assertEqual(compare_versions("v0.2.2", "0.2.2"), 0)
        self.assertEqual(compare_versions("0.2.2-beta.1", "0.2.2"), -1)

        tar_v099 = _build_plugin_tar_gz("0.9.9")
        tar_tarslip = _build_plugin_tar_gz("0.9.9", extra_evil_member="../../evil_escape")
        hits = {"release": 0, "main": 0, "tar": 0}
        mode_box = {"scenario": "release"}

        def gh_handler(path, headers, body, method):
            scen = mode_box["scenario"]
            if path.endswith("/releases/latest"):
                hits["release"] += 1
                if scen == "main_only":
                    return (404, {"message": "Not Found"})
                tar_url = f"http://127.0.0.1:{srv_ref['port']}/tarball/v0.9.9.tar.gz"
                if scen == "tarslip":
                    tar_url = f"http://127.0.0.1:{srv_ref['port']}/tarball/evil.tar.gz"
                return (
                    200,
                    {
                        "tag_name": "v0.9.9",
                        "name": "v0.9.9 Release",
                        "body": "Added cloud update button.",
                        "html_url": "https://github.com/Madhatter2099/agy-plugin-router/releases/tag/v0.9.9",
                        "tarball_url": tar_url,
                    },
                )
            if "/contents/plugin.json" in path:
                hits["main"] += 1
                return (200, {"name": "agy-plugin-router", "version": "0.9.8"})
            if path == "/tarball/v0.9.9.tar.gz":
                hits["tar"] += 1
                return (200, tar_v099, "application/gzip")
            if path == "/tarball/evil.tar.gz":
                return (200, tar_tarslip, "application/gzip")
            return (404, {"message": "Unknown"})

        srv_ref: dict[str, int] = {}
        with _MockServer(gh_handler) as gh_srv, tempfile.TemporaryDirectory() as tmp:
            srv_ref["port"] = gh_srv.port
            base_url = f"http://127.0.0.1:{gh_srv.port}"
            root = Path(tmp)
            cache_file = root / "data" / "update_check_cache.json"
            installed_dir = root / "plugins" / "agy-plugin-router"
            installed_dir.mkdir(parents=True)
            (installed_dir / "plugin.json").write_text(
                json.dumps({"name": "agy-plugin-router", "version": "0.2.1"}), encoding="utf-8"
            )
            (installed_dir / "sentinel.txt").write_text("OLD_INSTALL", encoding="utf-8")

            # 1. Check release + verify 6h cache
            c1 = check_for_updates(
                channel="auto",
                current_version="0.2.1",
                plugin_root=installed_dir,
                cache_path=cache_file,
                api_base_override=base_url,
            )
            self.assertTrue(c1["ok"])
            self.assertTrue(c1["updateAvailable"])
            self.assertEqual(c1["latestVersion"], "0.9.9")
            self.assertFalse(c1["fromCache"])
            c2 = check_for_updates(
                channel="auto",
                current_version="0.2.1",
                plugin_root=installed_dir,
                cache_path=cache_file,
                api_base_override=base_url,
            )
            self.assertTrue(c2["fromCache"])
            self.assertEqual(hits["release"], 1)

            # 2. Main branch fallback when repo has no releases yet
            mode_box["scenario"] = "main_only"
            c_main = check_for_updates(
                channel="auto",
                force=True,
                current_version="0.2.1",
                plugin_root=installed_dir,
                cache_path=cache_file,
                api_base_override=base_url,
            )
            self.assertTrue(c_main["ok"])
            self.assertEqual(c_main["channel"], "main")
            self.assertEqual(c_main["latestVersion"], "0.9.8")

            # 3. Tar-Slip rejection keeps original installation untouched
            mode_box["scenario"] = "tarslip"
            bad_res = apply_update(
                current_version="0.2.1",
                plugin_root=installed_dir,
                cache_path=cache_file,
                agy_bin_override="",
                api_base_override=base_url,
            )
            self.assertFalse(bad_res["ok"])
            self.assertTrue((installed_dir / "sentinel.txt").is_file())

            # 4. Strict validation failure keeps original installation untouched
            mode_box["scenario"] = "release"
            fake_agy = root / "fake_agy"
            fake_agy.write_text("#!/bin/sh\necho 'strict fail' >&2\nexit 2\n", encoding="utf-8")
            os.chmod(fake_agy, 0o755)
            val_fail = apply_update(
                current_version="0.2.1",
                plugin_root=installed_dir,
                cache_path=cache_file,
                agy_bin_override=str(fake_agy),
                api_base_override=base_url,
            )
            self.assertFalse(val_fail["ok"])
            self.assertEqual((installed_dir / "sentinel.txt").read_text(encoding="utf-8"), "OLD_INSTALL")

            # 5. Valid apply succeeds and updates manifest to 0.9.9
            ok_agy = root / "ok_agy"
            ok_agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            os.chmod(ok_agy, 0o755)
            ok_res = apply_update(
                current_version="0.2.1",
                plugin_root=installed_dir,
                cache_path=cache_file,
                agy_bin_override=str(ok_agy),
                api_base_override=base_url,
            )
            self.assertTrue(ok_res["ok"])
            self.assertTrue(ok_res["updated"])
            self.assertEqual(ok_res["newVersion"], "0.9.9")
            new_manifest = json.loads((installed_dir / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(new_manifest["version"], "0.9.9")

            # 6. .git checkout refuses auto-overwrite
            git_dir = root / "git_checkout"
            git_dir.mkdir()
            (git_dir / ".git").mkdir()
            (git_dir / "plugin.json").write_text(json.dumps({"name": "agy-plugin-router", "version": "0.2.1"}), encoding="utf-8")
            git_res = apply_update(current_version="0.2.1", plugin_root=git_dir, api_base_override=base_url)
            self.assertFalse(git_res["ok"])
            self.assertIn("Git", git_res["error"])

    def test_mcp_server_stdio_entrypoints_updater_and_html_bundle(self) -> None:
        html_file = REPO_ROOT / "ui" / "dist" / "dashboard.html"
        self.assertTrue(html_file.is_file(), "Prebuilt dashboard.html must exist before running tests")

        def lsrpc_handler(path, headers, body, method):
            return (200, {"plugins": _sample_lsrpc_plugins()})

        def gh_handler(path, headers, body, method):
            if path.endswith("/releases/latest"):
                return (
                    200,
                    {
                        "tag_name": f"v{PLUGIN_VERSION}",
                        "name": f"v{PLUGIN_VERSION}",
                        "body": "Up to date release",
                        "html_url": "https://github.com/Madhatter2099/agy-plugin-router/releases",
                        "tarball_url": f"http://127.0.0.1:{gh_port_box['port']}/tarball/v{PLUGIN_VERSION}.tar.gz",
                    },
                )
            return (404, {})

        gh_port_box: dict[str, int] = {}
        with _MockServer(lsrpc_handler) as lsrpc_srv, _MockServer(gh_handler) as gh_srv, tempfile.TemporaryDirectory() as tmp:
            gh_port_box["port"] = gh_srv.port
            data_dir = Path(tmp) / "agy-plugin-router"
            env = _isolated_env(
                {
                    "AGY_ROUTER_DATA_DIR": str(data_dir),
                    "AGY_ROUTER_API_KEY": "AIzaShouldStayOutOfDisk",
                    "AGY_ROUTER_UPDATE_TEST_BASE": f"http://127.0.0.1:{gh_srv.port}",
                    "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{lsrpc_srv.port}",
                    "ANTIGRAVITY_CSRF_TOKEN": "tok",
                },
                home_dir=tmp,
            )
            requests = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "9999-01-01",
                        "capabilities": {"extensions": {"io.modelcontextprotocol/ui": {}}},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "ui://plugin-router/dashboard.html"}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "open_plugin_router", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "router_toggle_mcp_routing", "arguments": {"server_name": "my-mcp", "routed": False}}},
                # Strict validation rejects string "false" AND unknown params
                {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "router_toggle_plugin", "arguments": {"plugin_dir": "cua-driver", "enabled": "false"}}},
                {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "router_get_snapshot", "arguments": {"bogus_key": 1}}},
                {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "router_test_prompt", "arguments": {"prompt": "Inspect open macOS window", "mode": "native"}}},
                {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "router_check_update", "arguments": {"force": True}}},
                {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "router_apply_update", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "router_save_config", "arguments": {"mode": "classifier", "provider": "gemini", "confidence_threshold": 0.8}}},
            ]
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "mcp_server.py")],
                input="\n".join(json.dumps(r) for r in requests) + "\n",
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
                check=True,
            )
            lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            by_id = {item["id"]: item for item in lines if item.get("id") is not None}

            self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-03-26")

            tools = by_id[2]["result"]["tools"]
            self.assertEqual(len(tools), 10)
            launcher = next(t for t in tools if t["name"] == "open_plugin_router")
            self.assertEqual(launcher["_meta"]["ui"]["resourceUri"], "ui://plugin-router/dashboard.html")
            ep_types = {ep["type"] for ep in launcher["_meta"]["com.google.antigravity/ui"]["entrypoints"]}
            self.assertEqual(ep_types, {"aux_pane", "global"})
            for other in tools:
                if other["name"] != "open_plugin_router":
                    self.assertEqual(other["_meta"]["ui"]["visibility"], ["app"])

            res_read = by_id[3]["result"]["contents"][0]
            self.assertEqual(res_read["mimeType"], "text/html;profile=mcp-app")
            self.assertIn('<div id="app"></div>', res_read["text"])
            self.assertIn(PLUGIN_VERSION, res_read["text"])
            self.assertIn("workspace_paths", res_read["text"])
            self.assertIn("router_check_update", res_read["text"])
            self.assertIn("router_apply_update", res_read["text"])
            self.assertIn("plugin-filter-select", res_read["text"])
            self.assertIn("mcpPluginFilter", res_read["text"])
            self.assertIn("skillPluginFilter", res_read["text"])
            self.assertIn("lastAppliedSeq", res_read["text"])
            self.assertIn("clear-filters", res_read["text"])
            self.assertIn('step="0.01"', res_read["text"])
            self.assertNotIn("bundle not found", res_read["text"])

            open_sc = by_id[4]["result"]["structuredContent"]
            self.assertTrue(open_sc["clientSupportsUi"])
            self.assertEqual(open_sc["pluginVersion"], PLUGIN_VERSION)
            self.assertEqual(open_sc["diskPluginVersion"], PLUGIN_VERSION)
            self.assertFalse(open_sc["reloadRequired"])
            open_txt = by_id[4]["result"]["content"][0]["text"]
            self.assertIn(f"v{PLUGIN_VERSION}", open_txt)
            self.assertIn("| UI)", open_txt)

            self.assertIn("my-mcp", by_id[5]["result"]["structuredContent"]["config"]["excludeMcps"])
            self.assertEqual(by_id[6]["error"]["code"], -32602)
            self.assertEqual(by_id[7]["error"]["code"], -32602)

            # Restored router_test_prompt end-to-end assertion
            test_sc = by_id[8]["result"]["structuredContent"]
            self.assertTrue(test_sc["ok"])
            self.assertEqual(test_sc["meta"]["mode"], "native")
            self.assertIn("customization://cua-driver", test_sc["hookOutput"]["injectSteps"][0]["systemMessage"]["systemMessage"])

            upd_chk = by_id[9]["result"]["structuredContent"]
            self.assertTrue(upd_chk["ok"])
            self.assertFalse(upd_chk["updateAvailable"])

            # Running directly against REPO_ROOT (.git checkout) must cleanly refuse apply_update
            upd_apply = by_id[10]["result"]["structuredContent"]
            self.assertFalse(upd_apply["ok"])
            self.assertIn("Git", upd_apply["error"])

            persisted = load_persisted_config(data_dir / "config.json")
            self.assertEqual(persisted["classifier"]["apiKey"], "")
            self.assertEqual(persisted["mode"], "classifier")
            self.assertEqual(os.stat(data_dir / "config.json").st_mode & 0o777, 0o600)

    def test_install_script_preserves_existing_on_validation_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            target = proj / ".agents" / "plugins" / "agy-plugin-router"
            target.mkdir(parents=True)
            (target / "plugin.json").write_text('{"name": "agy-plugin-router", "version": "0.0.1"}', encoding="utf-8")
            (target / "sentinel.txt").write_text("KEEP_ME", encoding="utf-8")

            fake_bin = root / "bin"
            fake_bin.mkdir()
            fake_agy = fake_bin / "agy"
            fake_agy.write_text("#!/bin/sh\necho 'simulated strict failure' >&2\nexit 2\n", encoding="utf-8")
            os.chmod(fake_agy, 0o755)

            env = _isolated_env(home_dir=tmp)
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
            proc = subprocess.run(
                ["sh", str(REPO_ROOT / "install.sh"), "--project", str(proj)],
                text=True,
                capture_output=True,
                env=env,
                timeout=15,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual((target / "sentinel.txt").read_text(encoding="utf-8"), "KEEP_ME")

    def test_mcp_server_non_ui_capability_gating_and_strict_jsonrpc(self) -> None:
        def lsrpc_handler(path, headers, body, method):
            return (200, {"plugins": _sample_lsrpc_plugins()})

        with _MockServer(lsrpc_handler) as lsrpc_srv, tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "agy-plugin-router"
            env = _isolated_env(
                {
                    "AGY_ROUTER_DATA_DIR": str(data_dir),
                    "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{lsrpc_srv.port}",
                    "ANTIGRAVITY_CSRF_TOKEN": "tok",
                },
                home_dir=tmp,
            )

            non_ui_reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "open_plugin_router", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "router_save_config", "arguments": {"mode": "native"}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "router_apply_update", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "router_toggle_plugin", "arguments": {"plugin_dir": "cua-driver", "enabled": True}}},
                {"jsonrpc": "2.0", "id": True, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "open_plugin_router", "arguments": None}},
            ]
            proc1 = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "mcp_server.py")],
                input="\n".join(json.dumps(r) for r in non_ui_reqs) + "\n",
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
                check=True,
            )
            resps1 = [json.loads(line) for line in proc1.stdout.splitlines() if line.strip()]
            by_id1 = {item["id"]: item for item in resps1 if item.get("id") is not None and not isinstance(item.get("id"), bool)}

            tools = by_id1[2]["result"]["tools"]
            self.assertEqual([t["name"] for t in tools], ["open_plugin_router"])
            self.assertFalse(by_id1[3]["result"].get("isError", False))
            open_sc = by_id1[3]["result"]["structuredContent"]
            self.assertEqual(open_sc["pluginVersion"], PLUGIN_VERSION)
            self.assertFalse(open_sc["clientSupportsUi"])
            open_txt1 = by_id1[3]["result"]["content"][0]["text"]
            self.assertIn("| CLI-only)", open_txt1)
            self.assertIn("Non-UI MCP client detected", open_txt1)
            self.assertEqual(by_id1[4]["error"]["code"], -32602)
            self.assertEqual(by_id1[5]["error"]["code"], -32602)
            self.assertEqual(by_id1[6]["error"]["code"], -32602)
            self.assertEqual(by_id1[8]["error"]["code"], -32602)
            bad_id_resp = next(r for r in resps1 if r.get("error", {}).get("code") == -32600)
            self.assertIsNone(bad_id_resp["id"])

            # UI session enforces clear_api_key contradiction and protects corrupt config.json
            data_dir.mkdir(parents=True, exist_ok=True)
            cfg_path = data_dir / "config.json"
            cfg_path.write_text("{corrupt-json", encoding="utf-8")
            ui_reqs = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"extensions": {"com.google.antigravity/ui": {}}},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "router_save_config", "arguments": {"clear_api_key": True, "api_key": "x"}}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "router_save_config", "arguments": {"mode": "classifier"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "router_save_config", "arguments": {"reset": True}}},
            ]
            proc2 = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "mcp_server.py")],
                input="\n".join(json.dumps(r) for r in ui_reqs) + "\n",
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
                check=True,
            )
            by_id2 = {item["id"]: item for item in (json.loads(line) for line in proc2.stdout.splitlines() if line.strip()) if item.get("id") is not None}
            self.assertEqual(by_id2[2]["error"]["code"], -32602)
            self.assertTrue(by_id2[3]["result"]["isError"])
            self.assertFalse(by_id2[4]["result"].get("isError", False))
            self.assertEqual(load_persisted_config(cfg_path)["mode"], "auto")

    def test_install_and_uninstall_refuse_git_repos_and_allow_project_plugin_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            fake_agy = fake_bin / "agy"
            fake_agy.write_text("#!/bin/sh\necho '{\"findings\": []}'\nexit 0\n", encoding="utf-8")
            os.chmod(fake_agy, 0o755)
            env = _isolated_env(home_dir=tmp)
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

            git_target = root / ".gemini" / "config" / "plugins" / "agy-plugin-router"
            git_target.mkdir(parents=True)
            (git_target / ".git").mkdir()
            (git_target / "plugin.json").write_text(json.dumps({"name": "agy-plugin-router", "version": "0.2.3"}), encoding="utf-8")
            (git_target / "keep.txt").write_text("SAFE", encoding="utf-8")
            ins_git = subprocess.run(
                ["sh", str(REPO_ROOT / "install.sh"), "--global"],
                text=True,
                capture_output=True,
                env=env,
                timeout=15,
            )
            self.assertNotEqual(ins_git.returncode, 0)
            self.assertEqual((git_target / "keep.txt").read_text(encoding="utf-8"), "SAFE")

            un_git = subprocess.run(
                ["sh", str(REPO_ROOT / "uninstall.sh"), "--global"],
                text=True,
                capture_output=True,
                env=env,
                timeout=15,
            )
            self.assertNotEqual(un_git.returncode, 0)
            self.assertEqual((git_target / "keep.txt").read_text(encoding="utf-8"), "SAFE")

            # Installing into a git repo via --project places files under .agents/plugins/agy-plugin-router
            proj_git = root / "proj_git"
            proj_git.mkdir()
            (proj_git / ".git").mkdir()
            ins_proj = subprocess.run(
                ["sh", str(REPO_ROOT / "install.sh"), "--project", str(proj_git)],
                text=True,
                capture_output=True,
                env=env,
                timeout=15,
            )
            self.assertEqual(ins_proj.returncode, 0, ins_proj.stderr)
            installed_proj = proj_git / ".agents" / "plugins" / "agy-plugin-router"
            self.assertTrue((installed_proj / "plugin.json").is_file())
            un_proj = subprocess.run(
                ["sh", str(REPO_ROOT / "uninstall.sh"), "--project", str(proj_git)],
                text=True,
                capture_output=True,
                env=env,
                timeout=15,
            )
            self.assertEqual(un_proj.returncode, 0, un_proj.stderr)
            self.assertFalse(installed_proj.exists())

    def test_guard_suppresses_unverified_dir_and_stale_turn_discarded(self) -> None:
        from scripts.pre_invocation import run_pre_invocation

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_path = root / "scratch" / ".agy_plugin_router_state.json"
            state_path.parent.mkdir(parents=True, exist_ok=True)

            # 1. guard suppresses customization:// link when dirVerified is False
            state_path.write_text(
                json.dumps(
                    {
                        "conversations": {
                            "c1": {
                                "disabledSnapshot": [
                                    {"dir": "alias-dir", "displayName": "Alias Plugin", "dirVerified": False},
                                    {"dir": "cua-driver", "displayName": "CUA Driver", "dirVerified": False},
                                ],
                                "disabledMcpSnapshot": [],
                                "activeTurn": {
                                    "turnId": "1:abc",
                                    "turnStartStep": 1,
                                    "mode": "classifier",
                                    "effectiveTurnMode": "classifier",
                                    "matched": [{"kind": "plugin", "dir": "alias-dir", "displayName": "Alias Plugin", "dirVerified": False}],
                                    "asked": False,
                                    "guardPrompted": False,
                                },
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            guard_res1 = evaluate_pre_tool_use(
                {
                    "conversationId": "c1",
                    "artifactDirectoryPath": str(root),
                    "stepIdx": 1,
                    "toolCall": {"name": "search_web", "args": {"query": "test"}},
                },
                cfg={"guard": {"enabled": True}},
            )
            self.assertEqual(guard_res1["decision"], "ask")
            self.assertNotIn("customization://alias-dir", guard_res1["reason"])
            self.assertIn("Alias Plugin", guard_res1["reason"])

            guard_res2 = evaluate_pre_tool_use(
                {
                    "conversationId": "c1",
                    "artifactDirectoryPath": str(root),
                    "stepIdx": 2,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "osascript -e 'tell application \"System Events\" to click'"},
                    },
                },
                cfg={"guard": {"enabled": True}},
            )
            self.assertEqual(guard_res2["decision"], "ask")
            self.assertNotIn("customization://cua-driver", guard_res2["reason"])

            # 2. classifier rejects ambiguous bare name, conflicting kind, and string confidence
            cls_responses = iter(
                [
                    {"matched": [{"id": "shared-tool", "confidence": 0.9, "reason": "ambiguous bare name"}]},
                    {"matched": [{"id": "mcp:mcp-1", "kind": "plugin", "confidence": 0.9, "reason": "conflicting kind"}]},
                    {"matched": [{"id": "plugin:shared-tool", "confidence": "0.95", "reason": "string confidence"}]},
                ]
            )

            def cls_edge_handler(path, headers, body, method):
                payload_obj = next(cls_responses)
                return (200, {"choices": [{"message": {"content": json.dumps(payload_obj)}}]})

            with _MockServer(cls_edge_handler) as cls_edge_srv:
                edge_cfg = {
                    "mode": "classifier",
                    "classifier": {
                        "provider": "openai",
                        "apiKey": "k",
                        "baseUrl": f"http://127.0.0.1:{cls_edge_srv.port}/v1/chat/completions",
                    },
                }
                d_plugins = [{"dir": "shared-tool", "name": "shared-tool", "displayName": "Shared Plugin", "description": "Plugin", "skills": [], "mcps": []}]
                d_mcps = [{"id": "mcp-1", "name": "shared-tool", "displayName": "Shared MCP", "description": "MCP", "scope": "global"}]

                res_amb = classify_intent("Run SQL and inspect", d_plugins, edge_cfg, disabled_mcps=d_mcps)
                self.assertTrue(res_amb["ok"])
                self.assertEqual(res_amb["matched"], [])

                res_conflict = classify_intent("Run SQL and inspect", d_plugins, edge_cfg, disabled_mcps=d_mcps)
                self.assertFalse(res_conflict["ok"])
                self.assertEqual(res_conflict["errorType"], "invalid_schema")

                res_str = classify_intent("Run SQL and inspect", d_plugins, edge_cfg, disabled_mcps=d_mcps)
                self.assertFalse(res_str["ok"])
                self.assertEqual(res_str["errorType"], "invalid_schema")

            # 3. AGY_ROUTER_WORKSPACES with multiple file:// URIs & digest MCP displayName change
            old_ws = os.environ.get("AGY_ROUTER_WORKSPACES")
            try:
                os.environ["AGY_ROUTER_WORKSPACES"] = "file:///tmp/one:file:///tmp/two"
                self.assertEqual(resolve_workspace_paths(), ["file:///tmp/one", "file:///tmp/two"])
            finally:
                if old_ws is None:
                    os.environ.pop("AGY_ROUTER_WORKSPACES", None)
                else:
                    os.environ["AGY_ROUTER_WORKSPACES"] = old_ws

            d1 = compute_catalog_digest([], disabled_mcps=[{"name": "srv", "displayName": "Alpha", "description": "d", "scope": "global"}])
            d2 = compute_catalog_digest([], disabled_mcps=[{"name": "srv", "displayName": "Beta", "description": "d", "scope": "global"}])
            self.assertNotEqual(d1, d2)

            # 4. Overlapping slow classifier turn discards stale turnId result
            in_flight = threading.Event()
            turn2_done = threading.Event()

            def lsrpc_handler(path, headers, body, method):
                return (200, {"plugins": _sample_lsrpc_plugins()})

            def slow_cls_handler(path, headers, body, method):
                in_flight.set()
                turn2_done.wait(timeout=4.0)
                return (
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {"matched": [{"kind": "plugin", "dir": "cua-driver", "confidence": 0.95, "reason": "desktop"}]}
                                    )
                                }
                            }
                        ]
                    },
                )

            with _MockServer(lsrpc_handler) as lsrpc_srv, _MockServer(slow_cls_handler) as cls_srv:
                old_env = {
                    k: os.environ.get(k)
                    for k in ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "AGY_ROUTER_DATA_DIR", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
                }
                try:
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = f"127.0.0.1:{lsrpc_srv.port}"
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok"
                    os.environ["AGY_ROUTER_DATA_DIR"] = str(root / "data_dir")
                    for pvar in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
                        os.environ.pop(pvar, None)
                    conv_dir = root / "data_dir"
                    conv_dir.mkdir(parents=True, exist_ok=True)
                    cfg_slow = {
                        "mode": "classifier",
                        "native": {"refreshIntervalSteps": 20},
                        "classifier": {
                            "provider": "openai",
                            "apiKey": "test-key",
                            "baseUrl": f"http://127.0.0.1:{cls_srv.port}/v1/chat/completions",
                            "confidenceThreshold": 0.65,
                            "timeoutSec": 4.0,
                        },
                        "excludePlugins": ["agy-plugin-router"],
                        "excludeMcps": [],
                    }
                    result_box: dict = {}

                    def _worker():
                        result_box["out"], result_box["meta"] = run_pre_invocation(
                            {"conversationId": "overlap-conv", "initialNumSteps": 1, "lastUserInput": "Inspect open desktop window"},
                            cfg=cfg_slow,
                        )

                    t = threading.Thread(target=_worker)
                    t.start()
                    try:
                        self.assertTrue(in_flight.wait(timeout=3.0))
                        run_pre_invocation(
                            {"conversationId": "overlap-conv", "initialNumSteps": 2, "lastUserInput": "Quick native check"},
                            cfg={"mode": "native", "native": {"refreshIntervalSteps": 20}, "excludePlugins": ["agy-plugin-router"], "excludeMcps": []},
                        )
                    finally:
                        turn2_done.set()
                        t.join(timeout=5.0)
                    self.assertEqual(result_box["out"], {})
                    self.assertTrue(result_box["meta"].get("staleTurnDiscarded"))
                finally:
                    for k, v in old_env.items():
                        if v is None:
                            os.environ.pop(k, None)
                        else:
                            os.environ[k] = v

    def test_updater_bomb_version_binding_and_token_isolation(self) -> None:
        self.assertEqual(compare_versions("0.3.0-beta.10", "0.3.0-beta.2"), 1)
        self.assertEqual(compare_versions("0.3.0", "0.3.0-beta.10"), 1)

        seen_auth: list[str] = []
        blobs = {
            "/tarballs/oversized.tar.gz": _build_plugin_tar_gz("0.9.9", oversized_bytes=10 * 1024 * 1024 + 64),
            "/tarballs/mismatch.tar.gz": _build_plugin_tar_gz("0.9.9", mismatch_lib_version="0.8.0"),
            "/tarballs/good.tar.gz": _build_plugin_tar_gz("0.9.9"),
        }
        active_tarball = {"path": "/tarballs/good.tar.gz"}

        def gh_handler(path, headers, body, method):
            if headers.get("authorization"):
                seen_auth.append(headers["authorization"])
            if path.endswith("/releases/latest"):
                return (
                    200,
                    {
                        "tag_name": "v0.9.9",
                        "name": "v0.9.9",
                        "body": "Test release",
                        "html_url": "https://github.com/Madhatter2099/agy-plugin-router/releases",
                        "tarball_url": f"http://127.0.0.1:{port_box['port']}{active_tarball['path']}",
                    },
                )
            if path in blobs:
                return (200, blobs[path], "application/gzip")
            return (404, {})

        port_box: dict[str, int] = {}
        with _MockServer(gh_handler) as srv, tempfile.TemporaryDirectory() as tmp:
            port_box["port"] = srv.port
            root = Path(tmp)
            base_url = f"http://127.0.0.1:{srv.port}"
            cache_file = root / "update_cache.json"
            installed_dir = root / "agy-plugin-router"
            installed_dir.mkdir()
            (installed_dir / "plugin.json").write_text(json.dumps({"name": "agy-plugin-router", "version": "0.2.3"}), encoding="utf-8")

            old_tokens = {k: os.environ.get(k) for k in ("AGY_ROUTER_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")}
            try:
                os.environ["AGY_ROUTER_GITHUB_TOKEN"] = "secret-test-token"
                os.environ["GITHUB_TOKEN"] = "secret-gh-token"
                os.environ["GH_TOKEN"] = "secret-cli-token"

                chk = check_for_updates(
                    current_version="0.2.3",
                    cache_path=cache_file,
                    force=True,
                    api_base_override=base_url,
                )
                self.assertTrue(chk["ok"])
                self.assertEqual(seen_auth, [])

                active_tarball["path"] = "/tarballs/oversized.tar.gz"
                res_big = apply_update(
                    current_version="0.2.3",
                    plugin_root=installed_dir,
                    cache_path=cache_file,
                    agy_bin_override="",
                    api_base_override=base_url,
                )
                self.assertFalse(res_big["ok"])

                active_tarball["path"] = "/tarballs/mismatch.tar.gz"
                res_mismatch = apply_update(
                    current_version="0.2.3",
                    plugin_root=installed_dir,
                    cache_path=cache_file,
                    agy_bin_override="",
                    api_base_override=base_url,
                )
                self.assertFalse(res_mismatch["ok"])
                self.assertIn("不一致", res_mismatch["error"])

                active_tarball["path"] = "/tarballs/good.tar.gz"
                res_ok = apply_update(
                    current_version="0.2.3",
                    plugin_root=installed_dir,
                    cache_path=cache_file,
                    agy_bin_override="",
                    api_base_override=base_url,
                )
                self.assertTrue(res_ok["ok"], res_ok)
                self.assertFalse(res_ok["validationPerformed"])
                self.assertEqual(res_ok["validationMethod"], "local_checks_only")
                self.assertEqual(res_ok["validationStatus"], "skipped_no_agy")
                self.assertEqual(seen_auth, [])
            finally:
                for k, v in old_tokens.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
