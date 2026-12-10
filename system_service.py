"""
system_service.py - App versioning, GitHub Releases update checker,
rotating file logging, username-sanitized crash diagnostics, and MCP launch metadata.
"""

from __future__ import annotations

import getpass
import hashlib
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import requests

import app_paths
import user_prefs

logger = logging.getLogger("system_service")

DEFAULT_GITHUB_REPO = "dipeshgandhi22/Free--Opensource-StockMarket--Screener"
GITHUB_REPO = os.environ.get("GITHUB_REPO", "").strip() or DEFAULT_GITHUB_REPO

UPDATE_CACHE_TTL_SECONDS = 24 * 3600
UPDATE_CACHE_FILENAME = "update_check_cache.json"
CRASH_MARKER_FILENAME = "crash_marker.json"
LOG_FILENAME = "terminal.log"
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 3
DEFAULT_VERSION = "1.0.0"

_LOG_LOCK = threading.Lock()
_EXCEPTHOOK_INSTALLED = False

# Patterns matching user home directory paths across macOS, Linux, and Windows (single or double backslashes)
_MAC_LINUX_USER_RE = re.compile(r"(/(?:Users|home)/)([^/\s\"':;,\)\]]+)")
_WIN_BACKSLASH_USER_RE = re.compile(r"([A-Za-z]:\\{1,2}Users\\{1,2})([^\\/\s\"':;,\)\]]+)")
_WIN_SLASH_USER_RE = re.compile(r"([A-Za-z]:/Users/)([^/\s\"':;,\)\]]+)")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE)


def get_github_repo() -> str:
    """Return configured GitHub owner/repo slug."""
    return os.environ.get("GITHUB_REPO", "").strip() or GITHUB_REPO


def get_version() -> str:
    """Read application semantic version from bundled VERSION file."""
    candidates = [
        app_paths.get_bundle_path("VERSION"),
        Path(__file__).resolve().parent / "VERSION",
    ]
    for path in candidates:
        try:
            if path.exists():
                text = path.read_text(encoding="utf-8").strip()
                if text:
                    return text
        except OSError:
            continue
    return DEFAULT_VERSION


def get_logs_dir() -> Path:
    """Return directory for application log files inside DATA_DIR."""
    return app_paths.get_data_dir() / "logs"


def get_log_file_path() -> Path:
    """Return path to the rotating terminal log file."""
    return get_logs_dir() / LOG_FILENAME


def get_crash_marker_path() -> Path:
    """Return path to the persisted crash marker JSON file."""
    return app_paths.get_data_dir() / CRASH_MARKER_FILENAME


def sanitize_log_text(text: str) -> str:
    """Redact OS home directory usernames and bearer tokens from diagnostic text."""
    if not text:
        return ""
    cleaned = str(text)

    # Redact explicit current OS home path (including whitespace usernames and slash variants)
    # before regex passes so partial first-token matches cannot leave trailing username parts behind.
    home_str = str(Path.home())
    if home_str and len(home_str) > 3:
        home_backslash = home_str.replace("/", "\\")
        home_variants = {
            home_str,
            home_str.replace("\\", "/"),
            home_backslash,
            home_backslash.replace("\\", "\\\\"),
        }
        for variant in sorted((v for v in home_variants if len(v) > 3), key=len, reverse=True):
            cleaned = cleaned.replace(variant, "<HOME>")

    cleaned = _MAC_LINUX_USER_RE.sub(r"\1<USER>", cleaned)
    cleaned = _WIN_BACKSLASH_USER_RE.sub(r"\1<USER>", cleaned)
    cleaned = _WIN_SLASH_USER_RE.sub(r"\1<USER>", cleaned)
    cleaned = _BEARER_RE.sub(r"\1<REDACTED>", cleaned)

    try:
        current_user = getpass.getuser()
    except Exception:
        current_user = os.environ.get("USER") or os.environ.get("USERNAME") or ""
    if current_user and len(current_user) >= 3:
        cleaned = re.sub(
            rf"((?:USER|USERNAME|HOME)=){re.escape(current_user)}(?=$|[\s\"':;,\)\]])",
            r"\1<USER>",
            cleaned,
        )
    return cleaned


