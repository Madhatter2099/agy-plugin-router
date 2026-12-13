"""Lightweight external/local intent classifier for Mode B (plugins & standalone MCPs)."""

from __future__ import annotations

import json
import math
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from lib.config import resolve_provider

TRIVIAL_INPUTS = {
    "ok",
    "okay",
    "yes",
    "no",
    "y",
    "n",
    "sure",
    "thanks",
    "thx",
    "continue",
    "go",
    "好",
    "好的",
    "行",
    "可以",
    "是",
    "不是",
    "继续",
    "谢谢",
    "嗯",
}

SYSTEM_PROMPT = (
    "You are a strict capability intent router for an AI coding assistant. "
    "Given the user's latest message and the catalog of currently DISABLED plugins and standalone MCP servers, "
    "identify ONLY disabled targets whose specialized tools or workflows are clearly needed "
    "for the request (explicitly or implicitly). Ignore targets that are merely tangential.\n"
    "Return ONLY valid JSON with this exact schema:\n"
    '{"matched":[{"id":"<exact target id from catalog>","confidence":0.0,"reason":"<brief reason under 15 words>"}]}\n'
    'If no disabled plugin or MCP is needed, return {"matched":[]}.'
)


def should_skip_input(text: str) -> bool:
    """Skip empty, slash-command, or trivial acknowledgement messages."""
    stripped = (text or "").strip()
    if not stripped:
        return True
    if stripped.startswith("/"):
        return True
    normalized = stripped.lower().rstrip("!.。！~～")
    if normalized in TRIVIAL_INPUTS:
        return True
    if len(normalized) <= 2 and normalized.isascii():
        return True
    return False


def extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Extract first valid JSON object from plain or fenced model output."""
    text = (raw_text or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass

    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        try:
            obj = json.loads(fence.group(1))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _build_user_prompt(
    user_input: str,
    disabled_plugins: list[dict[str, Any]],
    disabled_mcps: list[dict[str, Any]] | None = None,
) -> str:
    catalog_items: list[dict[str, Any]] = []
    for p in disabled_plugins:
        entry: dict[str, Any] = {
            "id": f"plugin:{p['dir']}",
            "dir": p["dir"],
            "kind": "plugin",
            "displayName": p["displayName"],
            "description": str(p.get("description") or "")[:240],
        }
        if p.get("skillSummaries"):
            entry["skills"] = p["skillSummaries"][:6]
        if p.get("mcpToolSummaries"):
            entry["tools"] = p["mcpToolSummaries"][:6]
        if p.get("suggestedPrompts"):
            entry["examples"] = p["suggestedPrompts"][:2]
        catalog_items.append(entry)

    mcp_name_counts: dict[str, int] = {}
    for m in disabled_mcps or []:
        mcp_name_counts[m["name"]] = mcp_name_counts.get(m["name"], 0) + 1

    for m in disabled_mcps or []:
        m_name = m["name"]
        m_uid = str(m.get("id") or m_name)
        cat_id = f"mcp:{m_uid}" if mcp_name_counts.get(m_name, 0) > 1 else f"mcp:{m_name}"
        entry = {
            "id": cat_id,
            "name": m_name,
            "kind": "mcp",
            "scope": m.get("scope", "global"),
            "transport": m.get("transport", "stdio"),
        }
        if m.get("displayName") and m["displayName"] != m_name:
            entry["displayName"] = str(m["displayName"])[:80]
        if m.get("description"):
            entry["description"] = str(m["description"])[:160]
        if m.get("toolSummaries"):
            entry["tools"] = list(m["toolSummaries"][:6])
        catalog_items.append(entry)

    return (
        "DISABLED CAPABILITIES CATALOG:\n"
        f"{json.dumps(catalog_items, ensure_ascii=False)}\n\n"
        "USER MESSAGE:\n"
        f"{user_input.strip()[:2000]}"
    )


def _urlopen_for_url(url: str, req: urllib.request.Request, timeout: float) -> str:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8")


def _call_gemini(user_prompt: str, classifier_cfg: dict[str, Any], timeout: float) -> tuple[str, str]:
    api_key = str(classifier_cfg.get("apiKey", "")).strip()
    base_url = str(classifier_cfg.get("baseUrl", "")).strip().rstrip("/")
    if not base_url:
        base_url = "https://generativelanguage.googleapis.com"
    model = str(classifier_cfg.get("model", "")).strip() or "gemini-2.5-flash-lite"

    if ":generateContent" in base_url:
        url = base_url
    else:
        url = f"{base_url}/v1beta/models/{urllib.parse.quote(model)}:generateContent"
    sep = "&" if "?" in url else "?"
    url = f"{url}{sep}key={urllib.parse.quote(api_key)}"

    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0,
            "maxOutputTokens": 256,
            "responseMimeType": "application/json",
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    raw = json.loads(_urlopen_for_url(url, req, timeout))
    candidates = raw.get("candidates") or []
    parts = (((candidates[0] or {}).get("content") or {}).get("parts") or []) if candidates else []
    text = "".join(str(part.get("text") or "") for part in parts if isinstance(part, dict))
    return (text, model)


def _call_openai(user_prompt: str, classifier_cfg: dict[str, Any], timeout: float) -> tuple[str, str]:
    api_key = str(classifier_cfg.get("apiKey", "")).strip()
    base_url = str(classifier_cfg.get("baseUrl", "")).strip().rstrip("/")
    if not base_url:
        base_url = "https://api.openai.com/v1"
    model = str(classifier_cfg.get("model", "")).strip() or "gpt-4o-mini"

    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": 256,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    raw = json.loads(_urlopen_for_url(url, req, timeout))
    choices = raw.get("choices") or []
    msg = (choices[0] or {}).get("message") if choices else {}
    text = str((msg or {}).get("content") or "")
    return (text, model)


def _call_ollama(user_prompt: str, classifier_cfg: dict[str, Any], timeout: float) -> tuple[str, str]:
    ollama_url = str(classifier_cfg.get("ollamaUrl", "")).strip().rstrip("/")
    model = str(classifier_cfg.get("ollamaModel", "")).strip()
    url = ollama_url if ollama_url.endswith("/api/chat") else f"{ollama_url}/api/chat"
    payload = {
        "model": model,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0, "num_predict": 256},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    raw = json.loads(_urlopen_for_url(url, req, timeout))
    msg = raw.get("message") if isinstance(raw.get("message"), dict) else {}
    text = str(msg.get("content") or raw.get("response") or "")
    return (text, model)


def _classify_exception(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in {401, 403}:
            return "http_auth"
        if exc.code == 429:
            return "http_rate_limit"
        if 500 <= exc.code < 600:
            return "http_server"
        return f"http_{exc.code}"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "timeout"
        return "network"
    return "error"


def _safe_float(raw: Any, default: float, min_val: float, max_val: float) -> float:
    try:
        val = float(raw)
        if math.isfinite(val):
            return min(max_val, max(min_val, val))
    except (TypeError, ValueError):
        pass
    return default


def _resolve_match_target(
    raw_id: str,
    raw_dir: str,
    raw_name: str,
    raw_kind: str,
    plugin_by_dir: dict[str, dict[str, Any]],
    mcp_by_id: dict[str, dict[str, Any]],
    mcp_unique_by_name: dict[str, dict[str, Any]],
    mcp_all_names: set[str],
) -> tuple[str, str, str, dict[str, Any] | None]:
    """Resolve candidate match with strict prefixed ID -> explicit kind -> unambiguous bare fallback."""
    if raw_id.startswith("plugin:"):
        p_dir = raw_id[7:].strip()
        if p_dir in plugin_by_dir:
            return ("plugin", p_dir, plugin_by_dir[p_dir]["displayName"], plugin_by_dir[p_dir])
        return ("", "", "", None)
    if raw_id.startswith("mcp:"):
        m_key = raw_id[4:].strip()
        if m_key in mcp_by_id:
            m_obj = mcp_by_id[m_key]
            return ("mcp", str(m_obj.get("id") or m_obj["name"]), m_obj["name"], m_obj)
        if m_key in mcp_unique_by_name:
            m_obj = mcp_unique_by_name[m_key]
            return ("mcp", m_obj["name"], m_obj["name"], m_obj)
        return ("", "", "", None)

    if raw_kind == "plugin":
        cand = raw_dir or raw_id or raw_name
        if cand in plugin_by_dir:
            return ("plugin", cand, plugin_by_dir[cand]["displayName"], plugin_by_dir[cand])
        return ("", "", "", None)
    if raw_kind == "mcp":
        cand = raw_name or raw_id or raw_dir
        if cand in mcp_by_id:
            m_obj = mcp_by_id[cand]
            return ("mcp", str(m_obj.get("id") or m_obj["name"]), m_obj["name"], m_obj)
        if cand in mcp_unique_by_name:
            m_obj = mcp_unique_by_name[cand]
            return ("mcp", m_obj["name"], m_obj["name"], m_obj)
        return ("", "", "", None)

    cand = raw_id or raw_dir or raw_name
    in_plugin = cand in plugin_by_dir
    in_mcp = (cand in mcp_unique_by_name) or (cand in mcp_by_id) or (cand in mcp_all_names)
    # Reject bare ambiguous names without prefix or explicit kind when colliding across kinds
    if in_plugin and in_mcp:
        return ("", "", "", None)
    if raw_dir and raw_dir in plugin_by_dir and not raw_name:
        return ("plugin", raw_dir, plugin_by_dir[raw_dir]["displayName"], plugin_by_dir[raw_dir])
    if raw_name and raw_name in mcp_unique_by_name and not raw_dir and raw_name not in plugin_by_dir:
        m_obj = mcp_unique_by_name[raw_name]
        return ("mcp", m_obj["name"], m_obj["name"], m_obj)
    if in_plugin:
        return ("plugin", cand, plugin_by_dir[cand]["displayName"], plugin_by_dir[cand])
    if cand in mcp_by_id:
        m_obj = mcp_by_id[cand]
        return ("mcp", str(m_obj.get("id") or m_obj["name"]), m_obj["name"], m_obj)
    if cand in mcp_unique_by_name:
        m_obj = mcp_unique_by_name[cand]
        return ("mcp", m_obj["name"], m_obj["name"], m_obj)
    return ("", "", "", None)


def classify_intent(
    user_input: str,
    disabled_plugins: list[dict[str, Any]],
    cfg: dict[str, Any],
    disabled_mcps: list[dict[str, Any]] | None = None,
    timeout_override: float | None = None,
) -> dict[str, Any]:
    """Classify whether user_input requires any disabled plugin or standalone MCP."""
    classifier_cfg = cfg.get("classifier", {}) if isinstance(cfg.get("classifier"), dict) else {}
    provider = resolve_provider(classifier_cfg)
    timeout = _safe_float(classifier_cfg.get("timeoutSec", 3.0), 3.0, 0.2, 30.0)
    if timeout_override is not None:
        capped = _safe_float(timeout_override, timeout, 0.2, 30.0)
        timeout = min(timeout, capped)
    threshold = _safe_float(classifier_cfg.get("confidenceThreshold", 0.72), 0.72, 0.0, 1.0)
    mcps_list = list(disabled_mcps or [])

    if (not disabled_plugins and not mcps_list) or should_skip_input(user_input):
        return {
            "ok": True,
            "skipped": True,
            "matched": [],
            "provider": provider,
            "model": "",
            "latencyMs": 0,
        }

    user_prompt = _build_user_prompt(user_input, disabled_plugins, disabled_mcps=mcps_list)

    plugin_by_dir = {p["dir"]: p for p in disabled_plugins}
    mcp_by_id: dict[str, dict[str, Any]] = {}
    mcp_name_counts: dict[str, int] = {}
    for m in mcps_list:
        uid = str(m.get("id") or m["name"])
        mcp_by_id[uid] = m
        mcp_name_counts[m["name"]] = mcp_name_counts.get(m["name"], 0) + 1
    mcp_unique_by_name = {m["name"]: m for m in mcps_list if mcp_name_counts.get(m["name"], 0) == 1}
    mcp_all_names = set(mcp_name_counts.keys())

    started = time.monotonic()
    try:
        if provider == "gemini":
            raw_text, model_used = _call_gemini(user_prompt, classifier_cfg, timeout)
        elif provider == "ollama":
            raw_text, model_used = _call_ollama(user_prompt, classifier_cfg, timeout)
        else:
            raw_text, model_used = _call_openai(user_prompt, classifier_cfg, timeout)

        latency_ms = int((time.monotonic() - started) * 1000)
        parsed = extract_json_object(raw_text)
        if parsed is None:
            return {
                "ok": False,
                "errorType": "invalid_json",
                "error": "Classifier returned non-JSON output",
                "matched": [],
                "provider": provider,
                "model": model_used,
                "latencyMs": latency_ms,
            }

        raw_matches = parsed.get("matched")
        if not isinstance(raw_matches, list):
            return {
                "ok": False,
                "errorType": "invalid_schema",
                "error": "Classifier JSON missing required 'matched' list",
                "matched": [],
                "provider": provider,
                "model": model_used,
                "latencyMs": latency_ms,
            }

        candidates: list[dict[str, Any]] = []
        for item in raw_matches:
            if not isinstance(item, dict):
                return {
                    "ok": False,
                    "errorType": "invalid_schema",
                    "error": "Classifier 'matched' entry must be an object",
                    "matched": [],
                    "provider": provider,
                    "model": model_used,
                    "latencyMs": latency_ms,
                }

            for str_field in ("id", "dir", "name", "kind"):
                raw_field_val = item.get(str_field)
                if raw_field_val is not None and not isinstance(raw_field_val, str):
                    return {
                        "ok": False,
                        "errorType": "invalid_schema",
                        "error": f"Classifier match field '{str_field}' must be a string",
                        "matched": [],
                        "provider": provider,
                        "model": model_used,
                        "latencyMs": latency_ms,
                    }

            raw_id = (item.get("id") or "").strip()
            raw_dir = (item.get("dir") or "").strip()
            raw_name = (item.get("name") or "").strip()
            raw_kind = (item.get("kind") or "").strip().lower()
            if not (raw_id or raw_dir or raw_name):
                return {
                    "ok": False,
                    "errorType": "invalid_schema",
                    "error": "Classifier match entry missing target identifier",
                    "matched": [],
                    "provider": provider,
                    "model": model_used,
                    "latencyMs": latency_ms,
                }
            if raw_kind and raw_kind not in {"plugin", "mcp"}:
                return {
                    "ok": False,
                    "errorType": "invalid_schema",
                    "error": f"Classifier match invalid kind: {raw_kind}",
                    "matched": [],
                    "provider": provider,
                    "model": model_used,
                    "latencyMs": latency_ms,
                }
            if (raw_id.startswith("plugin:") and raw_kind == "mcp") or (raw_id.startswith("mcp:") and raw_kind == "plugin"):
                return {
                    "ok": False,
                    "errorType": "invalid_schema",
                    "error": "Classifier match kind conflicts with prefixed id",
                    "matched": [],
                    "provider": provider,
                    "model": model_used,
                    "latencyMs": latency_ms,
                }

            raw_conf = item.get("confidence")
            if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
                return {
                    "ok": False,
                    "errorType": "invalid_schema",
                    "error": "Classifier confidence must be a JSON number",
                    "matched": [],
                    "provider": provider,
                    "model": model_used,
                    "latencyMs": latency_ms,
                }
            conf = float(raw_conf)
            if not math.isfinite(conf) or conf < 0.0 or conf > 1.0:
                return {
                    "ok": False,
                    "errorType": "invalid_schema",
                    "error": "Classifier confidence out of [0, 1] range",
                    "matched": [],
                    "provider": provider,
                    "model": model_used,
                    "latencyMs": latency_ms,
                }

            if conf < threshold:
                continue

            target_kind, target_key, display_name, matched_obj = _resolve_match_target(
                raw_id,
                raw_dir,
                raw_name,
                raw_kind,
                plugin_by_dir,
                mcp_by_id,
                mcp_unique_by_name,
                mcp_all_names,
            )
            if not target_kind or matched_obj is None:
                continue

            canonical_id = f"{target_kind}:{target_key}"
            raw_reason = item.get("reason")
            reason_str = raw_reason.strip()[:140] if isinstance(raw_reason, str) else ""
            entry_out: dict[str, Any] = {
                "id": canonical_id,
                "kind": target_kind,
                "displayName": display_name,
                "confidence": round(conf, 3),
                "reason": reason_str,
            }
            if target_kind == "plugin":
                entry_out["dir"] = target_key
                entry_out["dirVerified"] = bool(matched_obj.get("dirVerified", False))
            else:
                entry_out["targetId"] = str(matched_obj.get("id") or matched_obj["name"])
                entry_out["name"] = matched_obj["name"]
                entry_out["scope"] = matched_obj.get("scope", "global")
            candidates.append(entry_out)

        candidates.sort(key=lambda m: m["confidence"], reverse=True)
        deduped: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for entry_out in candidates:
            if entry_out["id"] in seen_ids:
                continue
            seen_ids.add(entry_out["id"])
            deduped.append(entry_out)
            if len(deduped) >= 2:
                break

        return {
            "ok": True,
            "skipped": False,
            "matched": deduped,
            "provider": provider,
            "model": model_used,
            "latencyMs": latency_ms,
        }
    except Exception as exc:
        latency_ms = int((time.monotonic() - started) * 1000)
        return {
            "ok": False,
            "errorType": _classify_exception(exc),
            "error": str(exc),
            "matched": [],
            "provider": provider,
            "model": str(classifier_cfg.get("model") or classifier_cfg.get("ollamaModel") or ""),
            "latencyMs": latency_ms,
        }
