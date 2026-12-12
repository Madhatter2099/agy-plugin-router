---
name: plugin-router
description: >-
  Audit installed Antigravity plugins and standalone MCP servers, test how
  disabled capabilities are routed, configure Mode A (Native) / Mode B
  (Classifier), or check and apply GitHub updates.
---

# Plugin Router Management Skill

Use the bundled Python CLI at `scripts/cli.py` inside the `agy-plugin-router` plugin directory (no external dependencies required).

## Resolve CLI Path

Find the installed plugin script path (prefer global plugin path, or workspace `.agents/plugins/agy-plugin-router`):

```bash
CLI="$HOME/.gemini/config/plugins/agy-plugin-router/scripts/cli.py"
```

## Interactive Control Center UI

Plugin Router ships a built-in MCP App UI (`router_ui`) registered on both the left sidebar (`global`) and the right side pane (`aux_pane`).
When the user asks to open the Plugin Router panel/dashboard or manage plugins, MCPs, skills, or updates visually, invoke the `agy-plugin-router_router_ui` tool `open_plugin_router` via `call_mcp_tool` (pass `{"workspace_paths": ["<active_workspace>"]}` when working in a project workspace, or `{}` globally).

## CLI Management Operations

1. **Check status & effective mode**:
   ```bash
   python3 "$CLI" status
   ```
   Shows `pluginVersion`, `persistedMode`, `effectiveMode` (`native` or `classifier`), active provider, update source, config path, and disabled plugin / standalone MCP counts.

2. **Audit installed plugins & standalone MCPs**:
   ```bash
   python3 "$CLI" audit
   python3 "$CLI" audit --routable-only --workspace /path/to/repo
   ```
   Lists each installed plugin (`dir`, `ON`/`OFF` state, `Routed` flag, MCP/skill counts, clickable `[DisplayName](customization://<dir>)` link when directory is verified) and standalone MCP server (`scope`, `transport`, `Status`, `Routed`, sanitized target).

3. **Dry-run routing on a sample prompt**:
   ```bash
   python3 "$CLI" test "Inspect console errors and LCP on localhost:3000"
   ```
   Pass `--mode native` or `--mode classifier`, and `--workspace /path/to/repo` if testing workspace-scoped MCPs or plugins.

4. **Check or apply GitHub updates**:
   ```bash
   python3 "$CLI" update --check
   python3 "$CLI" update
   ```
   Checks GitHub Releases (or `main` branch fallback) with a 6-hour cache and applies verified updates atomically while keeping `config.json` intact.

5. **Configure Classifier Mode (Mode B)**:
   - **Gemini API**:
     ```bash
     python3 "$CLI" configure --mode classifier --provider gemini --api-key "<KEY>" --model gemini-2.5-flash-lite
     ```
   - **OpenAI-compatible API**:
     ```bash
     python3 "$CLI" configure --mode classifier --provider openai --api-key "<KEY>" --base-url "https://api.openai.com/v1" --model gpt-4o-mini
     ```
   - **Local Ollama**:
     ```bash
     python3 "$CLI" configure --mode classifier --provider ollama --ollama-url "http://127.0.0.1:11434" --ollama-model qwen2.5:3b
     ```
   - **Revert to zero-config Native Mode (Mode A)**:
     ```bash
     python3 "$CLI" configure --mode native
     ```

Never read or print raw API keys back to the user after saving; `cli.py status` masks secrets automatically.
