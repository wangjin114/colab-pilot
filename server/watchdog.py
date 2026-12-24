"""Two-stage cross-process idle runtime tracker: Stage 1 UI alert + Stage 2 hard auto-stop watchdog."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Optional

import psutil

from settings import (
    append_watchdog_event,
    clear_all_runtime_activity,
    collect_preferences,
    get_runtime_activities,
    normalize_account_id,
    parse_iso_timestamp,
    record_runtime_activity,
    remove_runtime_activity,
    runtime_activity_key,
    runtime_lock,
)

logger = logging.getLogger("colab-pilot.watchdog")

MAX_BUSY_LOCK_AGE_SEC = 14400.0


def _extract_last_execution_ts(raw: Any) -> Optional[float]:
    """Parse timestamp from SessionState.last_execution (tuple/list or 'label @ iso' string)."""
    if not raw:
        return None
    if isinstance(raw, (tuple, list)):
        for item in reversed(raw):
            if isinstance(item, str):
                dt = parse_iso_timestamp(item)
                if dt is not None:
                    return dt.timestamp()
        return None
    if isinstance(raw, str):
        txt = raw.strip()
        if " @ " in txt:
            _, tail = txt.rsplit(" @ ", 1)
            dt = parse_iso_timestamp(tail)
            if dt is not None:
                return dt.timestamp()
        dt = parse_iso_timestamp(txt)
        if dt is not None:
            return dt.timestamp()
    return None


class IdleWatchdog:
    """Tracks per-(account, endpoint) activity across processes, evaluates alerts, and auto-stops forgotten VMs."""

    def __init__(
        self,
        list_active_across_accounts: Callable[[], list[dict[str, Any]]],
        stop_endpoint: Callable[[str, str], Any],
        poll_seconds: float = 30.0,
        clock: Callable[[], float] = time.time,
        is_remotely_busy: Optional[Callable[[str, str], bool]] = None,
    ) -> None:
        self._list_active = list_active_across_accounts
        self._stop_endpoint = stop_endpoint
        self._poll_seconds = max(1.0, float(poll_seconds))
        self._clock = clock
        self._is_remotely_busy = is_remotely_busy
        self._lock = threading.Lock()
        self._records: dict[tuple[str, str], dict[str, Any]] = {}
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _key(self, endpoint: str, account_id: Optional[str] = None) -> tuple[str, str]:
        return (normalize_account_id(account_id) or "default", str(endpoint or ""))

    def reset(self) -> None:
        with self._lock:
            self._records.clear()
        clear_all_runtime_activity()

    def mark_active(self, endpoint: str, account_id: Optional[str] = None) -> None:
        if not endpoint:
            return
        k = self._key(endpoint, account_id)
        now = self._clock()
        with self._lock:
            rec = self._records.get(k) or {}
            rec["last_active"] = now
            self._records[k] = rec
        record_runtime_activity(endpoint, account_id, now_ts=now)

    def set_busy(self, endpoint: str, busy: bool, account_id: Optional[str] = None) -> None:
        if not endpoint:
            return
        k = self._key(endpoint, account_id)
        now = self._clock()
        with self._lock:
            rec = self._records.get(k) or {}
            rec["last_active"] = now
            rec["busy"] = busy
            self._records[k] = rec
        record_runtime_activity(endpoint, account_id, busy=busy, now_ts=now)

    def remove(self, endpoint: str, account_id: Optional[str] = None) -> None:
        if not endpoint:
            return
        with self._lock:
            self._records.pop(self._key(endpoint, account_id), None)
        remove_runtime_activity(endpoint, account_id)

    def _eval_disk_busy(
        self,
        disk_rec: Optional[dict[str, Any]],
        now: float,
    ) -> bool:
        if not disk_rec or not disk_rec.get("busy"):
            return False
        pid = disk_rec.get("busy_pid")
        updated = disk_rec.get("busy_updated_ts", disk_rec.get("last_active_ts", now))
        return isinstance(pid, int) and psutil.pid_exists(pid) and now - updated < MAX_BUSY_LOCK_AGE_SEC

    def evaluate_alerts(
        self,
        assignments_data: list[dict[str, Any]],
        balance_cu: Optional[float],
        preferences: Optional[dict[str, Any]] = None,
        account_id: Optional[str] = None,
    ) -> dict[str, Any]:
        prefs = preferences or collect_preferences()
        alert_min = int(prefs.get("idle_alert_minutes") or 0)
        stop_min = int(prefs.get("idle_auto_stop_minutes") or 0)
        low_bal = float(prefs.get("low_balance_threshold") or 0.0)
        scope = normalize_account_id(account_id) or "default"
        now = self._clock()

        persisted = get_runtime_activities()
        active_eps = {str(a.get("endpoint") or "") for a in assignments_data if a.get("endpoint")}
        idle_alerts: list[dict[str, Any]] = []
        seed_records: list[tuple[str, str, float]] = []

        with self._lock:
            for (rec_scope, rec_ep) in list(self._records.keys()):
                if rec_scope == scope and rec_ep not in active_eps:
                    self._records.pop((rec_scope, rec_ep), None)

            for a in assignments_data:
                ep = str(a.get("endpoint") or "")
                if not ep:
                    continue
                k = (scope, ep)
                rec = self._records.get(k)
                disk_rec = persisted.get(runtime_activity_key(ep, scope))

                local_busy = bool(rec and rec.get("busy"))
                disk_busy = self._eval_disk_busy(disk_rec, now)
                is_busy = bool(local_busy or disk_busy or a.get("kernel_status") == "busy")

                if is_busy:
                    self._records[k] = {"last_active": now, "busy": local_busy}
                    idle_sec = 0.0
                else:
                    candidates: list[float] = []
                    if rec is not None and rec.get("last_active") is not None:
                        candidates.append(float(rec["last_active"]))
                    if disk_rec is not None and disk_rec.get("last_active_ts") is not None:
                        candidates.append(float(disk_rec["last_active_ts"]))

                    if candidates:
                        last_active = max(candidates)
                        self._records[k] = {"last_active": last_active, "busy": False}
                    else:
                        ex_ts = _extract_last_execution_ts(a.get("last_execution"))
                        last_active = ex_ts if (ex_ts is not None and ex_ts <= now + 300.0) else now
                        self._records[k] = {"last_active": last_active, "busy": False}
                        seed_records.append((ep, scope, last_active))

                    idle_sec = max(0.0, now - last_active)

                idle_mins = round(idle_sec / 60.0, 1)
                is_alert = bool(alert_min > 0 and idle_mins >= alert_min)
                managed = (disk_rec or {}).get("managed") is True
                limit = stop_min if managed else 0
                rem_stop_min = round(max(0.0, limit - idle_mins), 1) if limit else None

                a["idle_minutes"] = idle_mins
                a["is_idle_alert"] = is_alert
                a["kernel_status"] = "busy" if is_busy else (a.get("kernel_status") or "ready")
                a["watchdog"] = {
                    "busy": is_busy,
                    "idle_minutes": idle_mins,
                    "alert_minutes": alert_min,
                    "managed": managed,
                    "auto_stop_enabled": limit > 0,
                    "auto_stop_minutes": limit,
                    "remaining_minutes": rem_stop_min,
                }
                if is_alert:
                    idle_alerts.append(
                        {
                            "endpoint": ep,
                            "name": a.get("name"),
                            "hardware": a.get("hardware") or "CPU",
                            "idle_minutes": idle_mins,
                            "auto_stop_minutes": limit,
                            "rate_hourly": a.get("rate_hourly"),
                        }
                    )

        for ep, aid, ts in seed_records:
            record_runtime_activity(ep, aid, now_ts=ts)

        low_bal_active = bool(
            low_bal > 0 and isinstance(balance_cu, (int, float)) and float(balance_cu) <= low_bal
        )
        return {
            "low_balance": {
                "active": low_bal_active,
                "balance": round(float(balance_cu), 2) if isinstance(balance_cu, (int, float)) else None,
                "threshold": round(low_bal, 2),
            },
            "idle_runtimes": idle_alerts,
            "idle_alert_minutes": alert_min,
            "idle_auto_stop_minutes": stop_min,
        }

    def check_once(self) -> list[dict[str, Any]]:
        prefs = collect_preferences()
        stop_min = int(prefs.get("idle_auto_stop_minutes") or 0)
        if stop_min <= 0:
            return []
        stop_sec = stop_min * 60.0

        try:
            active_items = self._list_active()
        except Exception as exc:
            logger.debug("Watchdog scan skipped: %s", exc)
            return []

        now = self._clock()
        persisted = get_runtime_activities()
        live_keys = {
            self._key(str(it.get("endpoint") or ""), it.get("account_id"))
            for it in active_items
            if it.get("endpoint")
        }
        to_stop: list[tuple[str, str, str, float]] = []
        seed_records: list[tuple[str, str, float]] = []

        with self._lock:
            for k in list(self._records.keys()):
                if k not in live_keys:
                    self._records.pop(k, None)

            for it in active_items:
                ep = str(it.get("endpoint") or "")
                aid = normalize_account_id(it.get("account_id")) or "default"
                if not ep:
                    continue
                k = (aid, ep)
                rec = self._records.get(k)
                disk_rec = persisted.get(runtime_activity_key(ep, aid))

                local_busy = bool(rec and rec.get("busy"))
                disk_busy = self._eval_disk_busy(disk_rec, now)
                is_busy = bool(local_busy or disk_busy or it.get("kernel_status") == "busy")
                if is_busy:
                    self._records[k] = {"last_active": now, "busy": local_busy}
                    continue

                candidates: list[float] = []
                if rec is not None and rec.get("last_active") is not None:
                    candidates.append(float(rec["last_active"]))
                if disk_rec is not None and disk_rec.get("last_active_ts") is not None:
                    candidates.append(float(disk_rec["last_active_ts"]))

                if not candidates:
                    ex_ts = _extract_last_execution_ts(it.get("last_execution"))
                    last_active = ex_ts if (ex_ts is not None and ex_ts <= now + 300.0) else now
                    self._records[k] = {"last_active": last_active, "busy": False}
                    seed_records.append((ep, aid, last_active))
                    if ex_ts is None:
                        continue
                else:
                    last_active = max(candidates)
                    self._records[k] = {"last_active": last_active, "busy": False}

                idle_sec = max(0.0, now - last_active)
                if idle_sec >= stop_sec:
                    to_stop.append((aid, ep, str(it.get("hardware") or "CPU"), idle_sec))

        for ep, aid, ts in seed_records:
            record_runtime_activity(ep, aid, now_ts=ts)

        events: list[dict[str, Any]] = []
        for aid, ep, hw, idle_sec in to_stop:
            if self._is_remotely_busy is not None:
                try:
                    if self._is_remotely_busy(ep, "" if aid == "default" else aid):
                        self.mark_active(ep, aid)
                        logger.info(
                            "Watchdog skipped auto-stop for %s (%s) on %s: remote kernel is busy",
                            hw,
                            ep,
                            aid,
                        )
                        continue
                except Exception as exc:
                    logger.debug("Remote busy probe failed for %s (%s): %s", ep, aid, exc)
                    continue

            try:
                with runtime_lock(ep):
                    # A job or another watchdog may have won the race during the probe.
                    latest = get_runtime_activities().get(runtime_activity_key(ep, aid))
                    if not latest or self._eval_disk_busy(latest, now):
                        continue
                    if now - latest["last_active_ts"] < stop_sec:
                        continue
                    self._stop_endpoint(ep, "" if aid == "default" else aid)
                    self.remove(ep, aid)
                ev = {
                    "action": "auto_stop",
                    "account_id": aid,
                    "endpoint": ep,
                    "hardware": hw,
                    "idle_minutes": round(idle_sec / 60.0, 1),
                    "threshold_minutes": stop_min,
                    "ok": True,
                }
                append_watchdog_event(ev)
                events.append(ev)
                logger.info(
                    "Watchdog auto-stopped %s (%s) on %s after %.1f min",
                    hw,
                    ep,
                    aid,
                    idle_sec / 60.0,
                )
            except BlockingIOError:
                continue
            except Exception as exc:
                ev = {
                    "action": "auto_stop_failed",
                    "account_id": aid,
                    "endpoint": ep,
                    "hardware": hw,
                    "idle_minutes": round(idle_sec / 60.0, 1),
                    "error": str(exc),
                    "ok": False,
                }
                append_watchdog_event(ev)
                events.append(ev)
        return events

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, name="colab-pilot-watchdog", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _loop(self) -> None:
        while not self._stop_event.wait(self._poll_seconds):
            try:
                self.check_once()
            except Exception as exc:
                logger.debug("Watchdog loop error: %s", exc)
