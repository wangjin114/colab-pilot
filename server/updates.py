"""Release update checker with 12h TTL cache."""

from __future__ import annotations

import json
import logging
import os
import platform
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import requests

from settings import (
    PLUGIN_ROOT,
    atomic_write_json,
    collect_preferences,
    load_settings,
    parse_iso_timestamp,
    update_cache_path,
)

logger = logging.getLogger("colab-pilot.updates")

PLUGIN_MANIFEST_PATH = PLUGIN_ROOT / "plugin.json"
UPDATE_CHECK_TTL_SEC = 12 * 3600
_update_lock = threading.Lock()
_checking = False


def get_plugin_version(manifest_path: Optional[Path] = None) -> str:
    path = manifest_path or PLUGIN_MANIFEST_PATH
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            ver = str(data.get("version") or "").strip().lstrip("vV")
            if ver:
                return ver
    except (OSError, json.JSONDecodeError):
        pass
    return "1.0.0"


RUNNING_VERSION: str = get_plugin_version()


def parse_semver(ver: Optional[str]) -> tuple[int, ...]:
    if not ver:
        return (0, 0, 0)
    cleaned = str(ver).strip().lstrip("vV").split("-", 1)[0].split("+", 1)[0]
    parts: list[int] = []
    for seg in cleaned.split("."):
        digits = "".join(ch for ch in seg if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def get_repo_url() -> str:
    try:
        if PLUGIN_MANIFEST_PATH.exists():
            data = json.loads(PLUGIN_MANIFEST_PATH.read_text(encoding="utf-8"))
            repo = str(data.get("repository") or data.get("homepage") or "").strip()
            if repo:
                return repo.rstrip("/")
    except (OSError, json.JSONDecodeError):
        pass
    return "https://github.com/local/colab-pilot"


def is_repo_configured(repo_url: Optional[str] = None) -> bool:
    url = (repo_url if repo_url is not None else get_repo_url()).strip()
    if not url:
        return False
    return "github.com/" in url and "github.com/local/" not in url


def fetch_latest_update(timeout: float = 5.0) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    repo_url = get_repo_url()
    if not is_repo_configured(repo_url):
        return None, None
    slug = repo_url.split("github.com/", 1)[1].strip("/")
    api_url = f"https://api.github.com/repos/{slug}/releases/latest"
    try:
        resp = requests.get(
            api_url,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "colab-pilot-plugin"},
            timeout=timeout,
        )
        if not resp.ok:
            return None, f"HTTP {resp.status_code}"
        data = resp.json()
        tag = str(data.get("tag_name") or "").strip().lstrip("vV")
        if not tag:
            return None, "未找到远程 Release 标签"
        payload = {
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "latest_version": tag,
            "release_url": str(data.get("html_url") or repo_url),
            "release_title": str(data.get("name") or f"ColabPilot v{tag}"),
            "source": "github_release",
        }
        atomic_write_json(update_cache_path(), payload)
        return payload, None
    except (requests.RequestException, ValueError, OSError) as exc:
        return None, str(exc)


