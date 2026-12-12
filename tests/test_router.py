"""Automated unit and hook subprocess tests for agy-plugin-router."""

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

from lib.controls import collect_dashboard_snapshot, toggle_plugin, toggle_plugin_routing
from lib.inventory import (
    discover_standalone_mcps,
    discover_standalone_skills,
    fetch_via_filesystem,
    fetch_via_lsrpc,
    strip_jsonc,
)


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
    def test_strip_jsonc(self) -> None:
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

    def test_fetch_via_lsrpc_bypasses_proxy_and_extracts_dir(self) -> None:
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
                plugins = fetch_via_lsrpc(["/tmp/ws"])
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.assertIsNotNone(plugins)
        dak = next(p for p in plugins if p["name"] == "dak")
        self.assertEqual(dak["dir"], "data-agent-kit-plugin")
        self.assertEqual(dak["mcpNames"], ["dak-bigquery"])
        self.assertEqual(dak["skillNames"], ["bigquery-ai-ml"])

    def test_fetch_via_filesystem(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "gemini_config"
            (cfg_dir / "plugins" / "demo-plugin" / "skills" / "demo-skill").mkdir(parents=True)
            (cfg_dir / "config.json").write_text(
                json.dumps({"plugins": {"demo-plugin": {"enabled": False}}}),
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

            items = fetch_via_filesystem(gemini_config_dir=cfg_dir)
            self.assertEqual(len(items), 1)
            item = items[0]
            self.assertEqual(item["dir"], "demo-plugin")
            self.assertTrue(item["disabled"])
            self.assertEqual(item["mcpNames"], ["demo-mcp"])
            self.assertEqual(item["skillNames"], ["demo-skill"])
            self.assertIn("Multi-line skill description.", item["skillSummaries"][0])

    def _run_hook(self, script_name: str, payload: dict, extra_env: dict[str, str]) -> dict:
        env = os.environ.copy()
        env.update(extra_env)
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / script_name)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=env,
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
                "PLUGIN_DATA": str(plugin_data),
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

            # Mode B injects 0 tokens at SessionStart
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

    def test_pre_invocation_native_debounce_and_all_mode_b_providers(self) -> None:
        def lsrpc_handler(path, headers, body):
            return (200, {"plugins": _sample_lsrpc_plugins()})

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
                                                            "dir": "cua-driver",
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
                if "BigQuery" in user_msg_part:
                    content = json.dumps(
                        {"matched": [{"dir": "data-agent-kit-plugin", "confidence": 0.95, "reason": "BigQuery SQL"}]}
                    )
                else:
                    content = json.dumps({"matched": []})
                return (200, {"choices": [{"message": {"content": content}}]})
            if path.endswith("/api/chat"):
                return (
                    200,
                    {
                        "message": {
                            "content": json.dumps(
                                {"matched": [{"dir": "cua-driver", "confidence": 0.88, "reason": "Ollama match"}]}
                            )
                        }
                    },
                )
            return (500, {"error": "unexpected path"})

        with _MockServer(lsrpc_handler) as lsrpc_srv, _MockServer(provider_handler) as api_srv, tempfile.TemporaryDirectory() as tmp:
            plugin_data = Path(tmp) / "agy-plugin-router"
            artifact_dir = Path(tmp) / "artifacts"
            common_env = {
                "PLUGIN_DATA": str(plugin_data),
                "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{lsrpc_srv.port}",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            }
            # Non-zero invocationNum must skip immediately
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

            # Mode A injects once, debounces at step 5, refreshes at step 25
            native_0 = self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c_native",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 0,
                    "initialNumSteps": 0,
                    "lastUserInput": "Hello",
                },
                {**common_env, "AGY_ROUTER_MODE": "native"},
            )
            self.assertIn("injectSteps", native_0)
            native_5 = self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c_native",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 0,
                    "initialNumSteps": 5,
                    "lastUserInput": "Next step",
                },
                {**common_env, "AGY_ROUTER_MODE": "native"},
            )
            self.assertEqual(native_5, {})
            native_25 = self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c_native",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 0,
                    "initialNumSteps": 25,
                    "lastUserInput": "Later step",
                },
                {**common_env, "AGY_ROUTER_MODE": "native"},
            )
            self.assertIn("Refresh", native_25["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Mode B: Gemini
            gem_out = self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c_gem",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 0,
                    "initialNumSteps": 0,
                    "lastUserInput": "Move the WeChat window",
                },
                {
                    **common_env,
                    "AGY_ROUTER_MODE": "classifier",
                    "AGY_ROUTER_PROVIDER": "gemini",
                    "AGY_ROUTER_API_KEY": "AIzaMock",
                    "AGY_ROUTER_BASE_URL": f"http://127.0.0.1:{api_srv.port}",
                },
            )
            gem_sys = gem_out["injectSteps"][0]["systemMessage"]
            self.assertIn("customization://cua-driver", gem_sys["systemMessage"])
            self.assertIn("customization://cua-driver", gem_sys["metadata"]["user_markdown"])

            # Mode B: OpenAI non-match -> 0 tokens, match -> inject without metadata when disabled
            oai_miss = self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c_oai",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 0,
                    "initialNumSteps": 0,
                    "lastUserInput": "Explain Python decorators",
                },
                {
                    **common_env,
                    "AGY_ROUTER_MODE": "classifier",
                    "AGY_ROUTER_PROVIDER": "openai",
                    "AGY_ROUTER_API_KEY": "sk-mock",
                    "AGY_ROUTER_BASE_URL": f"http://127.0.0.1:{api_srv.port}/v1",
                },
            )
            self.assertEqual(oai_miss, {})

            oai_hit = self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c_oai",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 0,
                    "initialNumSteps": 2,
                    "lastUserInput": "Optimize my BigQuery query",
                },
                {
                    **common_env,
                    "AGY_ROUTER_MODE": "classifier",
                    "AGY_ROUTER_PROVIDER": "openai",
                    "AGY_ROUTER_API_KEY": "sk-mock",
                    "AGY_ROUTER_BASE_URL": f"http://127.0.0.1:{api_srv.port}/v1",
                    "AGY_ROUTER_USER_MARKDOWN": "0",
                },
            )
            self.assertNotIn("metadata", oai_hit["injectSteps"][0]["systemMessage"])
            self.assertIn("customization://data-agent-kit-plugin", oai_hit["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Mode B: Ollama with proxy env set
            oll_hit = self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c_oll",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 0,
                    "initialNumSteps": 0,
                    "lastUserInput": "Inspect desktop app",
                },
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

            # Mode B error fallback -> Mode A
            err_fb = self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c_err",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 0,
                    "initialNumSteps": 0,
                    "lastUserInput": "Inspect desktop app",
                },
                {
                    **common_env,
                    "AGY_ROUTER_MODE": "classifier",
                    "AGY_ROUTER_PROVIDER": "openai",
                    "AGY_ROUTER_API_KEY": "sk-mock",
                    "AGY_ROUTER_BASE_URL": f"http://127.0.0.1:{api_srv.port}/bad-endpoint",
                },
            )
            self.assertIn("Native Mode", err_fb["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_pre_tool_use_guards_and_fail_open(self) -> None:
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
                                    {"matched": [{"dir": "cua-driver", "confidence": 0.92, "reason": "Desktop GUI"}]}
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
                "PLUGIN_DATA": str(plugin_data),
                "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{lsrpc_srv.port}",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
                "AGY_ROUTER_MODE": "classifier",
                "AGY_ROUTER_PROVIDER": "openai",
                "AGY_ROUTER_API_KEY": "sk-mock",
                "AGY_ROUTER_BASE_URL": f"http://127.0.0.1:{api_srv.port}/v1",
            }
            # Trigger Mode B match first
            self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c_guard",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 0,
                    "initialNumSteps": 0,
                    "lastUserInput": "Click the macOS window",
                },
                env,
            )
            # Bypass attempt with run_command -> ask once
            d1 = self._run_hook(
                "pre_tool_use.py",
                {
                    "conversationId": "c_guard",
                    "artifactDirectoryPath": str(artifact_dir),
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}},
                },
                env,
            )
            self.assertEqual(d1["decision"], "ask")
            self.assertIn("customization://cua-driver", d1["reason"])

            # Second non-workaround command in same turn should not nag endlessly
            d2 = self._run_hook(
                "pre_tool_use.py",
                {
                    "conversationId": "c_guard",
                    "artifactDirectoryPath": str(artifact_dir),
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}},
                },
                env,
            )
            self.assertEqual(d2["decision"], "allow")

            # New turn with ask_question first clears bypass block
            self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c_guard",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 0,
                    "initialNumSteps": 3,
                    "lastUserInput": "Click the macOS window",
                },
                env,
            )
            q = self._run_hook(
                "pre_tool_use.py",
                {
                    "conversationId": "c_guard",
                    "artifactDirectoryPath": str(artifact_dir),
                    "toolCall": {"name": "ask_question", "args": {}},
                },
                env,
            )
            self.assertEqual(q["decision"], "allow")
            after_q = self._run_hook(
                "pre_tool_use.py",
                {
                    "conversationId": "c_guard",
                    "artifactDirectoryPath": str(artifact_dir),
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "osascript -e 'tell app \"System Events\" to click'"}},
                },
                env,
            )
            self.assertEqual(after_q["decision"], "allow")

            # Mode A osascript workaround guard when not asked yet
            self._run_hook(
                "pre_invocation.py",
                {
                    "conversationId": "c_native_guard",
                    "artifactDirectoryPath": str(artifact_dir),
                    "invocationNum": 0,
                    "initialNumSteps": 0,
                    "lastUserInput": "Click button",
                },
                {**env, "AGY_ROUTER_MODE": "native"},
            )
            osa = self._run_hook(
                "pre_tool_use.py",
                {
                    "conversationId": "c_native_guard",
                    "artifactDirectoryPath": str(artifact_dir),
                    "preToolHookArgs": {
                        "toolCall": {
                            "name": "run_command",
                            "args": {"CommandLine": "osascript -e 'tell application \"System Events\" to keystroke \"a\"'"},
                        }
                    },
                },
                {**env, "AGY_ROUTER_MODE": "native"},
            )
            self.assertEqual(osa["decision"], "ask")
            self.assertIn("customization://cua-driver", osa["reason"])

            # Malformed stdin fails open
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "pre_tool_use.py")],
                input="{not-json",
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertEqual(json.loads(proc.stdout.strip()), {"decision": "allow"})

    def test_standalone_discovery_and_controls_masking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "gemini_cfg"
            agents_dir = root / "user_agents"
            ws_dir = root / "workspace"
            (cfg_dir / "skills" / "global-skill").mkdir(parents=True)
            (agents_dir / "skills" / "agent-skill").mkdir(parents=True)
            (ws_dir / ".agents" / "skills" / "ws-skill").mkdir(parents=True)
            (cfg_dir / "plugins" / "demo-plugin").mkdir(parents=True)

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

            mcps = discover_standalone_mcps(workspace_paths=[str(ws_dir)], gemini_config_dir=cfg_dir)
            self.assertEqual([m["name"] for m in mcps], ["remote-http", "sqlite-local"])
            self.assertTrue(mcps[0]["disabled"])
            self.assertEqual(mcps[0]["transport"], "http")
            self.assertFalse(mcps[1]["disabled"])

            skills = discover_standalone_skills(
                workspace_paths=[str(ws_dir)],
                gemini_config_dir=cfg_dir,
                agents_dir=agents_dir,
            )
            self.assertEqual({s["name"] for s in skills}, {"global-skill", "agent-skill", "ws-skill"})

            # Self protection & invalid plugin dir guard
            self_res = toggle_plugin("agy-plugin-router", False)
            self.assertFalse(self_res["ok"])
            bad_res = toggle_plugin("../evil", False)
            self.assertFalse(bad_res["ok"])

            # Routing toggle keeps agy-plugin-router excluded and persists config
            cfg_path = root / "router_cfg" / "config.json"
            r1 = toggle_plugin_routing("demo-plugin", False, config_path=cfg_path)
            self.assertTrue(r1["ok"])
            self.assertIn("demo-plugin", r1["excludeDirs"])
            self.assertIn("agy-plugin-router", r1["excludeDirs"])

            # Snapshot masks raw secret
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
            self.assertGreaterEqual(len(snap["bundledMcps"]), 2)
            self.assertGreaterEqual(len(snap["bundledSkills"]), 1)

    def test_mcp_server_stdio_end_to_end(self) -> None:
        def lsrpc_handler(path, headers, body):
            return (200, {"plugins": _sample_lsrpc_plugins()})

        with _MockServer(lsrpc_handler) as lsrpc_srv, tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "agy-plugin-router"
            env = os.environ.copy()
            env.update(
                {
                    "AGY_ROUTER_DATA_DIR": str(data_dir),
                    "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{lsrpc_srv.port}",
                    "ANTIGRAVITY_CSRF_TOKEN": "tok",
                }
            )
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
                {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "ui://plugin-router/dashboard.html"}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "open_plugin_router", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "router_toggle_routing", "arguments": {"plugin_dir": "cua-driver", "routed": False}}},
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {
                        "name": "router_save_config",
                        "arguments": {
                            "mode": "classifier",
                            "provider": "gemini",
                            "api_key": "AIzaHiddenSecret9999",
                            "confidence_threshold": 0.78,
                        },
                    },
                },
                {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "router_test_prompt", "arguments": {"prompt": "hello", "mode": "native"}}},
            ]
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "mcp_server.py")],
                input="\n".join(json.dumps(r) for r in requests) + "\n",
                text=True,
                capture_output=True,
                env=env,
                check=True,
            )
            responses = {json.loads(line)["id"]: json.loads(line) for line in proc.stdout.splitlines() if line.strip()}

            self.assertEqual(set(responses.keys()), {1, 2, 3, 4, 5, 6, 7, 8})
            tools = responses[2]["result"]["tools"]
            launcher = next(t for t in tools if t["name"] == "open_plugin_router")
            self.assertEqual(launcher["_meta"]["ui"]["resourceUri"], "ui://plugin-router/dashboard.html")
            ep_types = {ep["type"] for ep in launcher["_meta"]["com.google.antigravity/ui"]["entrypoints"]}
            self.assertEqual(ep_types, {"aux_pane", "global"})
            for other in tools:
                if other["name"] != "open_plugin_router":
                    self.assertEqual(other["_meta"]["ui"]["visibility"], ["app"])

            res_read = responses[4]["result"]["contents"][0]
            self.assertEqual(res_read["mimeType"], "text/html;profile=mcp-app")
            self.assertIn("Plugin Router", res_read["text"])

            open_sc = responses[5]["result"]["structuredContent"]
            self.assertGreaterEqual(open_sc["summary"]["pluginsTotal"], 4)

            route_sc = responses[6]["result"]["structuredContent"]
            self.assertIn("cua-driver", route_sc["config"]["excludeDirs"])

            save_sc = responses[7]["result"]["structuredContent"]
            self.assertTrue(save_sc["config"]["classifier"]["apiKeySet"])
            self.assertNotIn("AIzaHiddenSecret9999", json.dumps(save_sc))
            cfg_mode = os.stat(data_dir / "config.json").st_mode & 0o777
            self.assertEqual(cfg_mode, 0o600)

            test_sc = responses[8]["result"]["structuredContent"]
            self.assertTrue(test_sc["ok"])
            self.assertEqual(test_sc["meta"]["mode"], "native")


if __name__ == "__main__":
    unittest.main()
