"""Automated unit, hook, and MCP App integration tests for agy-plugin-router."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.classifier import classify_intent
from lib.config import load_effective_config, load_persisted_config
from lib.controls import (
    collect_dashboard_snapshot,
    toggle_mcp_routing,
    toggle_plugin,
    toggle_plugin_routing,
)
from lib.inventory import (
    build_native_instruction,
    discover_routable_targets,
    discover_standalone_mcps,
    discover_standalone_skills,
    fetch_via_filesystem,
    fetch_via_lsrpc,
    strip_jsonc,
    workspace_uri_to_path,
)


def _isolated_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build a clean subprocess environment stripping host AGY_ROUTER_* & PLUGIN_DATA leaks."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("AGY_ROUTER_")
        and k not in {"PLUGIN_DATA", "ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "ANTIGRAVITY_WORKSPACE_PATHS", "ANTIGRAVITY_APP_DATA_DIR"}
    }
    if extra:
        env.update(extra)
    return env


class _MockServer:
    """Reusable thread-backed local HTTP server for LSRPC and Mode B providers."""

    def __init__(self, handler_fn):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self_req):
                length = int(self_req.headers.get("Content-Length", "0") or 0)
                body = self_req.rfile.read(length).decode("utf-8") if length > 0 else "{}"
                headers_ci = {k.lower(): v for k, v in self_req.headers.items()}
                status, resp_obj = handler_fn(self_req.path, headers_ci, body)
                raw = json.dumps(resp_obj).encode("utf-8")
                self_req.send_response(status)
                self_req.send_header("Content-Type", "application/json")
                self_req.send_header("Content-Length", str(len(raw)))
                self_req.end_headers()
                self_req.wfile.write(raw)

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
    def test_strip_jsonc_and_uri_decoding(self) -> None:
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
        self.assertEqual(str(workspace_uri_to_path("file:///tmp/my%20repo/%E6%B5%8B%E8%AF%95")), "/tmp/my repo/测试")

    def test_fetch_via_lsrpc_bypasses_proxy_and_handles_bad_shape(self) -> None:
        def handler(path, headers, body):
            self.assertIn("GetAllPlugins", path)
            self.assertEqual(headers.get("x-codeium-csrf-token"), "tok-123")
            return (200, {"plugins": _sample_lsrpc_plugins()})

        old_env = {k: os.environ.get(k) for k in ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "HTTP_PROXY", "http_proxy")}
        try:
            with _MockServer(handler) as srv:
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = f"127.0.0.1:{srv.port}"
                os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok-123"
                os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"
                os.environ["http_proxy"] = "http://127.0.0.1:9"
                plugins = fetch_via_lsrpc(["/tmp/my repo"])
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.assertIsNotNone(plugins)
        dak = next(p for p in plugins if p["name"] == "dak")
        self.assertEqual(dak["dir"], "data-agent-kit-plugin")
        self.assertTrue(dak["dirVerified"])
        self.assertEqual(dak["mcpNames"], ["dak-bigquery"])
        self.assertEqual(dak["skillNames"], ["bigquery-ai-ml"])

        # Non-dict JSON from LSRPC must safely return None (allowing filesystem fallback)
        def bad_handler(path, headers, body):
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

    def test_fetch_via_filesystem_jsonc_config_and_cached_mcp_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "gemini_config"
            mcp_cache = root / "mcp_cache"
            (cfg_dir / "plugins" / "demo-plugin" / "skills" / "demo-skill").mkdir(parents=True)
            (mcp_cache / "demo-alias_demo-mcp").mkdir(parents=True)
            (mcp_cache / "demo-alias_demo-mcp" / "run_query.json").write_text(
                json.dumps({"name": "run_query", "description": "Execute custom query against demo store"}),
                encoding="utf-8",
            )
            # JSONC config.json with comments and trailing comma must be parsed cleanly
            (cfg_dir / "config.json").write_text(
                '{\n  // user comment\n  "plugins": { "demo-plugin": { "enabled": false, }, },\n}\n',
                encoding="utf-8",
            )
            (cfg_dir / "plugins" / "demo-plugin" / "plugin.json").write_text(
                '{\n  // comment\n  "name": "demo-alias",\n  "displayName": "Demo Plugin",\n  "description": "Demo desc",\n}\n',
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
            self.assertEqual(item["mcpNames"], ["demo-mcp"])
            self.assertEqual(item["mcpToolCount"], 1)
            self.assertIn("run_query: Execute custom query", item["mcpToolSummaries"][0])
            self.assertEqual(item["skillNames"], ["demo-skill"])
            self.assertIn("Multi-line skill description.", item["skillSummaries"][0])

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

                # Mutating routing exclusion must NOT persist transient env vars!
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

    def test_universal_standalone_mcp_routing_in_native_and_classifier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "gemini_cfg"
            mcp_cache = root / "mcp_cache"
            (cfg_dir / "plugins").mkdir(parents=True)
            (mcp_cache / "custom-notion").mkdir(parents=True)
            (mcp_cache / "custom-notion" / "search_pages.json").write_text(
                json.dumps({"name": "search_pages", "description": "Search workspace pages and databases in Notion"}),
                encoding="utf-8",
            )
            (cfg_dir / "mcp_config.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "custom-notion": {"url": "https://mcp.notion.example/mcp", "disabled": True},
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

            self.assertEqual(len(targets["disabledPlugins"]), 0)
            self.assertEqual(len(targets["disabledMcps"]), 1)
            self.assertEqual(targets["disabledMcps"][0]["name"], "custom-notion")
            self.assertEqual(targets["disabledMcps"][0]["toolCount"], 1)
            native_text = build_native_instruction(
                targets["disabledPlugins"],
                {"native": {"maxDescChars": 110, "maxSkillsListed": 4}},
                disabled_mcps=targets["disabledMcps"],
            )
            self.assertIn("MCP `custom-notion`", native_text)
            self.assertIn("search_pages", native_text)

            def oai_handler(path, headers, body):
                return (
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "matched": [
                                                {
                                                    "id": "mcp:custom-notion",
                                                    "confidence": 0.91,
                                                    "reason": "User wants to search Notion pages",
                                                }
                                            ]
                                        }
                                    )
                                }
                            }
                        ]
                    },
                )

            with _MockServer(oai_handler) as api_srv:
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
                res = classify_intent(
                    "Search my Notion database for launch tasks",
                    [],
                    cfg,
                    disabled_mcps=targets["disabledMcps"],
                )
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["matched"]), 1)
            self.assertEqual(res["matched"][0]["kind"], "mcp")
            self.assertEqual(res["matched"][0]["name"], "custom-notion")

    def _run_hook(self, script_name: str, payload: dict, extra_env: dict[str, str]) -> dict:
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / script_name)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=_isolated_env(extra_env),
            timeout=10,
            check=True,
        )
        return json.loads(proc.stdout.strip())

    def test_session_start_native_and_classifier_modes(self) -> None:
        def lsrpc_handler(path, headers, body):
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
            out_native = self._run_hook("session_start.py", payload, base_env)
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
            )
            self.assertEqual(out_cls, {})

    def test_pre_invocation_instant_digest_refresh_rollback_and_decoupled_fallback(self) -> None:
        plugins_box = {"items": _sample_lsrpc_plugins()}

        def lsrpc_handler(path, headers, body):
            return (200, {"plugins": plugins_box["items"]})

        def provider_handler(path, headers, body):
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
                if "INVALID_SCHEMA" in user_msg_part:
                    # Missing 'matched' field must be treated as invalid_schema error, NOT clean miss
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
            common_env = {
                "AGY_ROUTER_DATA_DIR": str(plugin_data),
                "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{lsrpc_srv.port}",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            }
            # Non-zero invocationNum skips immediately
            skip_out = self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c1",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 1,
                    "initialNumSteps": 5,
                    "lastUserInput": "Click the macOS window",
                },
                common_env,
            )
            self.assertEqual(skip_out, {})

            # Mode A: inject at 0, debounce at 5, instant refresh at 6 when plugin set changes, rollback at 2
            n0 = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_nat", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 0, "lastUserInput": "Hi"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
            )
            self.assertIn("injectSteps", n0)
            n5 = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_nat", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 5, "lastUserInput": "Next"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
            )
            self.assertEqual(n5, {})

            # Add a newly installed disabled third-party plugin mid-session -> must refresh immediately before step 20!
            plugins_box["items"] = _sample_lsrpc_plugins() + [
                {
                    "name": "brand-new-third-party",
                    "displayName": "Brand New Tool",
                    "description": "Arbitrary future plugin installed by user.",
                    "disabled": True,
                    "isGlobal": True,
                    "path": "file:///Users/test/.gemini/config/plugins/brand-new-third-party",
                    "skills": [],
                    "mcpServers": [],
                }
            ]
            n6 = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_nat", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 6, "lastUserInput": "Check"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
            )
            self.assertIn("brand-new-third-party", n6["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Step counter rollback from 6 -> 2 must also refresh
            n2_rollback = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_nat", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 2, "lastUserInput": "Rollback"},
                {**common_env, "AGY_ROUTER_MODE": "native"},
            )
            self.assertIn("Refresh", n2_rollback["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Run one clean classifier turn so lastEffectiveMode becomes 'classifier',
            # then hit invalid schema ({}) -> must inject Native fallback despite being inside 20-step window!
            cls_env = {
                **common_env,
                "AGY_ROUTER_MODE": "classifier",
                "AGY_ROUTER_PROVIDER": "openai",
                "AGY_ROUTER_API_KEY": "sk-mock",
                "AGY_ROUTER_BASE_URL": f"http://127.0.0.1:{api_srv.port}/v1",
            }
            c_clean = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_nat", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 3, "lastUserInput": "Explain Python"},
                cls_env,
            )
            self.assertEqual(c_clean, {})
            c_fallback = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_nat", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 4, "lastUserInput": "INVALID_SCHEMA test"},
                cls_env,
            )
            self.assertIn("injectSteps", c_fallback)

            # All 3 Mode B providers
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
            )
            self.assertIn("customization://cua-driver", gem_out["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

            oai_miss = self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_oai", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 0, "lastUserInput": "Explain Python"},
                {
                    **common_env,
                    "AGY_ROUTER_MODE": "classifier",
                    "AGY_ROUTER_PROVIDER": "openai",
                    "AGY_ROUTER_API_KEY": "sk-mock",
                    "AGY_ROUTER_BASE_URL": f"http://127.0.0.1:{api_srv.port}/v1",
                },
            )
            self.assertEqual(oai_miss, {})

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
            )
            self.assertIn("customization://cua-driver", oll_hit["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_pre_tool_use_guards_freshness_and_fail_open(self) -> None:
        def lsrpc_handler(path, headers, body):
            return (200, {"plugins": _sample_lsrpc_plugins()})

        def openai_handler(path, headers, body):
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
            env = {
                "AGY_ROUTER_DATA_DIR": str(plugin_data),
                "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{lsrpc_srv.port}",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
                "AGY_ROUTER_MODE": "classifier",
                "AGY_ROUTER_PROVIDER": "openai",
                "AGY_ROUTER_API_KEY": "sk-mock",
                "AGY_ROUTER_BASE_URL": f"http://127.0.0.1:{api_srv.port}/v1",
            }
            self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 5, "lastUserInput": "Click window"},
                env,
            )
            # Stale stepIdx < turnStartStep (3 < 5) must NOT trigger Mode B turn block
            stale = self._run_hook(
                "pre_tool_use.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "stepIdx": 3, "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}},
                env,
            )
            self.assertEqual(stale["decision"], "allow")

            # Current turn step triggers ask once
            d1 = self._run_hook(
                "pre_tool_use.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "stepIdx": 5, "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}},
                env,
            )
            self.assertEqual(d1["decision"], "ask")
            self.assertIn("customization://cua-driver", d1["reason"])

            d2 = self._run_hook(
                "pre_tool_use.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "stepIdx": 6, "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}},
                env,
            )
            self.assertEqual(d2["decision"], "allow")

            # ask_question clears block
            self._run_hook(
                "pre_invocation.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "invocationNum": 0, "initialNumSteps": 7, "lastUserInput": "Click window"},
                env,
            )
            q = self._run_hook(
                "pre_tool_use.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "stepIdx": 7, "toolCall": {"name": "ask_question", "args": {}}},
                env,
            )
            self.assertEqual(q["decision"], "allow")
            after_q = self._run_hook(
                "pre_tool_use.py",
                {"conversationId": "c_guard", "artifactDirectoryPath": str(artifact_dir), "stepIdx": 8, "toolCall": {"name": "run_command", "args": {"CommandLine": "osascript -e 'tell app \"System Events\" to click'"}}},
                env,
            )
            self.assertEqual(after_q["decision"], "allow")

            # Malformed stdin fails open
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "pre_tool_use.py")],
                input="{not-json",
                text=True,
                capture_output=True,
                env=_isolated_env(),
                timeout=10,
                check=True,
            )
            self.assertEqual(json.loads(proc.stdout.strip()), {"decision": "allow"})

    def test_standalone_discovery_and_controls_masking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "gemini_cfg"
            agents_dir = root / "user_agents"
            ws_dir = root / "workspace"
            mcp_cache = root / "mcp_cache"
            (cfg_dir / "skills" / "global-skill").mkdir(parents=True)
            (agents_dir / "skills" / "agent-skill").mkdir(parents=True)
            (ws_dir / ".agents" / "skills" / "ws-skill").mkdir(parents=True)
            (cfg_dir / "plugins" / "demo-plugin").mkdir(parents=True)
            (mcp_cache / "sqlite-local").mkdir(parents=True)
            (mcp_cache / "sqlite-local" / "query.json").write_text(
                json.dumps({"name": "query", "description": "Run SQL"}),
                encoding="utf-8",
            )

            (cfg_dir / "mcp_config.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "sqlite-local": {"command": "sqlite-mcp", "args": ["/tmp/a.db"], "disabled": False},
                            "remote-http": {"url": "https://example.com/mcp", "disabled": True},
                        }
                    }
                ),
                encoding="utf-8",
            )
            (ws_dir / ".agents" / "mcp_config.json").write_text(
                json.dumps({"mcpServers": {"sqlite-local": {"command": "sqlite-ws", "disabled": True}}}),
                encoding="utf-8",
            )
            (cfg_dir / "skills" / "global-skill" / "SKILL.md").write_text(
                "---\nname: global-skill\ndescription: Global test skill.\n---\n",
                encoding="utf-8",
            )
            (agents_dir / "skills" / "agent-skill" / "SKILL.md").write_text(
                "---\nname: agent-skill\ndescription: Agent test skill.\n---\n",
                encoding="utf-8",
            )
            (ws_dir / ".agents" / "skills" / "ws-skill" / "SKILL.md").write_text(
                "---\nname: ws-skill\ndescription: Workspace test skill.\n---\n",
                encoding="utf-8",
            )

            mcps = discover_standalone_mcps(
                workspace_paths=[str(ws_dir)],
                gemini_config_dir=cfg_dir,
                mcp_cache_root=mcp_cache,
            )
            self.assertEqual([m["name"] for m in mcps], ["remote-http", "sqlite-local"])
            self.assertEqual(mcps[1]["scope"], "workspace")
            self.assertTrue(mcps[1]["shadowsGlobal"])
            self.assertEqual(mcps[1]["toolCount"], 1)

            skills = discover_standalone_skills(
                workspace_paths=[str(ws_dir)],
                gemini_config_dir=cfg_dir,
                agents_dir=agents_dir,
            )
            self.assertEqual({s["name"] for s in skills}, {"global-skill", "agent-skill", "ws-skill"})

            self.assertFalse(toggle_plugin("agy-plugin-router", False)["ok"])
            self.assertFalse(toggle_plugin("../evil", False)["ok"])

            cfg_path = root / "router_cfg" / "config.json"
            r1 = toggle_plugin_routing("demo-plugin", False, config_path=cfg_path)
            self.assertTrue(r1["ok"])
            self.assertIn("demo-plugin", r1["excludeDirs"])
            self.assertIn("agy-plugin-router", r1["excludeDirs"])

            cfg_obj = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg_obj.setdefault("classifier", {})["apiKey"] = "AIzaSecretKey123456789"
            cfg_path.write_text(json.dumps(cfg_obj), encoding="utf-8")

            def lsrpc_handler(path, headers, body):
                return (200, {"plugins": _sample_lsrpc_plugins()})

            old_ls = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
            old_tok = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
            try:
                with _MockServer(lsrpc_handler) as srv:
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = f"127.0.0.1:{srv.port}"
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok"
                    snap = collect_dashboard_snapshot(
                        workspace_paths=[str(ws_dir)],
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

            self.assertNotIn("AIzaSecretKey123456789", json.dumps(snap))
            self.assertTrue(snap["config"]["classifier"]["apiKeySet"])
            self_plugin = next(p for p in snap["plugins"] if p["dir"] == "agy-plugin-router")
            self.assertTrue(self_plugin["isSelf"])
            self.assertFalse(self_plugin["canToggle"])

    def test_mcp_server_stdio_protocol_strictness_and_html_bundle(self) -> None:
        html_file = REPO_ROOT / "ui" / "dist" / "dashboard.html"
        self.assertTrue(html_file.is_file(), "Prebuilt dashboard.html must exist before running tests")

        def lsrpc_handler(path, headers, body):
            return (200, {"plugins": _sample_lsrpc_plugins()})

        with _MockServer(lsrpc_handler) as lsrpc_srv, tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "agy-plugin-router"
            env = _isolated_env(
                {
                    "AGY_ROUTER_DATA_DIR": str(data_dir),
                    "AGY_ROUTER_API_KEY": "AIzaShouldStayOutOfDisk",
                    "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{lsrpc_srv.port}",
                    "ANTIGRAVITY_CSRF_TOKEN": "tok",
                }
            )
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "9999-01-01"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "ui://plugin-router/dashboard.html"}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "open_plugin_router", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "router_toggle_mcp_routing", "arguments": {"server_name": "my-mcp", "routed": False}}},
                # Strict bool validation must reject string "false" with JSON-RPC -32602!
                {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "router_toggle_plugin", "arguments": {"plugin_dir": "cua-driver", "enabled": "false"}}},
                {"jsonrpc": "2.0", "id": None, "method": "ping", "params": {}},
                {"jsonrpc": "2.0", "id": 7, "method": "unknown/method", "params": {}},
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {
                        "name": "router_save_config",
                        "arguments": {"mode": "classifier", "provider": "gemini", "confidence_threshold": 0.8},
                    },
                },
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

            # Unknown protocolVersion negotiates to supported default, not echoed back
            self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-03-26")

            tools = by_id[2]["result"]["tools"]
            launcher = next(t for t in tools if t["name"] == "open_plugin_router")
            self.assertEqual(launcher["_meta"]["ui"]["resourceUri"], "ui://plugin-router/dashboard.html")
            for other in tools:
                if other["name"] != "open_plugin_router":
                    self.assertEqual(other["_meta"]["ui"]["visibility"], ["app"])

            # Non-false-positive HTML assertion
            res_read = by_id[3]["result"]["contents"][0]
            self.assertEqual(res_read["mimeType"], "text/html;profile=mcp-app")
            self.assertIn('<div id="app"></div>', res_read["text"])
            self.assertIn("router_get_snapshot", res_read["text"])
            self.assertNotIn("bundle not found", res_read["text"])

            self.assertIn("my-mcp", by_id[5]["result"]["structuredContent"]["config"]["excludeMcps"])
            self.assertEqual(by_id[6]["error"]["code"], -32602)
            self.assertEqual(by_id[7]["error"]["code"], -32601)
            null_id_errs = [item for item in lines if item.get("id") is None and "error" in item]
            self.assertTrue(any(item["error"]["code"] == -32600 for item in null_id_errs))

            # Env API key must NOT have been persisted by router_save_config!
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

            env = _isolated_env()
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


if __name__ == "__main__":
    unittest.main()
