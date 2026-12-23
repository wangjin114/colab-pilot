"""Monthly same-day CU grant countdown and 90-day FIFO rolling expiry tracking."""

from __future__ import annotations

import calendar
import logging
from datetime import date, timedelta
from typing import Any, Optional

from settings import get_account_bucket, get_mutable_account_bucket, load_settings, update_settings

logger = logging.getLogger("colab-pilot.renewal")

CU_EXPIRY_DAYS = 90
GRANT_DETECT_THRESHOLD_CU = 50.0


def compute_renewal_info(
    account_bucket: dict[str, Any], today: Optional[date] = None
) -> dict[str, Any]:
    billing_day = account_bucket.get("billing_day")
    monthly_grant = int(account_bucket.get("monthly_grant_units") or 100)
    source = account_bucket.get("billing_day_source")
    last_grant_at = account_bucket.get("last_grant_detected_at")
    last_grant_delta = account_bucket.get("last_grant_delta")

    if not isinstance(billing_day, int) or billing_day < 1 or billing_day > 31:
        return {
            "billing_day": None,
            "billing_day_source": None,
            "monthly_grant_units": monthly_grant,
            "next_renewal_date": None,
            "days_until_renewal": None,
            "last_grant_detected_at": last_grant_at,
            "last_grant_delta": last_grant_delta,
        }

    ref_today = today or date.today()
    y, m = ref_today.year, ref_today.month
    last_day = calendar.monthrange(y, m)[1]
    cand = date(y, m, min(billing_day, last_day))
    if cand <= ref_today:
        if m == 12:
            y, m = y + 1, 1
        else:
            m += 1
        cand = date(y, m, min(billing_day, calendar.monthrange(y, m)[1]))
    return {
        "billing_day": billing_day,
        "billing_day_source": source or "manual",
        "monthly_grant_units": monthly_grant,
        "next_renewal_date": cand.isoformat(),
        "days_until_renewal": (cand - ref_today).days,
        "last_grant_detected_at": last_grant_at,
        "last_grant_delta": last_grant_delta,
    }


def recent_monthly_grant_dates(billing_day: int, today: date) -> list[date]:
    dates: list[date] = []
    y, m = today.year, today.month
    for _ in range(5):
        cand = date(y, m, min(billing_day, calendar.monthrange(y, m)[1]))
        if cand <= today and (cand + timedelta(days=CU_EXPIRY_DAYS)) >= today:
            dates.append(cand)
        if m == 1:
            y, m = y - 1, 12
        else:
            m -= 1
    dates.sort(reverse=True)
    return dates


def compute_expiring_info(
    account_bucket: dict[str, Any],
    current_balance: Optional[float],
    today: Optional[date] = None,
) -> Optional[dict[str, Any]]:
    """Estimate soonest-expiring CU batch using Google Colab's 90-day FIFO rule."""
    if current_balance is None or current_balance <= 0.01:
        return None

    ref_today = today or date.today()
    monthly_grant = int(account_bucket.get("monthly_grant_units") or 100)
    billing_day = account_bucket.get("billing_day")

    recorded: list[dict[str, Any]] = []
    for raw in account_bucket.get("grant_batches") or []:
        try:
            g_date = date.fromisoformat(str(raw.get("date")))
            amt = float(raw.get("amount", 0.0))
            if amt <= 0:
                continue
            exp_raw = raw.get("expires_at")
            exp_date = date.fromisoformat(str(exp_raw)) if exp_raw else (g_date + timedelta(days=CU_EXPIRY_DAYS))
            if exp_date >= ref_today:
                recorded.append(
                    {
                        "granted_at": g_date,
                        "expires_at": exp_date,
                        "amount": amt,
                        "source": raw.get("source") or "recorded",
                    }
                )
        except (TypeError, ValueError):
            continue

    recorded.sort(key=lambda b: b["granted_at"], reverse=True)
    recorded_total = sum(b["amount"] for b in recorded)

    batches: list[dict[str, Any]] = []
    overall_source = "estimated"

    if recorded and recorded_total >= current_balance * 0.99:
        batches = recorded
        overall_source = "recorded"
    elif isinstance(billing_day, int) and 1 <= billing_day <= 31:
        batches = list(recorded)
        for g_date in recent_monthly_grant_dates(billing_day, ref_today):
            if any(abs((b["granted_at"] - g_date).days) <= 2 for b in batches):
                continue
            batches.append(
                {
                    "granted_at": g_date,
                    "expires_at": g_date + timedelta(days=CU_EXPIRY_DAYS),
                    "amount": float(monthly_grant),
                    "source": "estimated",
                }
            )
        batches.sort(key=lambda b: b["granted_at"], reverse=True)
        overall_source = "estimated"
    elif recorded:
        batches = recorded
        overall_source = "recorded"
    else:
        return None

    if not batches:
        return None

    rem = float(current_balance)
    allocated: list[dict[str, Any]] = []
    for b in batches:
        if rem <= 0.005:
            break
        take = min(rem, float(b["amount"]))
        allocated.append({**b, "remaining": take})
        rem -= take

    if rem > 0.01 and allocated:
        allocated[-1]["remaining"] += rem

    allocated.sort(key=lambda b: b["expires_at"])
    soonest = allocated[0]
    days_left = max(0, (soonest["expires_at"] - ref_today).days)

    return {
        "units": round(soonest["remaining"], 2),
        "granted_at": soonest["granted_at"].isoformat(),
        "expires_at": soonest["expires_at"].isoformat(),
        "days_until_expiry": days_left,
        "expiry_window_days": CU_EXPIRY_DAYS,
        "source": overall_source,
        "batches": [
            {
                "granted_at": b["granted_at"].isoformat(),
                "expires_at": b["expires_at"].isoformat(),
                "days_until_expiry": max(0, (b["expires_at"] - ref_today).days),
                "remaining_units": round(b["remaining"], 2),
                "source": b["source"],
            }
            for b in allocated
        ],
    }


