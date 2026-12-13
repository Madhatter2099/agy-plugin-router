# Plugin Router Protocol

1. **Priority over first-turn execution**: Whenever a `[Plugin Router — Native Mode]`, `[Plugin Router — Refresh]`, or `[Plugin Router — Classifier Match]` system message names a disabled plugin or standalone MCP server whose specialized capability fits the task, stop before calling workaround tools (such as `search_web`, `browser`, or `run_command`).
2. **Explicit confirmation**:
   - For a disabled plugin with a verified `customization://<dir>` link, show that exact clickable link; if its directory is unverified, tell the user to open Plugin Router Control Center instead of guessing a link.
   - For a disabled standalone MCP, state its exact name and matching enable hint (`Plugin Router UI` / `agy mcp enable <name>` for global servers, or project `.agents/mcp_config.json` for workspace servers).
   - Call `ask_question` with two choices: enable the matched capability (`(Recommended)`) or continue with built-in tools.
3. **No silent workarounds**: When built-in tools are enough for an adjacent domain, prepend one brief line naming the skipped plugin or standalone MCP and how to enable it so the user sees it was evaluated rather than skipped.
4. **Never hand-edit config**: Never modify `~/.gemini/config/config.json` to toggle plugins or MCPs; use the Plugin Router UI, verified `customization://<dir>` links, or official `agy` commands.