class _SanitizingRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler that sanitizes log lines before writing to disk."""

    _ist_log_handler = True

    def format(self, record: logging.LogRecord) -> str:
        return sanitize_log_text(super().format(record))


def configure_file_logging(level: int = logging.INFO) -> logging.Handler:
    """Attach a rotating, username-sanitizing file handler writing to DATA_DIR/logs/terminal.log."""
    log_path = get_log_file_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    target_resolved = str(log_path.resolve())

    with _LOG_LOCK:
        root_logger = logging.getLogger()
        if root_logger.level == logging.NOTSET or root_logger.level > level:
            root_logger.setLevel(level)

        for existing in list(root_logger.handlers):
            if getattr(existing, "_ist_log_handler", False):
                if getattr(existing, "baseFilename", None) == target_resolved:
                    return existing
                root_logger.removeHandler(existing)
                try:
                    existing.close()
                except Exception:
                    pass

        handler = _SanitizingRotatingFileHandler(
            filename=target_resolved,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        handler.setLevel(level)
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        root_logger.addHandler(handler)
        return handler


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    """Persist JSON data atomically via temporary file and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.stem}_", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def record_crash(exc: BaseException | str, context: str = "unhandled") -> Dict[str, Any]:
    """Log an unhandled exception safely and write a sanitized crash marker file."""
    configure_file_logging()
    if isinstance(exc, BaseException):
        error_type = type(exc).__name__
        raw_message = str(exc) or error_type
        raw_tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    else:
        error_type = "Error"
        raw_message = str(exc)
        raw_tb = traceback.format_exc()

    sanitized_message = sanitize_log_text(raw_message)
    sanitized_tb = sanitize_log_text(raw_tb)
    sanitized_context = sanitize_log_text(context)

    logger.error(
        "Unhandled error [%s] (%s): %s\n%s",
        sanitized_context,
        error_type,
        sanitized_message,
        sanitized_tb,
    )

    marker = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "context": sanitized_context,
        "error_type": error_type,
        "message": sanitized_message[:500],
        "traceback": sanitized_tb[-4000:],
    }
    try:
        _atomic_write_json(get_crash_marker_path(), marker)
    except Exception as write_exc:
        logger.warning("Failed to write crash marker: %s", write_exc)
    return marker


def get_crash_marker() -> Optional[Dict[str, Any]]:
    """Return the latest sanitized crash marker if present, else None."""
    path = get_crash_marker_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        return {
            "timestamp": data.get("timestamp"),
            "context": sanitize_log_text(str(data.get("context") or "")),
            "error_type": str(data.get("error_type") or "Error"),
            "message": sanitize_log_text(str(data.get("message") or "")),
            "traceback": sanitize_log_text(str(data.get("traceback") or "")),
        }
    except Exception:
        return None


def clear_crash_marker() -> bool:
    """Remove the persisted crash marker file if it exists."""
    path = get_crash_marker_path()
    if not path.exists():
        return False
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def install_excepthook() -> None:
    """Wrap sys.excepthook once to record uncaught top-level exceptions."""
    global _EXCEPTHOOK_INSTALLED
    if _EXCEPTHOOK_INSTALLED or getattr(sys.excepthook, "_ist_excepthook", False):
        _EXCEPTHOOK_INSTALLED = True
        return

    orig_hook = sys.excepthook

    def _hook(exc_type, exc_value, exc_tb):
        if not issubclass(exc_type, KeyboardInterrupt):
            try:
                if exc_value is not None:
                    exc_value.__traceback__ = exc_tb
                    record_crash(exc_value, context="sys.excepthook")
                else:
                    record_crash(str(exc_type), context="sys.excepthook")
            except Exception:
                pass
        if orig_hook is not None and not getattr(orig_hook, "_ist_excepthook", False):
            orig_hook(exc_type, exc_value, exc_tb)

    _hook._ist_excepthook = True  # type: ignore[attr-defined]
    sys.excepthook = _hook
    _EXCEPTHOOK_INSTALLED = True


def _parse_version(version_str: str) -> tuple[int, ...]:
    """Parse a semantic version string into an integer tuple for comparisons."""
    clean = (version_str or "").strip().lstrip("vV")
    base = re.split(r"[-+]", clean, maxsplit=1)[0]
    parts: List[int] = []
    for part in base.split("."):
        match = re.match(r"(\d+)", part.strip())
        parts.append(int(match.group(1)) if match else 0)
    return tuple(parts) if parts else (0,)


