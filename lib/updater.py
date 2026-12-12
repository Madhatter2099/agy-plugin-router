"""Zero-dependency safe GitHub release/branch checker and self-updater for agy-plugin-router."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lib import DEFAULT_UPDATE_REPO, PLUGIN_VERSION
from lib.config import REPO_RE, get_plugin_data_dir

ALLOWED_UPDATE_HOSTS = {
    "api.github.com",
    "raw.githubusercontent.com",
    "github.com",
    "codeload.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

RUNTIME_FILES = ("plugin.json", "hooks.json", "mcp_config.json", "README.md", "LICENSE")
RUNTIME_DIRS = ("assets", "rules", "skills", "lib", "scripts")
REQUIRED_UI_BUNDLE = Path("ui") / "dist" / "dashboard.html"

CACHE_TTL_SEC = 6 * 3600
MAX_ARCHIVE_BYTES = 25 * 1024 * 1024
MAX_NOTES_CHARS = 1200


def parse_version(raw: str) -> tuple[int, int, int, int, str]:
    """Parse SemVer strings like 'v0.2.2' or '0.2.2-beta.1' into a sortable tuple."""
    cleaned = (raw or "").strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    m = re.match(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?", cleaned)
    if not m:
        return (0, 0, 0, 0, "")
    major = int(m.group(1) or 0)
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    prerelease = m.group(4) or ""
    # Final releases (no prerelease tag) sort after prereleases with equal X.Y.Z
    is_final = 0 if prerelease else 1
    return (major, minor, patch, is_final, prerelease)


def compare_versions(a: str, b: str) -> int:
    """Compare version strings a and b: return -1 if a < b, 0 if equal, 1 if a > b."""
    pa = parse_version(a)
    pb = parse_version(b)
    if pa < pb:
        return -1
    if pa > pb:
        return 1
    return 0


def _find_gh_binary() -> str | None:
    found = shutil.which("gh")
    if found:
        return found
    for cand in (Path("/opt/homebrew/bin/gh"), Path("/usr/local/bin/gh")):
        if cand.is_file():
            return str(cand)
    return None


def _resolve_github_token(allow_gh_cli: bool = False) -> str:
    for key in ("AGY_ROUTER_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    if allow_gh_cli:
        gh_bin = _find_gh_binary()
        if gh_bin:
            try:
                proc = subprocess.run(
                    [gh_bin, "auth", "token"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    return proc.stdout.strip()
            except Exception:
                pass
    return ""


def _resolve_test_base(api_base_override: str | None = None) -> str:
    raw = (api_base_override if api_base_override is not None else os.environ.get("AGY_ROUTER_UPDATE_TEST_BASE", "")).strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlparse(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme in {"http", "https"} and host in LOOPBACK_HOSTS:
        return raw.rstrip("/")
    raise ValueError(f"Unsupported test base URL (must be loopback http/https): {raw}")


def _validate_update_url(url: str, test_base: str = "") -> str:
    parsed = urllib.parse.urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if test_base:
        tb_parsed = urllib.parse.urlparse(test_base)
        if parsed.scheme in {"http", "https"} and host in LOOPBACK_HOSTS and parsed.netloc == tb_parsed.netloc:
            return url
    if parsed.scheme != "https" or host not in ALLOWED_UPDATE_HOSTS:
        raise ValueError(f"Blocked untrusted update URL: {url}")
    return url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler enforcing HTTPS + host allowlist and stripping auth cross-host."""

    def __init__(self, test_base: str = "") -> None:
        super().__init__()
        self.test_base = test_base

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        safe_url = _validate_update_url(newurl, test_base=self.test_base)
        redirected = super().redirect_request(req, fp, code, msg, headers, safe_url)
        if redirected is None:
            return None
        old_host = (urllib.parse.urlparse(req.full_url).hostname or "").lower()
        new_host = (urllib.parse.urlparse(safe_url).hostname or "").lower()
        if old_host != new_host:
            for hdr in list(redirected.headers.keys()):
                if hdr.lower() == "authorization":
                    redirected.remove_header(hdr)
            for hdr in list(redirected.unredirected_hdrs.keys()):
                if hdr.lower() == "authorization":
                    redirected.unredirected_hdrs.pop(hdr, None)
        return redirected


