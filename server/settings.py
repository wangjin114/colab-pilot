"""Thread-safe atomic settings, multi-account metadata, guardrails, and caches for ColabPilot."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar
from urllib.parse import urlparse

SERVER_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SERVER_DIR.parent
DEFAULT_DATA_DIR = Path.home() / ".gemini" / "antigravity" / "plugin_data" / "colab-pilot"

_env_data_dir = os.environ.get("COLAB_PILOT_DATA_DIR", "").strip()
_data_dir: Path = Path(_env_data_dir) if _env_data_dir else DEFAULT_DATA_DIR
_lock = threading.RLock()
T = TypeVar("T")

ALLOWED_POLL_INTERVALS = (0, 15, 30, 60)
ALLOWED_ACCELERATORS = ("CPU", "T4", "L4", "A100", "G4", "H100", "V5E1", "V6E1")
MAX_ACCOUNT_LABEL_LEN = 32

DEFAULT_PREFERENCES: dict[str, Any] = {
    "poll_interval_seconds": 15,
    "default_accelerator": "T4",
    "local_vram_margin_gb": 1.2,
    "max_local_minutes": 15,
    "auto_approve_max_minutes": 20,
    "auto_approve_max_cu": 1.5,
    "require_confirm_tiers": ["A100", "G4", "H100", "V5E1", "V6E1"],
    "idle_alert_minutes": 10,
    "idle_auto_stop_minutes": 20,
    "low_balance_threshold": 20.0,
    "console_history_limit": 15,
    "auto_check_updates": True,
    "pricing_url": "",
    "local_python_path": "",
    "auto_failover_gpu": True,
}


def set_data_dir(path: Path | str) -> Path:
    global _data_dir
    with _lock:
        _data_dir = Path(path)
        _data_dir.mkdir(parents=True, exist_ok=True)
        return _data_dir


def get_data_dir() -> Path:
    with _lock:
        _data_dir.mkdir(parents=True, exist_ok=True)
        return _data_dir


def settings_path() -> Path:
    return get_data_dir() / "settings.json"


def pricing_cache_path() -> Path:
    return get_data_dir() / "pricing_cache.json"


def update_cache_path() -> Path:
    return get_data_dir() / "update_cache.json"


def account_sessions_path(account_id: Optional[str] = None) -> Path:
    aid = normalize_account_id(account_id) or "default"
    digest = hashlib.sha1(aid.encode("utf-8")).hexdigest()[:10]
    return get_data_dir() / "sessions" / f"sessions_{digest}.json"


def sync_manifest_path(account_id: Optional[str], endpoint: str, remote_dir: str) -> Path:
    aid = normalize_account_id(account_id) or "default"
    raw_key = f"{aid}::{endpoint.strip()}::{remote_dir.strip()}"
    digest = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:16]
    return get_data_dir() / "sync_manifests" / f"manifest_{digest}.json"


def normalize_account_id(raw: Optional[str]) -> str:
    return (raw or "").strip().lower()


def parse_iso_timestamp(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    txt = str(raw).strip()
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(txt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def validate_pricing_url(raw: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    cleaned = (raw or "").strip()
    if not cleaned:
        return "", None
    if cleaned.lower() in {"off", "none", "false", "0"}:
        return "off", None
    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.netloc:
        return None, "远端费率源需留空、填写 off，或以 https:// 开头"
    return cleaned, None


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _default_account_bucket(email: str = "", label: str = "") -> dict[str, Any]:
    return {
        "email": email,
        "label": (label or "").strip()[:MAX_ACCOUNT_LABEL_LEN],
        "added_at": datetime.now(timezone.utc).isoformat(),
        "billing_day": None,
        "billing_day_source": None,
        "monthly_grant_units": 100,
        "grant_batches": [],
        "last_seen_balance": None,
        "last_grant_detected_at": None,
        "last_grant_delta": None,
        "active_session": None,
        "runtime_specs_cache": {},
    }


def _default_settings() -> dict[str, Any]:
    return {
        "preferences": dict(DEFAULT_PREFERENCES),
        "accounts": {},
        "active_account": None,
        "legacy_account_migrated": False,
        "observed_rates": {},
        "console_history": [],
        "watchdog_events": [],
        "runtime_activity": {},
        "dismissed_update_version": None,
    }


def load_settings() -> dict[str, Any]:
    with _lock:
        path = settings_path()
        base = _default_settings()
        if not path.exists():
            return base
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return base
        if not isinstance(raw, dict):
            return base
        merged = {**base, **raw}
        merged["preferences"] = {**DEFAULT_PREFERENCES, **(raw.get("preferences") or {})}
        if not isinstance(merged.get("accounts"), dict):
            merged["accounts"] = {}
        if not isinstance(merged.get("runtime_activity"), dict):
            merged["runtime_activity"] = {}
        return merged


def save_settings(data: dict[str, Any]) -> None:
    with _lock:
        atomic_write_json(settings_path(), data)


_held = threading.local()


@contextmanager
def _file_lock(name: str, *, wait: bool):
    # Closing the handle releases the OS lock even if the process exits mid-job.
    path = get_data_dir() / (name + ".lock")
    held = getattr(_held, "paths", set())
    if path in held:
        yield
        return
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except OSError as exc:
            raise BlockingIOError("共享状态正被其他任务使用，请稍后重试") from exc
        _held.paths = held | {path}
        try:
            yield
        finally:
            _held.paths = held


def runtime_lock(endpoint: str):
    return _file_lock(hashlib.sha256(endpoint.encode()).hexdigest(), wait=False)


def update_settings(mutator: Callable[[dict[str, Any]], T]) -> tuple[dict[str, Any], T]:
    with _lock, _file_lock("settings", wait=True):
        current = load_settings()
        res = mutator(current)
        save_settings(current)
        return current, res


def collect_preferences(settings: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    src = settings if settings is not None else load_settings()
    return {**DEFAULT_PREFERENCES, **(src.get("preferences") or {})}


def ensure_account_entry(
    settings: dict[str, Any],
    account_id: str,
    email: str = "",
    label: str = "",
) -> dict[str, Any]:
    aid = normalize_account_id(account_id)
    accounts = settings.setdefault("accounts", {})
    bucket = accounts.get(aid)
    if not isinstance(bucket, dict):
        bucket = _default_account_bucket(email=email or aid, label=label)
        accounts[aid] = bucket
    else:
        for k, v in _default_account_bucket(email=email or aid).items():
            bucket.setdefault(k, v)
        if email:
            bucket["email"] = email
        if label:
            bucket["label"] = label.strip()[:MAX_ACCOUNT_LABEL_LEN]
    return bucket


def get_active_account_id(settings: Optional[dict[str, Any]] = None) -> Optional[str]:
    src = settings if settings is not None else load_settings()
    accounts = src.get("accounts") or {}
    if not isinstance(accounts, dict) or not accounts:
        return None
    active = normalize_account_id(src.get("active_account"))
    if active and active in accounts:
        return active
    return next(iter(accounts.keys()))


def resolve_account_id(
    settings: dict[str, Any],
    query: str = "",
    strict: bool = False,
) -> Optional[str]:
    accounts = settings.get("accounts") or {}
    if not isinstance(accounts, dict) or not accounts:
        if strict and (query or "").strip():
            raise ValueError(f"未找到已连接的账号：{query}")
        return None
    q = (query or "").strip()
    if not q:
        return get_active_account_id(settings)
    qn = q.lower()
    if qn in accounts:
        return qn
    for aid, info in accounts.items():
        if not isinstance(info, dict):
            continue
        if str(info.get("email") or "").strip().lower() == qn:
            return aid
        if str(info.get("label") or "").strip().lower() == qn:
            return aid
    prefix_matches = [
        aid
        for aid, info in accounts.items()
        if aid.startswith(qn)
        or str((info or {}).get("label") or "").lower().startswith(qn)
    ]
    if len(prefix_matches) == 1:
        return prefix_matches[0]
    if strict:
        raise ValueError(f"未找到匹配的 Google 账号：{query}")
    return get_active_account_id(settings)


def get_account_bucket(
    settings: dict[str, Any], account_id: Optional[str] = None
) -> dict[str, Any]:
    aid = normalize_account_id(account_id) or get_active_account_id(settings)
    accounts = settings.get("accounts") or {}
    if aid and isinstance(accounts.get(aid), dict):
        return {**_default_account_bucket(email=aid), **accounts[aid]}
    return _default_account_bucket()


def get_mutable_account_bucket(
    settings: dict[str, Any], account_id: Optional[str] = None
) -> dict[str, Any]:
    aid = normalize_account_id(account_id) or get_active_account_id(settings) or "default"
    return ensure_account_entry(settings, aid)


def list_registered_accounts(settings: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    src = settings if settings is not None else load_settings()
    active = get_active_account_id(src)
    out: list[dict[str, Any]] = []
    for aid, info in (src.get("accounts") or {}).items():
        if not isinstance(info, dict):
            continue
        out.append(
            {
                "account_id": aid,
                "email": info.get("email") or aid,
                "label": info.get("label") or "",
                "is_active": aid == active,
                "billing_day": info.get("billing_day"),
                "monthly_grant_units": info.get("monthly_grant_units") or 100,
                "last_seen_balance": info.get("last_seen_balance"),
                "added_at": info.get("added_at"),
            }
        )
    return out


def append_console_history(entry: dict[str, Any]) -> None:
    def _mutate(s: dict[str, Any]) -> None:
        limit = int(collect_preferences(s).get("console_history_limit", 15))
        hist = list(s.get("console_history") or [])
        hist.insert(
            0,
            {
                "id": uuid.uuid4().hex[:8],
                "timestamp": datetime.now(timezone.utc).isoformat(),
                **entry,
            },
        )
        s["console_history"] = hist[: max(1, min(50, limit))]

    update_settings(_mutate)


def append_watchdog_event(event: dict[str, Any]) -> None:
    def _mutate(s: dict[str, Any]) -> None:
        events = list(s.get("watchdog_events") or [])
        events.insert(
            0,
            {
                "id": uuid.uuid4().hex[:8],
                "timestamp": datetime.now(timezone.utc).isoformat(),
                **event,
            },
        )
        s["watchdog_events"] = events[:40]

    update_settings(_mutate)


def runtime_activity_key(endpoint: str, account_id: Optional[str] = None) -> str:
    aid = normalize_account_id(account_id) or "default"
    return f"{aid}::{str(endpoint or '').strip()}"


def record_runtime_activity(
    endpoint: str,
    account_id: Optional[str] = None,
    *,
    managed: Optional[bool] = None,
    busy: Optional[bool] = None,
    label: Optional[str] = None,
    now_ts: Optional[float] = None,
    pid: Optional[int] = None,
) -> dict[str, Any]:
    """Persist cross-process runtime activity and busy PID locks for the watchdog."""
    ep = str(endpoint or "").strip()
    if not ep:
        return {}
    aid = normalize_account_id(account_id) or "default"
    key = runtime_activity_key(ep, aid)
    ts = float(now_ts) if now_ts is not None else time.time()
    eff_pid = int(pid) if pid is not None else os.getpid()

    def _mutate(s: dict[str, Any]) -> dict[str, Any]:
        act = dict(s.get("runtime_activity") or {})
        rec = dict(act.get(key) or {"account_id": aid, "endpoint": ep})
        rec["account_id"] = aid
        rec["endpoint"] = ep
        rec["last_active_ts"] = max(ts, rec.get("last_active_ts", ts))
        if managed is not None:
            rec["managed"] = managed
        if busy is True:
            rec["busy"] = True
            rec["busy_pid"] = eff_pid
            rec["busy_updated_ts"] = ts
            if label is not None:
                rec["label"] = label
        elif busy is False:
            rec["busy"] = False
            rec["busy_pid"] = None
            rec["busy_updated_ts"] = ts
            if label is not None:
                rec["label"] = label
        elif label is not None:
            rec["label"] = label
        act[key] = rec
        s["runtime_activity"] = act
        return rec

    _, saved = update_settings(_mutate)
    return saved


def remove_runtime_activity(endpoint: str, account_id: Optional[str] = None) -> None:
    ep = str(endpoint or "").strip()
    if not ep:
        return
    key = runtime_activity_key(ep, account_id)

    def _mutate(s: dict[str, Any]) -> None:
        act = dict(s.get("runtime_activity") or {})
        if key in act:
            act.pop(key, None)
            s["runtime_activity"] = act

    update_settings(_mutate)


def clear_all_runtime_activity() -> None:
    def _mutate(s: dict[str, Any]) -> None:
        s["runtime_activity"] = {}

    update_settings(_mutate)


def get_runtime_activities(settings: Optional[dict[str, Any]] = None) -> dict[str, dict[str, Any]]:
    src = settings if settings is not None else load_settings()
    raw = src.get("runtime_activity")
    if not isinstance(raw, dict):
        return {}
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}