def _is_newer_version(latest: str, current: str) -> bool:
    """Return True when latest semantic version is strictly greater than current."""
    if not latest:
        return False
    latest_tuple = _parse_version(latest)
    current_tuple = _parse_version(current)
    max_len = max(len(latest_tuple), len(current_tuple))
    latest_padded = latest_tuple + (0,) * (max_len - len(latest_tuple))
    current_padded = current_tuple + (0,) * (max_len - len(current_tuple))
    return latest_padded > current_padded


def _build_update_response(
    *,
    current_version: str,
    latest_version: Optional[str],
    auto_enabled: bool,
    skipped_version: str,
    release_url: Optional[str] = None,
    release_notes: str = "",
    published_at: Optional[str] = None,
    checked_at: Optional[str] = None,
    cached: bool = False,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    normalized_latest = (latest_version or "").strip().lstrip("vV") or None
    is_newer = bool(normalized_latest) and _is_newer_version(
        normalized_latest, current_version
    )
    is_skipped = bool(
        is_newer and skipped_version and normalized_latest == skipped_version
    )
    return {
        "current_version": current_version,
        "latest_version": normalized_latest,
        "update_available": bool(is_newer and not is_skipped),
        "skipped": is_skipped,
        "auto_check_enabled": auto_enabled,
        "release_url": release_url,
        "release_notes": release_notes,
        "published_at": published_at,
        "checked_at": checked_at,
        "cached": cached,
        "error": error,
    }


def _read_update_cache(cache_path: Path, repo: str) -> Optional[Dict[str, Any]]:
    """Load cached GitHub release metadata if present, valid, and within 24h TTL."""
    if not cache_path.exists():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        if data.get("github_repo") != repo:
            return None
        checked_ts = float(data.get("checked_ts", 0))
        if (time.time() - checked_ts) >= UPDATE_CACHE_TTL_SECONDS:
            return None
        return data
    except Exception:
        return None


def _validate_release_url(url: Any, repo: str) -> str:
    """Ensure release_url uses an https:// scheme, falling back to GitHub releases."""
    if isinstance(url, str) and url.startswith("https://"):
        return url
    return f"https://github.com/{repo}/releases/latest"


def check_github_update(force: bool = False) -> Dict[str, Any]:
    """Check GitHub Releases API for a newer version with 24h caching and offline fallback."""
    current_version = get_version()
    prefs = user_prefs.load_prefs()
    auto_enabled = bool(prefs.get("auto_check_updates", True))
    skipped_version = str(prefs.get("skipped_version", "") or "").strip().lstrip("vV")
    repo = get_github_repo()

    if not force and not auto_enabled:
        return _build_update_response(
            current_version=current_version,
            latest_version=None,
            auto_enabled=False,
            skipped_version=skipped_version,
        )

    cache_path = app_paths.get_data_dir() / UPDATE_CACHE_FILENAME
    if not force:
        cached = _read_update_cache(cache_path, repo)
        if cached is not None:
            return _build_update_response(
                current_version=current_version,
                latest_version=cached.get("latest_version"),
                auto_enabled=auto_enabled,
                skipped_version=skipped_version,
                release_url=_validate_release_url(cached.get("release_url"), repo),
                release_notes=str(cached.get("release_notes") or ""),
                published_at=cached.get("published_at"),
                checked_at=cached.get("checked_at"),
                cached=True,
                error=None,
            )

    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"IndianStockTerminal/{current_version}",
    }
    try:
        resp = requests.get(api_url, headers=headers, timeout=5)
    except Exception as exc:
        logger.debug("GitHub update check failed: %s", exc)
        return _build_update_response(
            current_version=current_version,
            latest_version=None,
            auto_enabled=auto_enabled,
            skipped_version=skipped_version,
            error=f"Update check unavailable: {sanitize_log_text(str(exc))}",
        )

    if getattr(resp, "status_code", 0) != 200:
        status = getattr(resp, "status_code", "unknown")
        return _build_update_response(
            current_version=current_version,
            latest_version=None,
            auto_enabled=auto_enabled,
            skipped_version=skipped_version,
            error=f"GitHub Releases returned HTTP {status}",
        )

    try:
        payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("expected JSON object")
    except Exception as exc:
        return _build_update_response(
            current_version=current_version,
            latest_version=None,
            auto_enabled=auto_enabled,
            skipped_version=skipped_version,
            error=f"Invalid GitHub release payload: {exc}",
        )

    latest_version = str(payload.get("tag_name") or "").strip().lstrip("vV")
    release_url = _validate_release_url(payload.get("html_url"), repo)
    release_notes = str(payload.get("body") or "")[:1000]
    published_at = payload.get("published_at")
    checked_at = datetime.now(timezone.utc).isoformat()

    cache_record = {
        "github_repo": repo,
        "latest_version": latest_version,
        "release_url": release_url,
        "release_notes": release_notes,
        "published_at": published_at,
        "checked_at": checked_at,
        "checked_ts": time.time(),
    }
    try:
        _atomic_write_json(cache_path, cache_record)
    except Exception as exc:
        logger.debug("Unable to persist update check cache: %s", exc)

    return _build_update_response(
        current_version=current_version,
        latest_version=latest_version,
        auto_enabled=auto_enabled,
        skipped_version=skipped_version,
        release_url=release_url,
        release_notes=release_notes,
        published_at=published_at,
        checked_at=checked_at,
        cached=False,
        error=None,
    )