def _build_opener(test_base: str = "") -> urllib.request.OpenerDirector:
    handlers: list[Any] = [_SafeRedirectHandler(test_base=test_base)]
    if test_base:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _http_get_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 6.0,
    max_bytes: int = MAX_ARCHIVE_BYTES,
    test_base: str = "",
) -> tuple[int, bytes]:
    safe_url = _validate_update_url(url, test_base=test_base)
    req_headers = {
        "User-Agent": f"agy-plugin-router/{PLUGIN_VERSION}",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(safe_url, headers=req_headers, method="GET")
    opener = _build_opener(test_base=test_base)
    with opener.open(req, timeout=timeout) as resp:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Download exceeded safety limit ({max_bytes} bytes)")
            chunks.append(chunk)
        return (int(resp.status), b"".join(chunks))


def _fetch_json_with_token_fallback(
    url: str,
    *,
    timeout: float = 6.0,
    test_base: str = "",
) -> tuple[int, dict[str, Any]]:
    base_headers = {"Accept": "application/vnd.github+json"}
    token = _resolve_github_token(allow_gh_cli=False)
    try:
        hdrs = dict(base_headers)
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        status, data = _http_get_bytes(url, headers=hdrs, timeout=timeout, max_bytes=2 * 1024 * 1024, test_base=test_base)
        parsed = json.loads(data.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("GitHub response must be a JSON object")
        return (status, parsed)
    except urllib.error.HTTPError as exc:
        if exc.code in {401, 403, 404} and not token:
            gh_token = _resolve_github_token(allow_gh_cli=True)
            if gh_token:
                hdrs = dict(base_headers)
                hdrs["Authorization"] = f"Bearer {gh_token}"
                status, data = _http_get_bytes(url, headers=hdrs, timeout=timeout, max_bytes=2 * 1024 * 1024, test_base=test_base)
                parsed = json.loads(data.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("GitHub response must be a JSON object")
                return (status, parsed)
        raise


def _resolve_plugin_root(plugin_root: Path | None = None) -> Path:
    if plugin_root is not None:
        return plugin_root
    return Path(__file__).resolve().parent.parent


def _resolve_cache_path(cache_path: Path | None = None) -> Path:
    if cache_path is not None:
        return cache_path
    return get_plugin_data_dir() / "update_check_cache.json"


def _read_cache(cache_path: Path) -> dict[str, Any] | None:
    try:
        if cache_path.is_file():
            obj = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                return obj
    except Exception:
        pass
    return None


def _write_cache(cache_path: Path, payload: dict[str, Any]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".upd_cache_", suffix=".tmp", dir=str(cache_path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, ensure_ascii=False)
            os.replace(tmp_path, cache_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
    except Exception:
        pass


def _attach_target_capabilities(result: dict[str, Any], target_root: Path) -> dict[str, Any]:
    out = dict(result)
    is_git = (target_root / ".git").exists()
    out["isGitCheckout"] = is_git
    if is_git:
        out["canApply"] = False
        out["applyBlockedReason"] = "当前运行目录为 Git 源码仓库，请改用 git pull && sh install.sh 更新。"
    elif not out.get("ok"):
        out["canApply"] = False
        out["applyBlockedReason"] = str(out.get("error") or "版本检查失败")
    else:
        out["canApply"] = True
        out["applyBlockedReason"] = ""
    return out


def _pick_release_download_url(release: dict[str, Any]) -> str:
    assets = release.get("assets") if isinstance(release.get("assets"), list) else []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        a_name = str(asset.get("name") or "").lower()
        dl = str(asset.get("browser_download_url") or "").strip()
        if dl and "agy-plugin-router" in a_name and a_name.endswith((".tar.gz", ".tgz", ".zip")):
            return dl
    tar_url = str(release.get("tarball_url") or "").strip()
    if tar_url:
        return tar_url
    return str(release.get("zipball_url") or "").strip()


def _sanitize_error(exc: Exception) -> str:
    msg = str(exc)
    # Strip any query strings or bearer fragments defensively
    msg = re.sub(r"(Bearer\s+)[A-Za-z0-9._-]+", r"\1***", msg)
    return msg


def check_for_updates(
    *,
    repo: str | None = None,
    channel: str = "auto",
    force: bool = False,
    current_version: str = PLUGIN_VERSION,
    plugin_root: Path | None = None,
    cache_path: Path | None = None,
    timeout: float = 6.0,
    api_base_override: str | None = None,
) -> dict[str, Any]:
    """Check GitHub releases (or main branch manifest) for newer plugin versions."""
    target_root = _resolve_plugin_root(plugin_root)
    c_path = _resolve_cache_path(cache_path)
    repo_val = (repo or DEFAULT_UPDATE_REPO).strip()
    ch_val = (channel or "auto").strip().lower()
    if ch_val not in {"auto", "release", "main"}:
        ch_val = "auto"

    if not REPO_RE.match(repo_val):
        return _attach_target_capabilities(
            {
                "ok": False,
                "repo": repo_val,
                "channel": ch_val,
                "currentVersion": current_version,
                "latestVersion": current_version,
                "tagName": "",
                "updateAvailable": False,
                "status": "error",
                "error": f"无效 GitHub 仓库格式: {repo_val}",
                "fromCache": False,
                "checkedAt": datetime.now(timezone.utc).isoformat(),
            },
            target_root,
        )

    try:
        test_base = _resolve_test_base(api_base_override)
    except ValueError as exc:
        return _attach_target_capabilities(
            {
                "ok": False,
                "repo": repo_val,
                "channel": ch_val,
                "currentVersion": current_version,
                "latestVersion": current_version,
                "tagName": "",
                "updateAvailable": False,
                "status": "error",
                "error": _sanitize_error(exc),
                "fromCache": False,
                "checkedAt": datetime.now(timezone.utc).isoformat(),
            },
            target_root,
        )

    if not force:
        cached = _read_cache(c_path)
        if cached and cached.get("ok"):
            checked_ts = float(cached.get("_checkedEpoch", 0) or 0)
            age = time.time() - checked_ts
            if (
                age >= 0
                and age < CACHE_TTL_SEC
                and cached.get("repo") == repo_val
                and cached.get("requestedChannel") == ch_val
                and cached.get("currentVersion") == current_version
            ):
                res = {k: v for k, v in cached.items() if not k.startswith("_")}
                res["fromCache"] = True
                return _attach_target_capabilities(res, target_root)

    api_base = test_base or "https://api.github.com"
    raw_base = test_base or "https://raw.githubusercontent.com"
    now_iso = datetime.now(timezone.utc).isoformat()

    try:
        release_obj: dict[str, Any] | None = None
        resolved_channel = ch_val

        if ch_val in {"auto", "release"}:
            rel_url = f"{api_base}/repos/{repo_val}/releases/latest"
            try:
                _, release_obj = _fetch_json_with_token_fallback(rel_url, timeout=timeout, test_base=test_base)
                resolved_channel = "release"
            except urllib.error.HTTPError as exc:
                if exc.code == 404 and ch_val == "auto":
                    release_obj = None
                else:
                    raise

        if release_obj is not None:
            tag_name = str(release_obj.get("tag_name") or "").strip()
            latest_ver = tag_name.lstrip("vV") or str(release_obj.get("name") or "").lstrip("vV") or current_version
            download_url = _pick_release_download_url(release_obj)
            if not download_url:
                raise ValueError("GitHub Release 缺少可用下载包链接")
            cmp_res = compare_versions(latest_ver, current_version)
            if cmp_res > 0:
                status_str = "update_available"
            elif cmp_res < 0:
                status_str = "ahead"
            else:
                status_str = "up_to_date"
            notes = str(release_obj.get("body") or "").strip()
            if len(notes) > MAX_NOTES_CHARS:
                notes = notes[: MAX_NOTES_CHARS - 1].rstrip() + "…"
            result: dict[str, Any] = {
                "ok": True,
                "repo": repo_val,
                "requestedChannel": ch_val,
                "channel": resolved_channel,
                "currentVersion": current_version,
                "latestVersion": latest_ver,
                "tagName": tag_name or f"v{latest_ver}",
                "updateAvailable": cmp_res > 0,
                "status": status_str,
                "releaseName": str(release_obj.get("name") or tag_name or f"v{latest_ver}"),
                "releaseNotes": notes,
                "htmlUrl": str(release_obj.get("html_url") or f"https://github.com/{repo_val}/releases"),
                "downloadUrl": download_url,
                "publishedAt": str(release_obj.get("published_at") or ""),
                "checkedAt": now_iso,
                "fromCache": False,
            }
        else:
            # Main branch manifest fallback (or explicit 'main' channel)
            resolved_channel = "main"
            manifest_obj: dict[str, Any] | None = None
            has_token = bool(_resolve_github_token(allow_gh_cli=False))
            contents_url = f"{api_base}/repos/{repo_val}/contents/plugin.json?ref=main"
            if test_base or has_token:
                try:
                    _, content_res = _fetch_json_with_token_fallback(contents_url, timeout=timeout, test_base=test_base)
                    if "version" in content_res and "content" not in content_res:
                        manifest_obj = content_res
                    elif isinstance(content_res.get("content"), str):
                        decoded = base64.b64decode(content_res["content"]).decode("utf-8")
                        manifest_obj = json.loads(decoded)
                except urllib.error.HTTPError as exc:
                    if exc.code not in {401, 403, 404}:
                        raise
            if manifest_obj is None:
                raw_url = f"{raw_base}/{repo_val}/main/plugin.json"
                try:
                    _, raw_bytes = _http_get_bytes(raw_url, timeout=timeout, max_bytes=512 * 1024, test_base=test_base)
                    parsed_manifest = json.loads(raw_bytes.decode("utf-8"))
                    if isinstance(parsed_manifest, dict):
                        manifest_obj = parsed_manifest
                except urllib.error.HTTPError as exc:
                    if exc.code in {401, 403, 404} and not test_base:
                        _, content_res = _fetch_json_with_token_fallback(contents_url, timeout=timeout, test_base=test_base)
                        if "version" in content_res and "content" not in content_res:
                            manifest_obj = content_res
                        elif isinstance(content_res.get("content"), str):
                            decoded = base64.b64decode(content_res["content"]).decode("utf-8")
                            manifest_obj = json.loads(decoded)
                    else:
                        raise
            if not isinstance(manifest_obj, dict):
                raise ValueError("远端 plugin.json 格式无效")

            latest_ver = str(manifest_obj.get("version") or "").strip().lstrip("vV")
            if not latest_ver:
                raise ValueError("远端 plugin.json 缺少 version 字段")
            cmp_res = compare_versions(latest_ver, current_version)
            if cmp_res > 0:
                status_str = "update_available"
            elif cmp_res < 0:
                status_str = "ahead"
            else:
                status_str = "up_to_date"
            result = {
                "ok": True,
                "repo": repo_val,
                "requestedChannel": ch_val,
                "channel": "main",
                "currentVersion": current_version,
                "latestVersion": latest_ver,
                "tagName": "main",
                "updateAvailable": cmp_res > 0,
                "status": status_str,
                "releaseName": f"main 分支（v{latest_ver}）",
                "releaseNotes": "来自 GitHub main 分支最新清单（当前尚未发布 Release，或已选择 main 通道）。",
                "htmlUrl": f"https://github.com/{repo_val}",
                "downloadUrl": f"{api_base}/repos/{repo_val}/tarball/main",
                "publishedAt": "",
                "checkedAt": now_iso,
                "fromCache": False,
            }

        cache_payload = dict(result)
        cache_payload["_checkedEpoch"] = time.time()
        _write_cache(c_path, cache_payload)
        return _attach_target_capabilities(result, target_root)
    except urllib.error.HTTPError as exc:
        msg = f"GitHub 返回 HTTP {exc.code}"
        if exc.code in {401, 403}:
            msg += "（可能是 API 限流或私有仓库未配置 GITHUB_TOKEN / gh 登录）"
        elif exc.code == 404:
            msg += f"（未找到仓库 {repo_val} 或对应 Release/分支）"
        return _attach_target_capabilities(
            {
                "ok": False,
                "repo": repo_val,
                "requestedChannel": ch_val,
                "channel": ch_val,
                "currentVersion": current_version,
                "latestVersion": current_version,
                "tagName": "",
                "updateAvailable": False,
                "status": "error",
                "error": msg,
                "fromCache": False,
                "checkedAt": now_iso,
            },
            target_root,
        )
    except Exception as exc:
        return _attach_target_capabilities(
            {
                "ok": False,
                "repo": repo_val,
                "requestedChannel": ch_val,
                "channel": ch_val,
                "currentVersion": current_version,
                "latestVersion": current_version,
                "tagName": "",
                "updateAvailable": False,
                "status": "error",
                "error": f"检查更新失败：{_sanitize_error(exc)}",
                "fromCache": False,
                "checkedAt": now_iso,
            },
            target_root,
        )


def _safe_rel_path(raw_name: str) -> Path:
    norm = raw_name.replace("\\", "/").strip("/")
    if not norm or norm == ".":
        return Path(".")
    parts = [p for p in norm.split("/") if p and p != "."]
    if raw_name.startswith("/") or any(p == ".." for p in parts):
        raise ValueError(f"Unsafe archive entry path: {raw_name}")
    return Path(*parts) if parts else Path(".")


def _safe_extract_archive(archive_path: Path, dest_dir: Path) -> Path:
    dest_res = dest_dir.resolve()
    is_zip = zipfile.is_zipfile(archive_path)
    if is_zip:
        with zipfile.ZipFile(archive_path, "r") as zf:
            for zi in zf.infolist():
                # Reject symlinks stored in zip unix mode bits
                mode = (zi.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise ValueError(f"Refusing symlink in archive: {zi.filename}")
                rel = _safe_rel_path(zi.filename)
                if rel == Path("."):
                    continue
                target = (dest_res / rel).resolve()
                if os.path.commonpath([str(dest_res), str(target)]) != str(dest_res):
                    raise ValueError(f"Path traversal in zip entry: {zi.filename}")
                if zi.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(zi, "r") as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
    else:
        with tarfile.open(archive_path, "r:*") as tf:
            for member in tf.getmembers():
                if not (member.isfile() or member.isdir()):
                    raise ValueError(f"Refusing non-regular entry in tar archive: {member.name}")
                rel = _safe_rel_path(member.name)
                if rel == Path("."):
                    continue
                target = (dest_res / rel).resolve()
                if os.path.commonpath([str(dest_res), str(target)]) != str(dest_res):
                    raise ValueError(f"Path traversal in tar entry: {member.name}")
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    src = tf.extractfile(member)
                    if src is None:
                        raise ValueError(f"Unable to extract tar member: {member.name}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)

    if (dest_res / "plugin.json").is_file():
        return dest_res
    subdirs = [child for child in dest_res.iterdir() if child.is_dir() and not child.name.startswith(".")]
    for child in subdirs:
        if (child / "plugin.json").is_file():
            return child
    raise ValueError("解压包中未找到 plugin.json")


def _stage_runtime_tree(src_root: Path, stage_dir: Path) -> None:
    ui_dst = stage_dir / "ui" / "dist"
    ui_dst.mkdir(parents=True, exist_ok=True)

    for rel_file in RUNTIME_FILES:
        src = src_root / rel_file
        if not src.is_file():
            raise ValueError(f"更新包缺少必需文件: {rel_file}")
        shutil.copy2(src, stage_dir / rel_file)

    for rel_dir in RUNTIME_DIRS:
        src = src_root / rel_dir
        if not src.is_dir():
            raise ValueError(f"更新包缺少必需目录: {rel_dir}")
        shutil.copytree(
            src,
            stage_dir / rel_dir,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )

    html_src = src_root / REQUIRED_UI_BUNDLE
    if not html_src.is_file():
        raise ValueError("更新包缺少预构建 UI 产物 ui/dist/dashboard.html")
    html_text = html_src.read_text(encoding="utf-8", errors="ignore")
    if not html_text.strip() or "bundle not found" in html_text:
        raise ValueError("更新包内的 dashboard.html 产物无效")
    shutil.copy2(html_src, ui_dst / "dashboard.html")

    manifest_raw = json.loads((stage_dir / "plugin.json").read_text(encoding="utf-8"))
    if not isinstance(manifest_raw, dict) or manifest_raw.get("name") != "agy-plugin-router":
        raise ValueError("更新包 plugin.json 的 name 字段不是 agy-plugin-router")
    if not str(manifest_raw.get("version") or "").strip():
        raise ValueError("更新包 plugin.json 缺少 version 字段")

    scripts_dir = stage_dir / "scripts"
    if scripts_dir.is_dir():
        for py_file in scripts_dir.glob("*.py"):
            os.chmod(py_file, 0o755)


def _find_agy_bin(override: str | None = None) -> str | None:
    if override is not None:
        return override or None
    found = shutil.which("agy")
    if found:
        return found
    for cand in (
        Path.home() / ".local" / "bin" / "agy",
        Path("/opt/homebrew/bin/agy"),
        Path("/usr/local/bin/agy"),
    ):
        if cand.is_file():
            return str(cand)
    return None


def _refresh_mcp_servers_best_effort() -> bool:
    address = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not address or not csrf_token:
        return False
    url = f"http://{address}/exa.language_server_pb.LanguageServerService/RefreshMcpServers"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={
            "Content-Type": "application/json",
            "x-codeium-csrf-token": csrf_token,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def apply_update(
    *,
    repo: str | None = None,
    channel: str = "auto",
    force_reinstall: bool = False,
    current_version: str = PLUGIN_VERSION,
    plugin_root: Path | None = None,
    cache_path: Path | None = None,
    agy_bin_override: str | None = None,
    api_base_override: str | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Download, verify, strictly validate, and atomically apply a GitHub update."""
    target_root = _resolve_plugin_root(plugin_root).resolve()
    c_path = _resolve_cache_path(cache_path)

    if (target_root / ".git").exists():
        return {
            "ok": False,
            "updated": False,
            "error": "当前运行目录为 Git 源码仓库，禁止自动覆盖。请改用 git pull && sh install.sh。",
        }

    target_manifest = target_root / "plugin.json"
    try:
        existing_manifest = json.loads(target_manifest.read_text(encoding="utf-8"))
    except Exception:
        existing_manifest = {}
    if not isinstance(existing_manifest, dict) or existing_manifest.get("name") != "agy-plugin-router":
        return {
            "ok": False,
            "updated": False,
            "error": f"目标目录不是有效的 agy-plugin-router 安装目录：{target_root}",
        }

    check = check_for_updates(
        repo=repo,
        channel=channel,
        force=True,
        current_version=current_version,
        plugin_root=target_root,
        cache_path=c_path,
        timeout=min(timeout, 8.0),
        api_base_override=api_base_override,
    )
    if not check.get("ok"):
        return {"ok": False, "updated": False, "error": check.get("error") or "检查更新失败", "check": check}

    if not force_reinstall and not check.get("updateAvailable"):
        return {
            "ok": True,
            "updated": False,
            "alreadyUpToDate": True,
            "currentVersion": current_version,
            "latestVersion": check["latestVersion"],
            "check": check,
        }

    try:
        test_base = _resolve_test_base(api_base_override)
    except ValueError as exc:
        return {"ok": False, "updated": False, "error": _sanitize_error(exc), "check": check}

    download_url = str(check.get("downloadUrl") or "")
    token = _resolve_github_token(allow_gh_cli=True)
    hdrs: dict[str, str] = {"Accept": "application/octet-stream"}
    if token:
        hdrs["Authorization"] = f"Bearer {token}"

    data_root = c_path.parent
    staging_parent = data_root / "staging"
    backup_parent = data_root / "backups"
    staging_parent.mkdir(parents=True, exist_ok=True)
    backup_parent.mkdir(parents=True, exist_ok=True)

    stage_dir = Path(tempfile.mkdtemp(prefix="stage_", dir=str(staging_parent)))
    backup_dir = backup_parent / f"bak_{os.getpid()}_{int(time.time())}"
    moved_old = False
    installed_new = False

    try:
        try:
            _, archive_bytes = _http_get_bytes(
                download_url,
                headers=hdrs,
                timeout=timeout,
                max_bytes=MAX_ARCHIVE_BYTES,
                test_base=test_base,
            )
        except urllib.error.HTTPError as exc:
            if exc.code in {401, 403, 404} and token:
                # Retry without Authorization for public downloads if stale token fails
                _, archive_bytes = _http_get_bytes(
                    download_url,
                    headers={"Accept": "application/octet-stream"},
                    timeout=timeout,
                    max_bytes=MAX_ARCHIVE_BYTES,
                    test_base=test_base,
                )
            else:
                raise

        with tempfile.TemporaryDirectory(prefix="agy_router_dl_") as dl_tmp:
            dl_path = Path(dl_tmp)
            suffix = ".zip" if download_url.lower().endswith(".zip") else ".tar.gz"
            archive_file = dl_path / f"release{suffix}"
            archive_file.write_bytes(archive_bytes)
            extract_dir = dl_path / "extracted"
            extract_dir.mkdir(parents=True, exist_ok=True)
            src_root = _safe_extract_archive(archive_file, extract_dir)
            _stage_runtime_tree(src_root, stage_dir)

        agy_bin = _find_agy_bin(override=agy_bin_override)
        if agy_bin:
            proc = subprocess.run(
                [agy_bin, "plugin", "validate", "--strict", str(stage_dir)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
                raise ValueError(f"严格校验失败，已保留原版本：{detail}")

        # Atomic swap using directories outside plugins/
        shutil.move(str(target_root), str(backup_dir))
        moved_old = True
        shutil.move(str(stage_dir), str(target_root))
        installed_new = True
        shutil.rmtree(backup_dir, ignore_errors=True)

        # Update cache to reflect newly installed version
        new_ver = str(check.get("latestVersion") or current_version)
        updated_check = dict(check)
        updated_check["currentVersion"] = new_ver
        updated_check["updateAvailable"] = False
        updated_check["status"] = "up_to_date"
        cache_payload = dict(updated_check)
        cache_payload["_checkedEpoch"] = time.time()
        _write_cache(c_path, cache_payload)

        mcp_refreshed = _refresh_mcp_servers_best_effort()
        restart_hint = (
            "文件已更新并已触发 MCP 刷新：Hooks 下轮对话立即生效；请关闭后重新打开 Plugin Router 面板以加载新版界面。"
            if mcp_refreshed
            else "文件已更新：Hooks 下轮对话立即生效；请刷新或重启 Antigravity / 重开控制中心面板以加载新版界面。"
        )
        return {
            "ok": True,
            "updated": True,
            "alreadyUpToDate": False,
            "previousVersion": current_version,
            "newVersion": new_ver,
            "targetDir": str(target_root),
            "mcpRefreshed": mcp_refreshed,
            "restartHint": restart_hint,
            "check": _attach_target_capabilities(updated_check, target_root),
        }
    except Exception as exc:
        if moved_old and not installed_new and backup_dir.exists() and not target_root.exists():
            try:
                shutil.move(str(backup_dir), str(target_root))
            except Exception:
                pass
        return {
            "ok": False,
            "updated": False,
            "error": f"应用更新失败（已保持原版本）：{_sanitize_error(exc)}",
            "check": check,
        }
    finally:
        if stage_dir.exists() and not installed_new:
            shutil.rmtree(stage_dir, ignore_errors=True)
