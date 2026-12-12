# Plugin Router Protocol

1. **Priority over first-turn execution**: Whenever a `[Plugin Router — Native Mode]`, `[Plugin Router — Refresh]`, or `[Plugin Router — Classifier Match]` system message names a disabled plugin whose exclusive capability fits the task, stop before calling workaround tools (such as `search_web`, `browser`, or `run_command`).
2. **Explicit confirmation**: Show the user the exact clickable `[<DisplayName>](customization://<dir>)` link from the router message and call `ask_question` with two choices: enable the matched plugin (`(Recommended)`) or continue with built-in tools.
3. **No silent workarounds**: When built-in tools are enough for an adjacent domain, prepend one brief line naming the disabled plugin and its `customization://<dir>` link so the user sees it was evaluated rather than skipped.
4. **Never hand-edit config**: Never modify `~/.gemini/config/config.json` to toggle plugins; always let the user click the `customization://<dir>` link.