def get_mcp_launch_spec() -> Dict[str, Any]:
    """Return command and args for running the local stdio MCP server on this platform."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        mcp_bin = (
            "IndianStockTerminal-mcp.exe"
            if sys.platform == "win32"
            else "IndianStockTerminal-mcp"
        )
        candidate = exe_dir / mcp_bin
        if not candidate.exists():
            candidate = app_paths.get_bundle_path(mcp_bin)
        return {
            "mcp_command": str(candidate),
            "mcp_args": [],
        }

    mcp_script = app_paths.get_bundle_path("mcp_server.py")
    if not mcp_script.exists():
        mcp_script = Path(__file__).resolve().parent / "mcp_server.py"
    return {
        "mcp_command": sys.executable,
        "mcp_args": [str(mcp_script)],
    }


def get_system_info() -> Dict[str, Any]:
    """Return runtime metadata, DATA_DIR, and MCP configuration paths for the UI."""
    mcp_spec = get_mcp_launch_spec()
    return {
        "version": get_version(),
        "os": platform.system(),
        "os_release": platform.release(),
        "platform": sys.platform,
        "arch": platform.machine(),
        "python_version": platform.python_version(),
        "frozen": bool(getattr(sys, "frozen", False)),
        "data_dir": str(app_paths.get_data_dir()),
        "log_path": str(get_log_file_path()),
        "github_repo": get_github_repo(),
        "mcp_command": mcp_spec["mcp_command"],
        "mcp_args": mcp_spec["mcp_args"],
    }


def _read_log_tail(log_path: Path, tail_lines: int = 80) -> str:
    """Read and sanitize the tail of terminal.log without loading unbounded files."""
    if not log_path.exists():
        return ""
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        tail = "".join(lines[-max(1, min(tail_lines, 200)):])
        if len(tail) > 8000:
            tail = tail[-8000:]
        return sanitize_log_text(tail)
    except OSError as exc:
        return f"Unable to read log file: {sanitize_log_text(str(exc))}"


def get_diagnostics_bundle(tail_lines: int = 80) -> Dict[str, Any]:
    """Build a username-sanitized crash diagnostics bundle and pre-filled GitHub Issue URL."""
    version = get_version()
    os_name = platform.system()
    os_release = platform.release()
    arch = platform.machine()
    python_ver = platform.python_version()
    frozen = bool(getattr(sys, "frozen", False))
    repo = get_github_repo()

    log_path = get_log_file_path()
    sanitized_tail = _read_log_tail(log_path, tail_lines=tail_lines)
    crash_marker = get_crash_marker()

    summary_lines = [
        f"App Version: {version}",
        f"OS: {os_name} {os_release} ({arch})",
        f"Python: {python_ver} (frozen={frozen})",
    ]
    if crash_marker:
        summary_lines.extend(
            [
                "",
                "Recent Crash Marker:",
                f"Time: {crash_marker.get('timestamp')}",
                f"Context: {crash_marker.get('context')}",
                f"Error: {crash_marker.get('error_type')}: {crash_marker.get('message')}",
                "Traceback:",
                crash_marker.get("traceback") or "(none)",
            ]
        )

    header_text = sanitize_log_text("\n".join(summary_lines))
    if sanitized_tail:
        diagnostics_text = sanitize_log_text(f"{header_text}\n\nRecent Log Tail:\n{sanitized_tail}")
    else:
        diagnostics_text = header_text

    issue_title = (
        f"[Bug] {crash_marker.get('error_type')}: {crash_marker.get('message', '')[:60]}"
        if crash_marker
        else f"[Issue] Indian Stock Terminal v{version} ({os_name} {arch})"
    )
    issue_body_prefix = (
        "### Describe the issue\n"
        "<!-- Please describe what you were doing when the issue occurred -->\n\n"
        "### Diagnostics (auto-sanitized)\n"
        "```\n"
    )
    max_body_diag = 4500
    tail_header = "\n\nRecent Log Tail:\n"
    remaining = max_body_diag - len(header_text) - len(tail_header)
    if sanitized_tail and remaining > 0:
        if len(sanitized_tail) > remaining:
            marker = "...(truncated)...\n"
            if remaining > len(marker) + 20:
                tail_for_url = marker + sanitized_tail[-(remaining - len(marker)):]
            else:
                tail_for_url = sanitized_tail[-remaining:]
        else:
            tail_for_url = sanitized_tail
        body_diag = f"{header_text}{tail_header}{tail_for_url}"
    else:
        body_diag = header_text[:max_body_diag]
    issue_body = f"{issue_body_prefix}{body_diag}\n```\n"
    issue_query = urlencode({"title": issue_title, "body": issue_body})
    github_issue_url = f"https://github.com/{repo}/issues/new?{issue_query}"

    return {
        "version": version,
        "os": os_name,
        "os_release": os_release,
        "arch": arch,
        "python_version": python_ver,
        "frozen": frozen,
        "data_dir": sanitize_log_text(str(app_paths.get_data_dir())),
        "log_path": sanitize_log_text(str(log_path)),
        "has_recent_crash": crash_marker is not None,
        "crash_marker": crash_marker,
        "log_tail": sanitized_tail,
        "diagnostics_text": diagnostics_text,
        "github_issue_url": github_issue_url,
    }


# ==========================================
# IN-APP GITHUB CODE UPDATER (LOCAL-FIRST)
# ==========================================
_CODE_UPDATE_LOCK = threading.Lock()
_INSTALLED_COMMIT_FILENAME = "installed_commit.json"
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")

# Directories & files that belong to the user's local machine/data and must NEVER be overwritten
_PROTECTED_TOP_DIRS = frozenset({
    "data",
    ".venv",
    ".python311",
    ".python311.tar.gz",
    "venv",
    "env",
    ".git",
    "logs",
    "dist",
    "build",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
})
_PROTECTED_FILES = frozenset({
    ".env",
    ".env.local",
    "user_prefs.json",
    "results_feed.json",
    "overview_summary_cache.json",
    "update_check_cache.json",
    "installed_commit.json",
    "crash_marker.json",
    "terminal.db",
    "terminal.db-wal",
    "terminal.db-shm",
})
_PROTECTED_SUFFIXES = (".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".log")


def _validate_repo_slug(repo: str) -> str:
    cleaned = (repo or "").strip()
    if not _GITHUB_REPO_RE.match(cleaned) or ".." in cleaned:
        raise ValueError("Invalid GitHub repository configuration.")
    return cleaned


def _validate_branch_name(branch: Optional[str]) -> str:
    cleaned = (branch or "main").strip()
    if not cleaned:
        return "main"
    if not _BRANCH_NAME_RE.match(cleaned) or ".." in cleaned or cleaned.startswith("-"):
        raise ValueError("Invalid branch name.")
    return cleaned


def _get_app_source_root() -> Path:
    return Path(__file__).resolve().parent


def _has_git_checkout(root: Path) -> bool:
    return (root / ".git").exists() and shutil.which("git") is not None


def _run_git(root: Path, args: List[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=timeout,
        shell=False,
    )


def _file_sha256(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_installed_commit_record() -> Dict[str, Any]:
    path = app_paths.get_data_dir() / _INSTALLED_COMMIT_FILENAME
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _fetch_github_latest_commit(repo: str, branch: str) -> Dict[str, Any]:
    """Fetch latest commit metadata from GitHub's official REST API for the configured repo & branch."""
    safe_repo = _validate_repo_slug(repo)
    safe_branch = _validate_branch_name(branch)
    url = f"https://api.github.com/repos/{safe_repo}/commits/{safe_branch}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"IndianStockTerminal/{get_version()}",
    }
    resp = requests.get(url, headers=headers, timeout=10)
    if resp.status_code == 404 and safe_branch == "main":
        # Fallback check for repos whose default branch is 'master'
        url = f"https://api.github.com/repos/{safe_repo}/commits/master"
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            safe_branch = "master"
    if resp.status_code != 200:
        raise RuntimeError(f"GitHub API returned HTTP {resp.status_code}")
    data = resp.json()
    if not isinstance(data, dict) or not data.get("sha"):
        raise RuntimeError("Unexpected GitHub commit payload")
    commit_obj = data.get("commit") or {}
    author_obj = commit_obj.get("author") or {}
    first_line = str(commit_obj.get("message") or "").splitlines()[0][:140]
    return {
        "branch": safe_branch,
        "sha": str(data.get("sha")),
        "short_sha": str(data.get("sha"))[:7],
        "message": first_line,
        "date": author_obj.get("date"),
        "author": str(author_obj.get("name") or ""),
        "html_url": _validate_release_url(data.get("html_url"), safe_repo),
    }


