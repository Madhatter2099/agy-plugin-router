"""Live plugin inventory discovery and compact catalog formatting."""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


def strip_jsonc(text: str) -> str:
    """Strip // line comments, /* */ block comments, and trailing commas safely."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escape = False

    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in "\r\n":
                i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2 if i + 1 < n else 1
            continue

        out.append(ch)
        i += 1

    cleaned = "".join(out)
    # Remove trailing commas outside string literals
    res: list[str] = []
    in_string = False
    escape = False
    m = len(cleaned)
    j = 0
    while j < m:
        ch = cleaned[j]
        if in_string:
            res.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            j += 1
            continue
        if ch == '"':
            in_string = True
            res.append(ch)
            j += 1
            continue
        if ch == ",":
            k = j + 1
            while k < m and cleaned[k] in " \t\r\n":
                k += 1
            if k < m and cleaned[k] in "}]":
                j += 1
                continue
        res.append(ch)
        j += 1
    return "".join(res)


def _extract_dir_from_path(raw_path: str) -> str:
    cleaned = raw_path.strip()
    if cleaned.startswith("file://"):
        cleaned = urllib.parse.unquote(cleaned[7:])
    cleaned = cleaned.rstrip("/")
    if not cleaned:
        return ""
    return cleaned.split("/")[-1]


def _clean_text(text: str, max_chars: int = 0) -> str:
    collapsed = re.sub(r"\s+", " ", (text or "").strip())
    if max_chars > 0 and len(collapsed) > max_chars:
        return collapsed[: max(0, max_chars - 1)].rstrip() + "…"
    return collapsed


def _normalize_lsrpc_plugin(raw: dict[str, Any]) -> dict[str, Any]:
    raw_path = str(raw.get("path") or "")
    dir_name = _extract_dir_from_path(raw_path) or str(raw.get("name") or "")
    name = str(raw.get("name") or dir_name)
    display_name = str(raw.get("displayName") or name)
    description = _clean_text(str(raw.get("description") or ""))
    disabled = bool(raw.get("disabled", False))
    is_builtin = "/builtin/plugins/" in raw_path

    skills_raw = raw.get("skills") if isinstance(raw.get("skills"), list) else []
    skill_names: list[str] = []
    skill_summaries: list[str] = []
    for item in skills_raw:
        if not isinstance(item, dict):
            continue
        s_name = str(item.get("name") or "").strip()
        if not s_name:
            continue
        skill_names.append(s_name)
        if len(skill_summaries) < 8:
            s_desc = _clean_text(str(item.get("description") or ""), max_chars=80)
            skill_summaries.append(f"{s_name}: {s_desc}" if s_desc else s_name)

    mcp_raw = raw.get("mcpServers") if isinstance(raw.get("mcpServers"), list) else []
    mcp_names: list[str] = []
    for item in mcp_raw:
        if not isinstance(item, dict):
            continue
        m_name = str(item.get("originalServerName") or item.get("serverName") or "").strip()
        if m_name:
            mcp_names.append(m_name)

    prompts_raw = raw.get("suggestedPrompts") if isinstance(raw.get("suggestedPrompts"), list) else []
    suggested_prompts = [_clean_text(str(p), max_chars=120) for p in prompts_raw if str(p).strip()][:3]

    return {
        "dir": dir_name,
        "name": name,
        "displayName": display_name,
        "description": description,
        "disabled": disabled,
        "isBuiltin": is_builtin,
        "isGlobal": bool(raw.get("isGlobal", True)),
        "path": raw_path,
        "skillCount": len(skill_names),
        "skillNames": skill_names,
        "skillSummaries": skill_summaries,
        "mcpCount": len(mcp_names),
        "mcpNames": mcp_names,
        "suggestedPrompts": suggested_prompts,
    }


def fetch_via_lsrpc(workspace_paths: list[str] | None = None, timeout: float = 1.5) -> list[dict[str, Any]] | None:
    """Query live plugin inventory from Antigravity Language Server RPC."""
    address = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not address or not csrf_token:
        return None

    uris = []
    for ws in workspace_paths or []:
        if not ws:
            continue
        uris.append(ws if ws.startswith("file://") else f"file://{ws}")

    body = json.dumps({"workspaceUris": uris} if uris else {}).encode("utf-8")
    url = f"http://{address}/exa.language_server_pb.LanguageServerService/GetAllPlugins"
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-codeium-csrf-token": csrf_token,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    plugins_raw = payload.get("plugins")
    if not isinstance(plugins_raw, list):
        return None
    return [_normalize_lsrpc_plugin(p) for p in plugins_raw if isinstance(p, dict)]


def _parse_skill_frontmatter(skill_md: Path) -> tuple[str, str]:
    try:
        text = skill_md.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return (skill_md.parent.name, "")

    name = skill_md.parent.name
    desc = ""
    fm_match = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    if fm_match:
        fm = fm_match.group(1)
        m_name = re.search(r"^name:\s*(.+)$", fm, re.MULTILINE)
        if m_name:
            name = m_name.group(1).strip().strip("\"'")
        # Handle single-line or folded/literal YAML description
        lines = fm.splitlines()
        for idx, line in enumerate(lines):
            if re.match(r"^description:\s*", line):
                val = line.split(":", 1)[1].strip()
                if val in {">", ">-", "|", "|-"}:
                    collected: list[str] = []
                    for sub in lines[idx + 1 :]:
                        if re.match(r"^[A-Za-z0-9_-]+:\s*", sub):
                            break
                        if sub.startswith((" ", "\t")):
                            collected.append(sub.strip())
                    desc = " ".join(collected)
                else:
                    desc = val.strip("\"'")
                break
    return (name, _clean_text(desc, max_chars=80))


def _read_plugin_dir(plugin_dir: Path, config_plugins: dict[str, Any], is_global: bool) -> dict[str, Any] | None:
    manifest_path = plugin_dir / "plugin.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(strip_jsonc(manifest_path.read_text(encoding="utf-8")))
        if not isinstance(manifest, dict):
            return None
    except Exception:
        return None

    dir_name = plugin_dir.name
    name = str(manifest.get("name") or dir_name)
    display_name = str(manifest.get("displayName") or name)
    description = _clean_text(str(manifest.get("description") or ""))

    cfg_entry = config_plugins.get(dir_name)
    if isinstance(cfg_entry, dict) and isinstance(cfg_entry.get("enabled"), bool):
        disabled = not cfg_entry["enabled"]
    else:
        disabled = bool(manifest.get("disabled", False))

    skill_names: list[str] = []
    skill_summaries: list[str] = []
    skills_dir = plugin_dir / "skills"
    if skills_dir.is_dir():
        for child in sorted(skills_dir.iterdir()):
            skill_md = child / "SKILL.md"
            if skill_md.is_file():
                s_name, s_desc = _parse_skill_frontmatter(skill_md)
                skill_names.append(s_name)
                if len(skill_summaries) < 8:
                    skill_summaries.append(f"{s_name}: {s_desc}" if s_desc else s_name)

    mcp_names: list[str] = []
    mcp_path = plugin_dir / "mcp_config.json"
    if mcp_path.is_file():
        try:
            mcp_data = json.loads(strip_jsonc(mcp_path.read_text(encoding="utf-8")))
            servers = mcp_data.get("mcpServers") if isinstance(mcp_data, dict) else None
            if isinstance(servers, dict):
                mcp_names = [str(k) for k in servers.keys()]
        except Exception:
            pass

    prompts_raw = manifest.get("suggestedPrompts") if isinstance(manifest.get("suggestedPrompts"), list) else []
    suggested_prompts = [_clean_text(str(p), max_chars=120) for p in prompts_raw if str(p).strip()][:3]

    return {
        "dir": dir_name,
        "name": name,
        "displayName": display_name,
        "description": description,
        "disabled": disabled,
        "isBuiltin": False,
        "isGlobal": is_global,
        "path": str(plugin_dir),
        "skillCount": len(skill_names),
        "skillNames": skill_names,
        "skillSummaries": skill_summaries,
        "mcpCount": len(mcp_names),
        "mcpNames": mcp_names,
        "suggestedPrompts": suggested_prompts,
    }


def fetch_via_filesystem(
    workspace_paths: list[str] | None = None,
    gemini_config_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Fallback plugin discovery from config.json and plugin directories."""
    root_cfg_dir = gemini_config_dir or (Path.home() / ".gemini" / "config")
    config_plugins: dict[str, Any] = {}
    cfg_file = root_cfg_dir / "config.json"
    try:
        if cfg_file.is_file():
            raw_cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(raw_cfg, dict) and isinstance(raw_cfg.get("plugins"), dict):
                config_plugins = raw_cfg["plugins"]
    except Exception:
        pass

    discovered: dict[str, dict[str, Any]] = {}
    scan_roots: list[tuple[Path, bool]] = []
    for ws in workspace_paths or []:
        if not ws:
            continue
        ws_clean = ws[7:] if ws.startswith("file://") else ws
        scan_roots.append((Path(ws_clean) / ".agents" / "plugins", False))
    scan_roots.append((root_cfg_dir / "plugins", True))

    for plugins_root, is_global in scan_roots:
        if not plugins_root.is_dir():
            continue
        for child in sorted(plugins_root.iterdir()):
            if not child.is_dir() or child.name in discovered:
                continue
            item = _read_plugin_dir(child, config_plugins, is_global=is_global)
            if item is not None:
                discovered[item["dir"]] = item

    return list(discovered.values())