def update_balance_tracking(
    current_balance: float,
    account_id: Optional[str] = None,
    today: Optional[date] = None,
) -> tuple[dict[str, Any], Optional[str]]:
    """Persist balance changes and auto-detect monthly CU grant arrivals."""
    ref_today = today or date.today()

    def _mutate(settings: dict[str, Any]) -> Optional[str]:
        bucket = get_mutable_account_bucket(settings, account_id)
        prev_balance = bucket.get("last_seen_balance")
        notice: Optional[str] = None

        if isinstance(prev_balance, (int, float)):
            delta = round(current_balance - float(prev_balance), 2)
            if delta >= GRANT_DETECT_THRESHOLD_CU:
                bucket["billing_day"] = ref_today.day
                bucket["billing_day_source"] = "auto"
                bucket["last_grant_detected_at"] = ref_today.isoformat()
                bucket["last_grant_delta"] = delta

                batches = list(bucket.get("grant_batches") or [])
                exp_date = ref_today + timedelta(days=CU_EXPIRY_DAYS)
                batches.append(
                    {
                        "date": ref_today.isoformat(),
                        "amount": delta,
                        "expires_at": exp_date.isoformat(),
                        "source": "auto",
                    }
                )
                cutoff = ref_today - timedelta(days=CU_EXPIRY_DAYS + 30)
                kept = []
                for item in batches:
                    try:
                        if date.fromisoformat(str(item.get("date"))) >= cutoff:
                            kept.append(item)
                    except (TypeError, ValueError):
                        continue
                bucket["grant_batches"] = kept
                notice = f"检测到算力到账 (+{delta:.2f} CU)，已自动记录每月发放日为 {ref_today.day} 日（{exp_date.isoformat()} 过期）"

        if prev_balance is None or abs(current_balance - float(prev_balance)) >= 0.01:
            bucket["last_seen_balance"] = round(current_balance, 2)
        return notice

    try:
        return update_settings(_mutate)
    except OSError:
        return load_settings(), None


def set_account_billing(
    day_of_month: int,
    monthly_grant_units: int = 0,
    account_id: Optional[str] = None,
) -> dict[str, Any]:
    if day_of_month < 0 or day_of_month > 31:
        raise ValueError("发放日必须在 1~31 之间，或传 0 清空转为自动检测")

    def _mutate(s: dict[str, Any]) -> None:
        bucket = get_mutable_account_bucket(s, account_id)
        if day_of_month == 0:
            bucket["billing_day"] = None
            bucket["billing_day_source"] = None
        else:
            bucket["billing_day"] = int(day_of_month)
            bucket["billing_day_source"] = "manual"
        if monthly_grant_units and monthly_grant_units > 0:
            bucket["monthly_grant_units"] = max(1, min(100000, int(monthly_grant_units)))

    updated, _ = update_settings(_mutate)
    bucket = get_account_bucket(updated, account_id)
    return compute_renewal_info(bucket)