def get_code_update_status(branch: Optional[str] = None) -> Dict[str, Any]:
    """Inspect local installation mode (git / zip / frozen) and compare against latest GitHub commit."""
    repo = _validate_repo_slug(get_github_repo())
    version = get_version()
    root = _get_app_source_root()
    frozen = bool(getattr(sys, "frozen", False))

    if frozen:
        release_info = check_github_update(force=False)
        return {
            "mode": "frozen",
            "can_self_update": False,
            "repo": repo,
            "repo_url": f"https://github.com/{repo}",
            "release_url": release_info.get("release_url") or f"https://github.com/{repo}/releases/latest",
            "current_version": version,
            "latest_version": release_info.get("latest_version"),
            "update_available": bool(release_info.get("update_available")),
            "branch": "main",
            "local_sha": None,
            "remote_sha": None,
            "remote_message": release_info.get("release_notes", "")[:140],
            "note": "Standalone desktop builds update via the latest GitHub Release installer.",
        }

    is_git = _has_git_checkout(root)
    active_branch = branch
    local_sha = None
    dirty_files = 0

    if is_git:
        try:
            if not active_branch:
                b_res = _run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
                b_name = (b_res.stdout or "").strip()
                active_branch = b_name if b_res.returncode == 0 and b_name and b_name != "HEAD" else "main"
            sha_res = _run_git(root, ["rev-parse", "HEAD"])
            if sha_res.returncode == 0:
                local_sha = (sha_res.stdout or "").strip()
            st_res = _run_git(root, ["status", "--porcelain"])
            if st_res.returncode == 0:
                dirty_files = len([ln for ln in (st_res.stdout or "").splitlines() if ln.strip()])
        except Exception as exc:
            logger.debug("Git local inspection warning: %s", exc)
    else:
        rec = _read_installed_commit_record()
        local_sha = rec.get("sha")
        if not active_branch:
            active_branch = rec.get("branch") or "main"

    safe_branch = _validate_branch_name(active_branch)

    remote_info: Optional[Dict[str, Any]] = None
    error_msg: Optional[str] = None
    try:
        remote_info = _fetch_github_latest_commit(repo, safe_branch)
        safe_branch = remote_info["branch"]
    except Exception as exc:
        error_msg = sanitize_log_text(str(exc))

    remote_sha = remote_info.get("sha") if remote_info else None
    update_available = bool(remote_sha and (not local_sha or local_sha != remote_sha))

    return {
        "mode": "git" if is_git else "zip",
        "can_self_update": True,
        "repo": repo,
        "repo_url": f"https://github.com/{repo}",
        "release_url": f"https://github.com/{repo}/releases/latest",
        "current_version": version,
        "branch": safe_branch,
        "local_sha": local_sha[:7] if local_sha else None,
        "local_sha_full": local_sha,
        "remote_sha": remote_info.get("short_sha") if remote_info else None,
        "remote_sha_full": remote_sha,
        "remote_message": remote_info.get("message") if remote_info else "",
        "remote_date": remote_info.get("date") if remote_info else None,
        "remote_author": remote_info.get("author") if remote_info else "",
        "dirty_files": dirty_files,
        "update_available": update_available,
        "error": error_msg,
    }


