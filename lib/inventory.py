"""Live plugin & standalone MCP discovery, enrichment, and universal catalog formatting."""

from __future__ import annotations

import hashlib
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


def workspace_uri_to_path(raw: str) -> Path:
    """Convert a file:// URI or filesystem path into a decoded Path."""
    cleaned = (raw or "").strip()
    if cleaned.startswith("file://"):
        parsed = urllib.parse.urlparse(cleaned)
        decoded = urllib.parse.unquote(parsed.path or cleaned[7:])
        return Path(decoded)
    return Path(urllib.parse.unquote(cleaned))


def workspace_path_to_uri(raw: str) -> str:
    """Normalize a workspace path or file:// URI into a properly encoded file:// URI."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("file://"):
        decoded_path = str(workspace_uri_to_path(cleaned))
    else:
        decoded_path = cleaned
    return "file://" + urllib.parse.quote(decoded_path, safe="/:")


def _extract_dir_from_path(raw_path: str) -> str:
    cleaned = (raw_path or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("file://"):
        cleaned = str(workspace_uri_to_path(cleaned))
    cleaned = cleaned.rstrip("/")
    if not cleaned:
        return ""
    return cleaned.split("/")[-1]


def _clean_text(text: str, max_chars: int = 0) -> str:
    collapsed = re.sub(r"\s+", " ", (text or "").strip())
    if max_chars > 0 and len(collapsed) > max_chars:
        return collapsed[: max(0, max_chars - 1)].rstrip() + "…"
    return collapsed


def _get_mcp_cache_root(mcp_cache_root: Path | None = None) -> Path:
    if mcp_cache_root is not None:
        return mcp_cache_root
    app_data = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip()
    if app_data:
        return Path(app_data).expanduser() / "mcp"
    return Path.home() / ".gemini" / "antigravity" / "mcp"


def _read_cached_mcp_tools(
    server_candidates: list[str],
    mcp_cache_root: Path | None = None,
    max_tools: int = 6,
) -> tuple[int, list[str]]:
    """Read cached MCP tool schemas from disk to enrich unknown plugins & standalone MCPs."""
    cache_root = _get_mcp_cache_root(mcp_cache_root)
    if not cache_root.is_dir():
        return (0, [])

    seen_tools: set[str] = set()
    summaries: list[str] = []
    total_files = 0
    seen_dirs: set[str] = set()

    for candidate in server_candidates:
        cand = (candidate or "").strip()
        if not cand or cand in seen_dirs:
            continue
        seen_dirs.add(cand)
        srv_dir = cache_root / cand
        if not srv_dir.is_dir():
            continue
        try:
            json_files = sorted(srv_dir.glob("*.json"))
        except Exception:
            continue
        total_files += len(json_files)
        for tool_file in json_files:
            if len(summaries) >= max_tools:
                break
            try:
                raw = json.loads(tool_file.read_text(encoding="utf-8", errors="ignore"))
                if not isinstance(raw, dict):
                    continue
                t_name = str(raw.get("name") or tool_file.stem).strip()
                if not t_name or t_name in seen_tools:
                    continue
                seen_tools.add(t_name)
                t_desc = _clean_text(str(raw.get("description") or ""), max_chars=70)
                summaries.append(f"{t_name}: {t_desc}" if t_desc else t_name)
            except Exception:
                continue

    return (total_files, summaries)


def _normalize_lsrpc_plugin(
    raw: dict[str, Any],
    mcp_cache_root: Path | None = None,
) -> dict[str, Any]:
    raw_path = str(raw.get("path") or "")
    extracted_dir = _extract_dir_from_path(raw_path)
    dir_name = extracted_dir or str(raw.get("name") or "")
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
    mcp_cache_candidates: list[str] = []
    for item in mcp_raw:
        if not isinstance(item, dict):
            continue
        orig_name = str(item.get("originalServerName") or "").strip()
        srv_name = str(item.get("serverName") or "").strip()
        m_name = orig_name or srv_name
        if m_name:
            mcp_names.append(m_name)
        for cand in (srv_name, f"{name}_{orig_name}" if orig_name else "", f"{dir_name}_{orig_name}" if orig_name else "", orig_name):
            if cand and cand not in mcp_cache_candidates:
                mcp_cache_candidates.append(cand)

    mcp_tool_count, mcp_tool_summaries = _read_cached_mcp_tools(
        mcp_cache_candidates,
        mcp_cache_root=mcp_cache_root,
    )

    prompts_raw = raw.get("suggestedPrompts") if isinstance(raw.get("suggestedPrompts"), list) else []
    suggested_prompts = [_clean_text(str(p), max_chars=120) for p in prompts_raw if str(p).strip()][:3]

    return {
        "dir": dir_name,
        "dirVerified": bool(extracted_dir),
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
        "mcpToolCount": mcp_tool_count,
        "mcpToolSummaries": mcp_tool_summaries,
        "suggestedPrompts": suggested_prompts,
    }


def fetch_via_lsrpc(
    workspace_paths: list[str] | None = None,
    timeout: float = 1.5,
    mcp_cache_root: Path | None = None,
) -> list[dict[str, Any]] | None:
    """Query live plugin inventory from Antigravity Language Server RPC."""
    address = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not address or not csrf_token:
        return None

    uris = [u for u in (workspace_path_to_uri(ws) for ws in (workspace_paths or [])) if u]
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
        if not isinstance(payload, dict):
            return None
        plugins_raw = payload.get("plugins")
        if not isinstance(plugins_raw, list):
            return None
        return [
            _normalize_lsrpc_plugin(p, mcp_cache_root=mcp_cache_root)
            for p in plugins_raw
            if isinstance(p, dict)
        ]
    except Exception:
        return None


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


def _read_plugin_dir(
    plugin_dir: Path,
    config_plugins: dict[str, Any],
    is_global: bool,
    mcp_cache_root: Path | None = None,
) -> dict[str, Any] | None:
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
    mcp_cache_candidates: list[str] = []
    mcp_path = plugin_dir / "mcp_config.json"
    if mcp_path.is_file():
        try:
            mcp_data = json.loads(strip_jsonc(mcp_path.read_text(encoding="utf-8")))
            servers = mcp_data.get("mcpServers") if isinstance(mcp_data, dict) else None
            if isinstance(servers, dict):
                mcp_names = [str(k) for k in servers.keys()]
                for k in mcp_names:
                    for cand in (f"{name}_{k}", f"{dir_name}_{k}", k):
                        if cand not in mcp_cache_candidates:
                            mcp_cache_candidates.append(cand)
        except Exception:
            pass

    mcp_tool_count, mcp_tool_summaries = _read_cached_mcp_tools(
        mcp_cache_candidates,
        mcp_cache_root=mcp_cache_root,
    )

    prompts_raw = manifest.get("suggestedPrompts") if isinstance(manifest.get("suggestedPrompts"), list) else []
    suggested_prompts = [_clean_text(str(p), max_chars=120) for p in prompts_raw if str(p).strip()][:3]

    return {
        "dir": dir_name,
        "dirVerified": True,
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
        "mcpToolCount": mcp_tool_count,
        "mcpToolSummaries": mcp_tool_summaries,
        "suggestedPrompts": suggested_prompts,
    }


def fetch_via_filesystem(
    workspace_paths: list[str] | None = None,
    gemini_config_dir: Path | None = None,
    mcp_cache_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Fallback plugin discovery from JSONC config.json and plugin directories."""
    root_cfg_dir = gemini_config_dir or (Path.home() / ".gemini" / "config")
    config_plugins: dict[str, Any] = {}
    cfg_file = root_cfg_dir / "config.json"
    try:
        if cfg_file.is_file():
            raw_cfg = json.loads(strip_jsonc(cfg_file.read_text(encoding="utf-8")))
            if isinstance(raw_cfg, dict) and isinstance(raw_cfg.get("plugins"), dict):
                config_plugins = raw_cfg["plugins"]
    except Exception:
        pass

    discovered: dict[str, dict[str, Any]] = {}
    scan_roots: list[tuple[Path, bool]] = []
    for ws in workspace_paths or []:
        if not ws:
            continue
        scan_roots.append((workspace_uri_to_path(ws) / ".agents" / "plugins", False))
    scan_roots.append((root_cfg_dir / "plugins", True))

    for plugins_root, is_global in scan_roots:
        if not plugins_root.is_dir():
            continue
        for child in sorted(plugins_root.iterdir()):
            if not child.is_dir() or child.name in discovered:
                continue
            item = _read_plugin_dir(
                child,
                config_plugins,
                is_global=is_global,
                mcp_cache_root=mcp_cache_root,
            )
            if item is not None:
                discovered[item["dir"]] = item

    return list(discovered.values())