def discover_plugins(
    workspace_paths: list[str] | None = None,
    include_builtin: bool = False,
    exclude_dirs: list[str] | None = None,
    gemini_config_dir: Path | None = None,
    include_self: bool = False,
) -> dict[str, Any]:
    """Discover installed plugins, preferring Language Server RPC over filesystem."""
    excluded = set(exclude_dirs or [])
    if not include_self:
        excluded.add("agy-plugin-router")

    plugins = fetch_via_lsrpc(workspace_paths)
    source = "lsrpc"
    if plugins is None:
        plugins = fetch_via_filesystem(workspace_paths, gemini_config_dir=gemini_config_dir)
        source = "filesystem"

    filtered: list[dict[str, Any]] = []
    for plugin in plugins:
        if plugin["isBuiltin"] and not include_builtin:
            continue
        if plugin["dir"] in excluded:
            continue
        filtered.append(plugin)

    filtered.sort(key=lambda p: (p["displayName"].lower(), p["dir"]))
    enabled = [p for p in filtered if not p["disabled"]]
    disabled = [p for p in filtered if p["disabled"]]
    return {
        "source": source,
        "all": filtered,
        "enabled": enabled,
        "disabled": disabled,
    }


def discover_standalone_mcps(
    workspace_paths: list[str] | None = None,
    gemini_config_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Discover standalone MCP servers in global and workspace mcp_config.json."""
    root_cfg_dir = gemini_config_dir or (Path.home() / ".gemini" / "config")
    candidates: list[tuple[Path, str]] = []
    for ws in workspace_paths or []:
        if not ws:
            continue
        ws_clean = ws[7:] if ws.startswith("file://") else ws
        candidates.append((Path(ws_clean) / ".agents" / "mcp_config.json", "workspace"))
    candidates.append((root_cfg_dir / "mcp_config.json", "global"))

    servers: dict[str, dict[str, Any]] = {}
    for cfg_path, scope in candidates:
        try:
            if not cfg_path.is_file():
                continue
            data = json.loads(strip_jsonc(cfg_path.read_text(encoding="utf-8")))
            raw_map = data.get("mcpServers") if isinstance(data, dict) else None
            if not isinstance(raw_map, dict):
                continue
            for srv_name, entry in raw_map.items():
                name = str(srv_name).strip()
                if not name or name in servers or not isinstance(entry, dict):
                    continue
                raw_url = str(entry.get("url") or entry.get("serverUrl") or "").strip()
                cmd = str(entry.get("command") or "").strip()
                args = entry.get("args") if isinstance(entry.get("args"), list) else []
                transport = "http" if raw_url else "stdio"
                target = raw_url if raw_url else " ".join([cmd] + [str(a) for a in args[:3]]).strip()
                servers[name] = {
                    "name": name,
                    "scope": scope,
                    "transport": transport,
                    "target": _clean_text(target, max_chars=100),
                    "disabled": bool(entry.get("disabled", False)),
                    "configPath": str(cfg_path),
                    "canToggle": True,
                }
        except Exception:
            continue

    return sorted(servers.values(), key=lambda item: (item["scope"], item["name"].lower()))


def discover_standalone_skills(
    workspace_paths: list[str] | None = None,
    gemini_config_dir: Path | None = None,
    agents_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Discover standalone skills outside plugins (read-only metadata)."""
    root_cfg_dir = gemini_config_dir or (Path.home() / ".gemini" / "config")
    user_agents_dir = agents_dir or (Path.home() / ".agents")

    scan_roots: list[tuple[Path, str]] = []
    for ws in workspace_paths or []:
        if not ws:
            continue
        ws_clean = ws[7:] if ws.startswith("file://") else ws
        scan_roots.append((Path(ws_clean) / ".agents" / "skills", "workspace"))
    scan_roots.append((root_cfg_dir / "skills", "global"))
    scan_roots.append((user_agents_dir / "skills", "agents"))

    found: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for skills_root, scope in scan_roots:
        if not skills_root.is_dir():
            continue
        try:
            children = sorted(skills_root.iterdir())
        except Exception:
            continue
        for child in children:
            if not child.is_dir():
                continue
            skill_md = child / "SKILL.md"
            if not skill_md.is_file():
                continue
            resolved = str(skill_md.resolve())
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            s_name, s_desc = _parse_skill_frontmatter(skill_md)
            found.append(
                {
                    "name": s_name,
                    "dir": child.name,
                    "description": s_desc,
                    "scope": scope,
                    "path": str(skill_md),
                    "canToggle": False,
                }
            )
    found.sort(key=lambda item: (item["scope"], item["name"].lower()))
    return found


def format_compact_catalog(
    disabled_plugins: list[dict[str, Any]],
    max_desc_chars: int = 110,
    max_skills: int = 4,
) -> str:
    """Format disabled plugins into a compact multi-line Markdown list."""
    lines: list[str] = []
    for p in disabled_plugins:
        desc = _clean_text(p.get("description", ""), max_chars=max_desc_chars)
        skills_preview = p.get("skillNames", [])[:max_skills]
        skills_suffix = ""
        if skills_preview:
            more = p.get("skillCount", 0) - len(skills_preview)
            tail = f", +{more}" if more > 0 else ""
            skills_suffix = f" [skills: {', '.join(skills_preview)}{tail}]"
        lines.append(
            f"- [{p['displayName']}](customization://{p['dir']}) "
            f"(dir={p['dir']}, {p['mcpCount']} MCP, {p['skillCount']} skills): "
            f"{desc}{skills_suffix}"
        )
    return "\n".join(lines)


def build_native_instruction(
    disabled_plugins: list[dict[str, Any]],
    cfg: dict[str, Any],
    is_refresh: bool = False,
) -> str:
    """Build compact Native-mode system instruction with live disabled plugins."""
    native_cfg = cfg.get("native", {}) if isinstance(cfg.get("native"), dict) else {}
    max_desc = int(native_cfg.get("maxDescChars", 110))
    max_skills = int(native_cfg.get("maxSkillsListed", 4))
    catalog = format_compact_catalog(disabled_plugins, max_desc_chars=max_desc, max_skills=max_skills)

    header = "[Plugin Router — Refresh]" if is_refresh else "[Plugin Router — Native Mode]"
    return (
        f"{header}\n"
        "Live disabled-plugin inventory (only plugins currently DISABLED on this machine):\n"
        f"{catalog}\n\n"
        "Routing policy:\n"
        "1. This check takes priority over immediate first-turn tool execution.\n"
        "2. When the user's request clearly benefits from a disabled plugin's exclusive capability "
        "(browser DOM/Console/LCP debugging, macOS desktop/Electron UI control, GCP BigQuery/Dataflow/dbt, "
        "Google Docs/Drive, or literature search/citation audit if disabled), STOP before calling workaround tools "
        "(such as search_web, browser, or run_command). Show the clickable `[<DisplayName>](customization://<dir>)` "
        "link and call `ask_question` with options: `\"Enable <DisplayName> (Recommended)\"` and "
        "`\"Continue with built-in tools\"`.\n"
        "3. When built-in tools suffice for an adjacent domain, prepend one short line naming the skipped plugin "
        "and its `customization://<dir>` link so the user knows it was considered, not silently missed."
    )
