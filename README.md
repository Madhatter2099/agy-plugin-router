# Plugin Router (`agy-plugin-router`)

Zero-dependency Antigravity plugin that replaces static, hand-maintained `AGENTS.md` disabled-plugin tables with live plugin discovery, clickable `customization://<dir>` prompts, and silent-workaround protection.

## Why Use Plugin Router

- **Zero manual table maintenance**: Queries Antigravity's live `GetAllPlugins` RPC (with filesystem fallback) to track which plugins are currently `OFF` on the user's machine.
- **No silent skipping**: Combines `SessionStart` / `PreInvocation` reminders with a `PreToolUse` guard and `ask_question` prompts.
- **Dual-mode compatible**: Works out of the box with zero API keys (**Mode A: Native**), or upgrades automatically to an independent intent classifier (**Mode B: Classifier**) when an API key or local Ollama model is configured.

## Mode A vs. Mode B

| Feature | Mode A: Native (Default) | Mode B: Classifier (Opt-in) |
| :--- | :--- | :--- |
| **Setup** | Zero config, zero extra API keys | Configure Gemini / OpenAI-compatible API or local Ollama |
| **Baseline prompt overhead** | ~300–500 tokens compact live catalog | **0 tokens** on non-matching turns |
| **Extra latency** | 0 ms per turn | ~300–800 ms on user turns (`invocationNum == 0`) |
| **Long-conversation drift** | Refreshes catalog every 20 steps | Re-evaluates every turn independently |
| **UI feedback** | Model links + `ask_question` | Inline clickable banner (`metadata.user_markdown`) + `PreToolUse` turn guard |
| **Fallback** | N/A | Automatically falls back to Mode A on network/API errors |

## Installation

Requires **Python 3.10+** and no third-party packages.

```bash
# Install globally (~/.gemini/config/plugins/agy-plugin-router)
sh ./install.sh

# Or install into a specific project (.agents/plugins/agy-plugin-router)
sh ./install.sh --project /path/to/repo
```

Start a new Antigravity session after installation, or open [Plugin Router](customization://agy-plugin-router) in Customizations to verify it is enabled.

## Usage & Configuration

Run the bundled CLI (`~/.gemini/config/plugins/agy-plugin-router/scripts/cli.py`):

```bash
# Check effective mode and live disabled plugins
python3 ~/.gemini/config/plugins/agy-plugin-router/scripts/cli.py status

# Audit all installed plugins (MCP & skill counts + toggle links)
python3 ~/.gemini/config/plugins/agy-plugin-router/scripts/cli.py audit

# Dry-run routing for a sample prompt
python3 ~/.gemini/config/plugins/agy-plugin-router/scripts/cli.py test "Check Chrome console errors and LCP"
```

### Enable Mode B (Optional Classifier)

Config is stored at `$PLUGIN_DATA/config.json` (`~/.gemini/antigravity/plugin_data/agy-plugin-router/config.json`) with `0600` file permissions, or passed via `AGY_ROUTER_*` environment variables.

```bash
# Option 1: Gemini REST API
python3 ~/.gemini/config/plugins/agy-plugin-router/scripts/cli.py configure \
  --mode classifier --provider gemini --api-key "YOUR_KEY" --model gemini-2.5-flash-lite

# Option 2: OpenAI-compatible endpoint
python3 ~/.gemini/config/plugins/agy-plugin-router/scripts/cli.py configure \
  --mode classifier --provider openai --api-key "YOUR_KEY" --base-url "https://api.openai.com/v1" --model gpt-4o-mini

# Option 3: Local Ollama (fully offline)
python3 ~/.gemini/config/plugins/agy-plugin-router/scripts/cli.py configure \
  --mode classifier --provider ollama --ollama-url "http://127.0.0.1:11434" --ollama-model qwen2.5:3b

# Switch back to Mode A
python3 ~/.gemini/config/plugins/agy-plugin-router/scripts/cli.py configure --mode native
```

## Privacy & Safety

- **Mode A** runs 100% locally with zero network calls outside Antigravity's local Language Server RPC.
- **Mode B** sends only the latest user message and compact disabled-plugin metadata (never workspace source code, transcripts, or enabled plugin data) to the user-configured endpoint.
- Hooks fail open (`{}` / `{"decision": "allow"}`) on unexpected errors so a broken environment never blocks user work.
- Never edits `~/.gemini/config/config.json`.