def discover_plugins(
    workspace_paths: list[str] | None = None,
    include_builtin: bool = False,
    exclude_dirs: list[str] | None = None,
    gemini_config_dir: Path | None = None,
    include_self: bool = False,
    mcp_cache_root: Path | None = None,
) -> dict[str, Any]:
    """Discover installed plugins, preferring Language Server RPC over filesystem."""
    excluded = set(exclude_dirs or [])
    if not include_self:
        excluded.add("agy-plugin-router")

    plugins = fetch_via_lsrpc(workspace_paths, mcp_cache_root=mcp_cache_root)
    source = "lsrpc"
    if plugins is None:
        plugins = fetch_via_filesystem(
            workspace_paths,
            gemini_config_dir=gemini_config_dir,
            mcp_cache_root=mcp_cache_root,
        )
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
    mcp_cache_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Discover standalone MCP servers in workspace and global mcp_config.json."""
    root_cfg_dir = gemini_config_dir or (Path.home() / ".gemini" / "config")
    candidates: list[tuple[Path, str]] = []
    seen_cfg_paths: set[str] = set()
    for ws in workspace_paths or []:
        if not ws:
            continue
        ws_cfg = workspace_uri_to_path(ws) / ".agents" / "mcp_config.json"
        key = str(ws_cfg)
        if key not in seen_cfg_paths:
            seen_cfg_paths.add(key)
            candidates.append((ws_cfg, "workspace"))
    global_cfg = root_cfg_dir / "mcp_config.json"
    if str(global_cfg) not in seen_cfg_paths:
        candidates.append((global_cfg, "global"))

    by_name: dict[str, dict[str, Any]] = {}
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
                if not name or not isinstance(entry, dict):
                    continue
                if name in by_name:
                    by_name[name]["shadowsGlobal"] = True
                    continue
                raw_url = str(entry.get("url") or entry.get("serverUrl") or "").strip()
                cmd = str(entry.get("command") or "").strip()
                args = entry.get("args") if isinstance(entry.get("args"), list) else []
                transport = "http" if raw_url else "stdio"
                target = raw_url if raw_url else " ".join([cmd] + [str(a) for a in args[:3]]).strip()
                tool_count, tool_summaries = _read_cached_mcp_tools(
                    [name],
                    mcp_cache_root=mcp_cache_root,
                )
                by_name[name] = {
                    "id": f"{scope}:{name}",
                    "name": name,
                    "scope": scope,
                    "transport": transport,
                    "target": _clean_text(target, max_chars=100),
                    "disabled": bool(entry.get("disabled", False)),
                    "configPath": str(cfg_path),
                    "shadowsGlobal": False,
                    "canToggle": True,
                    "toolCount": tool_count,
                    "toolSummaries": tool_summaries,
                }
        except Exception:
            continue

    return sorted(by_name.values(), key=lambda item: (item["scope"], item["name"].lower()))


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
        scan_roots.append((workspace_uri_to_path(ws) / ".agents" / "skills", "workspace"))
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


def compute_catalog_digest(
    disabled_plugins: list[dict[str, Any]],
    disabled_mcps: list[dict[str, Any]] | None = None,
) -> str:
    """Compute stable SHA-256 digest of currently routable disabled targets."""
    canonical = {
        "plugins": [
            {
                "dir": p["dir"],
                "displayName": p["displayName"],
                "description": p.get("description", ""),
                "skills": p.get("skillNames", []),
                "mcps": p.get("mcpNames", []),
            }
            for p in sorted(disabled_plugins, key=lambda x: x["dir"])
        ],
        "mcps": [
            {
                "name": m["name"],
                "scope": m.get("scope", "global"),
                "target": m.get("target", ""),
                "tools": m.get("toolSummaries", []),
            }
            for m in sorted(disabled_mcps or [], key=lambda x: x["name"])
        ],
    }
    encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def discover_routable_targets(
    workspace_paths: list[str] | None = None,
    cfg: dict[str, Any] | None = None,
    gemini_config_dir: Path | None = None,
    mcp_cache_root: Path | None = None,
) -> dict[str, Any]:
    """Discover all routable disabled plugins AND disabled standalone MCP servers."""
    cfg_obj = cfg or {}
    native_cfg = cfg_obj.get("native", {}) if isinstance(cfg_obj.get("native"), dict) else {}
    exclude_dirs = cfg_obj.get("excludeDirs") if isinstance(cfg_obj.get("excludeDirs"), list) else None
    exclude_mcps = set(str(x) for x in (cfg_obj.get("excludeMcps") or []) if str(x).strip())

    inv = discover_plugins(
        workspace_paths=workspace_paths,
        include_builtin=bool(native_cfg.get("includeBuiltin", False)),
        exclude_dirs=exclude_dirs,
        gemini_config_dir=gemini_config_dir,
        include_self=False,
        mcp_cache_root=mcp_cache_root,
    )
    standalone_mcps = discover_standalone_mcps(
        workspace_paths=workspace_paths,
        gemini_config_dir=gemini_config_dir,
        mcp_cache_root=mcp_cache_root,
    )
    disabled_mcps = [
        m for m in standalone_mcps
        if m.get("disabled") and m["name"] not in exclude_mcps
    ]
    digest = compute_catalog_digest(inv["disabled"], disabled_mcps)
    return {
        "source": inv["source"],
        "disabledPlugins": inv["disabled"],
        "disabledMcps": disabled_mcps,
        "catalogDigest": digest,
    }


def format_compact_catalog(
    disabled_plugins: list[dict[str, Any]],
    disabled_mcps: list[dict[str, Any]] | None = None,
    max_desc_chars: int = 110,
    max_skills: int = 4,
) -> str:
    """Format disabled plugins and standalone MCPs into a compact Markdown list."""
    lines: list[str] = []
    for p in disabled_plugins:
        desc = _clean_text(p.get("description", ""), max_chars=max_desc_chars)
        skills_preview = p.get("skillNames", [])[:max_skills]
        hint_parts: list[str] = []
        if skills_preview:
            more = p.get("skillCount", 0) - len(skills_preview)
            tail = f", +{more}" if more > 0 else ""
            hint_parts.append(f"skills: {', '.join(skills_preview)}{tail}")
        elif p.get("mcpToolSummaries"):
            tool_names = [t.split(":", 1)[0].strip() for t in p["mcpToolSummaries"][:max_skills]]
            hint_parts.append(f"tools: {', '.join(tool_names)}")
        hint_suffix = f" [{'; '.join(hint_parts)}]" if hint_parts else ""
        lines.append(
            f"- [{p['displayName']}](customization://{p['dir']}) "
            f"(dir={p['dir']}, {p['mcpCount']} MCP, {p['skillCount']} skills): "
            f"{desc}{hint_suffix}"
        )

    for m in disabled_mcps or []:
        tools_preview = [t.split(":", 1)[0].strip() for t in (m.get("toolSummaries") or [])[:max_skills]]
        tool_suffix = f" [tools: {', '.join(tools_preview)}]" if tools_preview else ""
        target = _clean_text(m.get("target", ""), max_chars=70)
        lines.append(
            f"- MCP `{m['name']}` (standalone, scope={m.get('scope', 'global')}, {m.get('transport', 'stdio')}): "
            f"{target or 'disabled standalone MCP'}{tool_suffix} — enable via Plugin Router UI or `agy mcp enable {m['name']}`"
        )
    return "\n".join(lines)


def build_native_instruction(
    disabled_plugins: list[dict[str, Any]],
    cfg: dict[str, Any],
    is_refresh: bool = False,
    disabled_mcps: list[dict[str, Any]] | None = None,
) -> str:
    """Build universal domain-agnostic Native-mode system instruction."""
    native_cfg = cfg.get("native", {}) if isinstance(cfg.get("native"), dict) else {}
    max_desc = int(native_cfg.get("maxDescChars", 110))
    max_skills = int(native_cfg.get("maxSkillsListed", 4))
    catalog = format_compact_catalog(
        disabled_plugins,
        disabled_mcps=disabled_mcps,
        max_desc_chars=max_desc,
        max_skills=max_skills,
    )

    header = "[Plugin Router — Refresh]" if is_refresh else "[Plugin Router — Native Mode]"
    return (
        f"{header}\n"
        "Live disabled-capability inventory (ALL plugins and standalone MCP servers currently DISABLED on this machine):\n"
        f"{catalog}\n\n"
        "Universal routing policy:\n"
        "1. This check takes priority over immediate first-turn tool execution.\n"
        "2. Evaluate the user's request against EVERY disabled plugin and standalone MCP listed above (regardless of domain or vendor). "
        "Whenever a disabled item provides specialized tools, workflows, or integrations well-suited to the task, STOP before calling workaround tools "
        "(such as search_web, browser, or run_command).\n"
        "3. For a matching disabled plugin: show its exact clickable `[<DisplayName>](customization://<dir>)` link and call `ask_question` with options: "
        '`"Enable <DisplayName> (Recommended)"` and `"Continue with built-in tools"`.\n'
        "4. For a matching disabled standalone MCP: show its exact name (`<name>`), tell the user they can toggle it in the Plugin Router sidebar UI (or run `agy mcp enable <name>`), "
        "and call `ask_question` with options: `\"I will enable MCP <name> (Recommended)\"` and `\"Continue with built-in tools\"`.\n"
        "5. When built-in tools suffice for an adjacent domain, prepend one short line naming the skipped plugin/MCP and how to enable it so the user sees it was evaluated rather than silently skipped."
    )