def _is_protected_rel_path(rel_parts: tuple[str, ...]) -> bool:
    if not rel_parts:
        return True
    if rel_parts[0] in _PROTECTED_TOP_DIRS:
        return True
    filename = rel_parts[-1]
    if filename in _PROTECTED_FILES:
        return True
    lower = filename.lower()
    if any(lower.endswith(sfx) for sfx in _PROTECTED_SUFFIXES):
        return True
    return False


def _sync_python_dependencies_if_changed(root: Path, old_req_hash: str) -> bool:
    req_path = root / "requirements.txt"
    new_req_hash = _file_sha256(req_path)
    if not new_req_hash or new_req_hash == old_req_hash:
        return False
    logger.info("requirements.txt changed after GitHub update; syncing Python dependencies...")
    res = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-r", str(req_path), "--quiet"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=300,
        shell=False,
    )
    if res.returncode != 0:
        logger.warning("Dependency sync after update returned code %s: %s", res.returncode, sanitize_log_text(res.stderr or ""))
        return False
    return True


def apply_github_code_update(branch: Optional[str] = None, auto_install_deps: bool = True) -> Dict[str, Any]:
    """
    Pulls the latest application code directly from the configured official GitHub repository.
    - Uses `git pull --ff-only` when running from a git clone.
    - Uses a Zip-Slip-verified official GitHub zipball sync when running from a downloaded ZIP.
    - Strictly preserves all user data (`data/`, `.venv/`, `.env`, SQLite DBs, preferences).
    """
    if getattr(sys, "frozen", False):
        repo = _validate_repo_slug(get_github_repo())
        return {
            "ok": False,
            "mode": "frozen",
            "updated": False,
            "error": "Standalone desktop binaries cannot self-patch source files. Download the latest installer from GitHub Releases.",
            "release_url": f"https://github.com/{repo}/releases/latest",
        }

    if not _CODE_UPDATE_LOCK.acquire(blocking=False):
        return {
            "ok": False,
            "updated": False,
            "error": "An update is already in progress. Please wait a moment.",
        }

    try:
        repo = _validate_repo_slug(get_github_repo())
        root = _get_app_source_root()
        old_req_hash = _file_sha256(root / "requirements.txt")

        # Resolve latest commit metadata first so we validate branch & connectivity cleanly
        status_before = get_code_update_status(branch=branch)
        if status_before.get("error"):
            return {
                "ok": False,
                "mode": status_before.get("mode"),
                "updated": False,
                "error": f"Could not reach GitHub: {status_before['error']}",
            }

        safe_branch = _validate_branch_name(status_before.get("branch") or branch or "main")
        remote_sha = status_before.get("remote_sha_full") or ""
        local_sha_before = status_before.get("local_sha_full") or ""

        if remote_sha and local_sha_before and local_sha_before == remote_sha:
            return {
                "ok": True,
                "mode": status_before.get("mode"),
                "updated": False,
                "already_up_to_date": True,
                "branch": safe_branch,
                "previous_sha": local_sha_before[:7],
                "new_sha": remote_sha[:7],
                "latest_message": status_before.get("remote_message") or "",
                "deps_updated": False,
                "restart_required": False,
                "message": "Already running the latest code from GitHub.",
            }

        # Mode A: Git clone update
        if _has_git_checkout(root):
            fetch_res = _run_git(root, ["fetch", "origin", safe_branch], timeout=60)
            if fetch_res.returncode != 0:
                return {
                    "ok": False,
                    "mode": "git",
                    "updated": False,
                    "error": f"git fetch failed: {sanitize_log_text((fetch_res.stderr or fetch_res.stdout or '').strip()[:300])}",
                }

            pull_res = _run_git(root, ["pull", "--ff-only", "origin", safe_branch], timeout=60)
            if pull_res.returncode != 0:
                err_txt = sanitize_log_text((pull_res.stderr or pull_res.stdout or "").strip()[:350])
                return {
                    "ok": False,
                    "mode": "git",
                    "updated": False,
                    "error": f"Cannot fast-forward cleanly (you may have local uncommitted edits): {err_txt}",
                }

            sha_after_res = _run_git(root, ["rev-parse", "HEAD"])
            new_sha = (sha_after_res.stdout or "").strip() if sha_after_res.returncode == 0 else remote_sha
            updated = bool(new_sha and new_sha != local_sha_before)
            deps_updated = _sync_python_dependencies_if_changed(root, old_req_hash) if (updated and auto_install_deps) else False

            return {
                "ok": True,
                "mode": "git",
                "updated": updated,
                "already_up_to_date": not updated,
                "branch": safe_branch,
                "previous_sha": local_sha_before[:7] if local_sha_before else None,
                "new_sha": new_sha[:7] if new_sha else None,
                "latest_message": status_before.get("remote_message") or "",
                "deps_updated": deps_updated,
                "restart_required": updated,
                "message": (
                    f"Updated to commit {new_sha[:7]} from GitHub ({safe_branch})."
                    if updated
                    else "Already running the latest code from GitHub."
                ),
            }

        # Mode B: Source ZIP installation (no .git folder) — fetch official GitHub zipball securely
        zip_url = f"https://api.github.com/repos/{repo}/zipball/{safe_branch}"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"IndianStockTerminal/{get_version()}",
        }
        resp = requests.get(zip_url, headers=headers, timeout=60, stream=True)
        if resp.status_code != 200:
            return {
                "ok": False,
                "mode": "zip",
                "updated": False,
                "error": f"Failed to download update archive from GitHub (HTTP {resp.status_code}).",
            }

        # Cap archive download size at 100 MB to prevent unbounded memory consumption
        max_bytes = 100 * 1024 * 1024
        buf = io.BytesIO()
        total_read = 0
        for chunk in resp.iter_content(chunk_size=65536):
            if chunk:
                total_read += len(chunk)
                if total_read > max_bytes:
                    return {
                        "ok": False,
                        "mode": "zip",
                        "updated": False,
                        "error": "Update archive exceeded maximum allowed size.",
                    }
                buf.write(chunk)
        buf.seek(0)

        root_resolved = root.resolve()
        root_prefix = str(root_resolved) + os.sep
        files_updated = 0

        with zipfile.ZipFile(buf, "r") as zf:
            members = zf.infolist()
            if not members:
                return {"ok": False, "mode": "zip", "updated": False, "error": "Downloaded archive was empty."}

            for info in members:
                if info.is_dir():
                    continue
                # Skip symlinks inside ZIP archives for safety
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    continue
                raw_parts = Path(info.filename).parts
                if len(raw_parts) < 2:
                    continue
                # Strip GitHub's single top-level wrapper folder (e.g. owner-repo-sha/)
                rel_parts = raw_parts[1:]
                if any(p in ("", ".", "..") or p.startswith("/") or ":" in p for p in rel_parts):
                    continue
                if _is_protected_rel_path(rel_parts):
                    continue

                dest_path = (root_resolved.joinpath(*rel_parts)).resolve()
                if not str(dest_path).startswith(root_prefix):
                    continue

                dest_path.parent.mkdir(parents=True, exist_ok=True)
                data_bytes = zf.read(info)
                # Atomic write per file
                fd, tmp_name = tempfile.mkstemp(prefix=".ist_upd_", suffix=".tmp", dir=str(dest_path.parent))
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(data_bytes)
                    os.replace(tmp_name, dest_path)
                    # Preserve executable bit on .sh scripts on POSIX
                    if dest_path.suffix == ".sh" and os.name != "nt":
                        os.chmod(dest_path, 0o755)
                    files_updated += 1
                except Exception:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
                    raise

        if remote_sha:
            _atomic_write_json(
                app_paths.get_data_dir() / _INSTALLED_COMMIT_FILENAME,
                {
                    "repo": repo,
                    "branch": safe_branch,
                    "sha": remote_sha,
                    "message": status_before.get("remote_message") or "",
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )

        deps_updated = _sync_python_dependencies_if_changed(root, old_req_hash) if auto_install_deps else False
        return {
            "ok": True,
            "mode": "zip",
            "updated": files_updated > 0,
            "already_up_to_date": False,
            "branch": safe_branch,
            "previous_sha": local_sha_before[:7] if local_sha_before else None,
            "new_sha": remote_sha[:7] if remote_sha else None,
            "latest_message": status_before.get("remote_message") or "",
            "files_updated": files_updated,
            "deps_updated": deps_updated,
            "restart_required": files_updated > 0,
            "message": f"Updated {files_updated} files to commit {remote_sha[:7]} from GitHub ({safe_branch}).",
        }
    except ValueError:
        raise
    except Exception as exc:
        logger.warning("GitHub code update failed: %s", exc)
        return {
            "ok": False,
            "updated": False,
            "error": sanitize_log_text(str(exc)),
        }
    finally:
        _CODE_UPDATE_LOCK.release()