def collect_update_info(settings: dict[str, Any], force_check: bool = False) -> dict[str, Any]:
    disk_ver = get_plugin_version()
    running_ver = RUNNING_VERSION
    needs_restart = disk_ver != running_ver
    prefs = collect_preferences(settings)
    dismissed_ver = str(settings.get("dismissed_update_version") or "").strip().lstrip("vV") or None

    cached: Optional[dict[str, Any]] = None
    cache_file = update_cache_path()
    if cache_file.exists():
        try:
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("latest_version"):
                cached = raw
        except (OSError, json.JSONDecodeError):
            cached = None

    err: Optional[str] = None
    if force_check:
        fresh, err = fetch_latest_update(timeout=6.0)
        if fresh is not None:
            cached = fresh
    elif prefs.get("auto_check_updates", True):
        stale = True
        if cached and cached.get("checked_at"):
            dt = parse_iso_timestamp(str(cached["checked_at"]))
            if dt is not None:
                stale = (datetime.now(timezone.utc) - dt).total_seconds() >= UPDATE_CHECK_TTL_SEC
        if stale:
            global _checking
            with _update_lock:
                if not _checking:
                    _checking = True

                    def _bg() -> None:
                        global _checking
                        try:
                            fetch_latest_update(timeout=5.0)
                        finally:
                            with _update_lock:
                                _checking = False

                    threading.Thread(target=_bg, daemon=True).start()

    latest_ver = str(cached.get("latest_version")).strip().lstrip("vV") if cached else None
    has_update = bool(latest_ver and parse_semver(latest_ver) > parse_semver(disk_ver))
    dismissed = bool(has_update and dismissed_ver and parse_semver(dismissed_ver) >= parse_semver(latest_ver))
    repo_url = get_repo_url()
    configured = is_repo_configured(repo_url)

    return {
        "current_version": disk_ver,
        "running_version": running_ver,
        "needs_restart": needs_restart,
        "latest_version": latest_ver,
        "has_update": has_update,
        "dismissed": dismissed,
        "release_url": (cached or {}).get("release_url") or repo_url,
        "release_title": (cached or {}).get("release_title"),
        "checked_at": (cached or {}).get("checked_at"),
        "repo_url": repo_url,
        "configured": configured,
        "error": err,
    }


def send_os_update_notification(current_ver: str, latest_ver: str) -> bool:
    """Show a single non-blocking native OS notification (Windows / macOS / Linux)."""
    if os.environ.get("COLAB_PILOT_NO_OS_NOTIFY") == "1":
        return False

    title = f"ColabPilot 发现新版本 v{latest_ver}"
    body = (
        f"当前 v{current_ver} -> 最新 v{latest_ver}。"
        "更新后重启宿主即可生效。"
    )
    sys_name = platform.system()
    try:
        if sys_name == "Windows":
            safe_title = title.replace("'", "''")
            safe_body = body.replace("'", "''")
            ps_script = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$n = New-Object System.Windows.Forms.NotifyIcon; "
                "$n.Icon = [System.Drawing.SystemIcons]::Information; "
                f"$n.BalloonTipTitle = '{safe_title}'; "
                f"$n.BalloonTipText = '{safe_body}'; "
                "$n.Visible = $true; "
                "$n.ShowBalloonTip(8000); "
                "Start-Sleep -Milliseconds 8500; "
                "$n.Dispose()"
            )
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-WindowStyle",
                    "Hidden",
                    "-Command",
                    ps_script,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags,
            )
            return True
        if sys_name == "Darwin":
            esc_title = title.replace("\\", "\\\\").replace('"', '\\"')
            esc_body = body.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.Popen(
                [
                    "osascript",
                    "-e",
                    f'display notification "{esc_body}" with title "{esc_title}"',
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        if sys_name == "Linux":
            subprocess.Popen(
                ["notify-send", title, body],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
    except Exception as exc:
        logger.debug("OS update notification skipped: %s", exc)
    return False


def check_and_notify_on_startup() -> None:
    """Run once on MCP server boot: silently check & notify once if a newer release exists."""
    if os.environ.get("COLAB_PILOT_NO_OS_NOTIFY") == "1":
        return

    def _worker() -> None:
        try:
            settings = load_settings()
            prefs = collect_preferences(settings)
            if not bool(prefs.get("auto_check_updates", True)):
                return
            info = collect_update_info(settings, force_check=False)
            if not info.get("latest_version"):
                info = collect_update_info(settings, force_check=True)
            if info.get("has_update") and not info.get("dismissed") and info.get("latest_version"):
                send_os_update_notification(
                    str(info.get("current_version") or RUNNING_VERSION),
                    str(info["latest_version"]),
                )
        except Exception as exc:
            logger.debug("Startup update check skipped: %s", exc)

    threading.Thread(target=_worker, daemon=True).start()
