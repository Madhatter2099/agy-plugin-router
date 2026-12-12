---
name: plugin-router
description: >-
  Audit installed Antigravity plugins, test how disabled plugins are routed,
  and configure Plugin Router between zero-config Native mode (Mode A) and
  external/local Classifier mode (Mode B: Gemini, OpenAI-compatible API, or Ollama).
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
When the user asks to open the Plugin Router panel/dashboard or manage plugins, MCPs, and skills visually, invoke the `agy-plugin-router_router_ui` tool `open_plugin_router` (via `call_mcp_tool` with `{}`).

## CLI Management Operations

1. **Check status & effective mode**:
   ```bash
   python3 "$CLI" status
   ```
   Shows `configuredMode`, `effectiveMode` (`native` or `classifier`), active provider, config path, and disabled plugin counts.

2. **Audit installed plugins (find heavy plugins to disable)**:
   ```bash
   python3 "$CLI" audit
   ```
   Lists each installed plugin with `dir`, `ON`/`OFF` state, MCP server count, skill count, and clickable `[DisplayName](customization://<dir>)` link.

3. **Dry-run routing on a sample prompt**:
   ```bash
   python3 "$CLI" test "Inspect console errors and LCP on localhost:3000"
   ```
   Pass `--mode native` or `--mode classifier` to compare both routing modes.

4. **Configure Classifier Mode (Mode B)**:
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
