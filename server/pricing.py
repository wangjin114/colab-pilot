"""3-tier dynamic hardware pricing catalog (live observed > remote https > bundled)."""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from typing import Any, Optional

import requests

from settings import (
    PLUGIN_ROOT,
    atomic_write_json,
    collect_preferences,
    load_settings,
    parse_iso_timestamp,
    pricing_cache_path,
    update_settings,
)

logger = logging.getLogger("colab-pilot.pricing")

BUNDLED_PRICING_PATH = PLUGIN_ROOT / "assets" / "pricing_catalog.json"
PRICING_AUTO_REFRESH_TTL_SEC = 12 * 3600
PRICING_RETRY_COOLDOWN_SEC = 10 * 60
SINGLE_SHAPE_ACCELERATORS = frozenset({"G4", "L4", "H100", "V5E1", "V6E1"})

_pricing_lock = threading.Lock()
_pricing_refreshing = False
_pricing_last_attempt_ts: float = 0.0


def load_bundled_pricing() -> dict[str, Any]:
    if BUNDLED_PRICING_PATH.exists():
        try:
            data = json.loads(BUNDLED_PRICING_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("models"), dict):
                return data
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed reading bundled pricing catalog: %s", exc)
    return {"schema_version": 1, "updated_at": None, "usd_per_cu_approx": 0.10, "models": {}}


def get_pricing_url(settings: Optional[dict[str, Any]] = None) -> Optional[str]:
    override = os.environ.get("COLAB_PILOT_PRICING_URL")
    if override is None:
        prefs = collect_preferences(settings)
        saved = str(prefs.get("pricing_url") or "").strip()
        if saved:
            override = saved
    if override is not None:
        cleaned = override.strip()
        if not cleaned or cleaned.lower() in {"off", "none", "false", "0"}:
            return None
        return cleaned
    return None


def fetch_remote_pricing(
    settings: Optional[dict[str, Any]] = None,
    timeout: float = 5.0,
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    url = get_pricing_url(settings)
    if not url:
        return None, None
    try:
        resp = requests.get(
            url,
            headers={"Accept": "application/json", "User-Agent": "colab-pilot-plugin"},
            timeout=timeout,
        )
        if not resp.ok:
            return None, f"HTTP {resp.status_code}"
        data = resp.json()
        if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
            return None, "费率表 JSON 结构无效"
        payload = {
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "source_url": url,
            "catalog": data,
        }
        atomic_write_json(pricing_cache_path(), payload)
        return payload, None
    except (requests.RequestException, ValueError, OSError) as exc:
        return None, str(exc)


def trigger_background_pricing_refresh(settings: Optional[dict[str, Any]] = None) -> None:
    global _pricing_refreshing, _pricing_last_attempt_ts
    if not get_pricing_url(settings):
        return
    now_ts = datetime.now(timezone.utc).timestamp()
    with _pricing_lock:
        if _pricing_refreshing or (now_ts - _pricing_last_attempt_ts) < PRICING_RETRY_COOLDOWN_SEC:
            return
        _pricing_refreshing = True
        _pricing_last_attempt_ts = now_ts

    def _worker() -> None:
        global _pricing_refreshing
        try:
            fetch_remote_pricing(timeout=5.0)
        finally:
            with _pricing_lock:
                _pricing_refreshing = False

    threading.Thread(target=_worker, daemon=True).start()


def load_pricing_catalog(
    force_remote: bool = False,
    settings: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    bundled = load_bundled_pricing()
    cache_file = pricing_cache_path()
    sync_error: Optional[str] = None
    cached_payload: Optional[dict[str, Any]] = None

    if cache_file.exists():
        try:
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance((raw.get("catalog") or {}).get("models"), dict):
                cached_payload = raw
        except (OSError, json.JSONDecodeError):
            cached_payload = None

    if force_remote and get_pricing_url(settings):
        fresh, err = fetch_remote_pricing(settings=settings, timeout=6.0)
        if fresh is not None:
            cached_payload = fresh
        else:
            sync_error = err
    elif get_pricing_url(settings):
        stale = True
        if cached_payload and cached_payload.get("fetched_at"):
            dt = parse_iso_timestamp(str(cached_payload["fetched_at"]))
            if dt is not None:
                stale = (datetime.now(timezone.utc) - dt).total_seconds() >= PRICING_AUTO_REFRESH_TTL_SEC
        if stale:
            trigger_background_pricing_refresh(settings)

    if cached_payload and isinstance(cached_payload.get("catalog"), dict):
        remote_cat = cached_payload["catalog"]
        merged_models = {**bundled.get("models", {}), **remote_cat.get("models", {})}
        catalog = {**bundled, **remote_cat, "models": merged_models}
        return catalog, {
            "source": "remote",
            "catalog_updated_at": remote_cat.get("updated_at") or bundled.get("updated_at"),
            "last_synced_at": cached_payload.get("fetched_at"),
            "usd_per_cu_approx": catalog.get("usd_per_cu_approx", 0.10),
            "sync_error": sync_error,
        }

    return bundled, {
        "source": "bundled",
        "catalog_updated_at": bundled.get("updated_at"),
        "last_synced_at": None,
        "usd_per_cu_approx": bundled.get("usd_per_cu_approx", 0.10),
        "sync_error": sync_error,
    }


def observe_live_rate(
    assignments_data: list[dict[str, Any]],
    rate_hourly: Optional[float],
) -> Optional[dict[str, Any]]:
    if rate_hourly is None or len(assignments_data) != 1:
        return None
    a = assignments_data[0]
    hw = str(a.get("hardware") or "CPU").upper()
    shape = str(a.get("shape") or "Standard")
    if rate_hourly <= 0 and hw != "CPU":
        return None
    new_val = round(float(rate_hourly), 2)
    key = f"{hw}:{shape}"

    def _mutate(s: dict[str, Any]) -> bool:
        observed = dict(s.get("observed_rates") or {})
        prev = observed.get(key) or {}
        if prev.get("rate") == new_val and prev.get("observed_at"):
            return False
        observed[key] = {
            "rate": new_val,
            "hardware": hw,
            "shape": shape,
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }
        s["observed_rates"] = observed
        return True

    updated, changed = update_settings(_mutate)
    return updated if changed else None


def build_merged_catalog(
    catalog: dict[str, Any],
    catalog_source: str,
    settings: dict[str, Any],
    eligible_gpus: list[str],
    ineligible_gpus: list[str],
    eligible_tpus: list[str],
    balance_cu: Optional[float] = None,
) -> tuple[dict[str, dict[str, Any]], int]:
    raw_models = catalog.get("models") or {}
    observed = settings.get("observed_rates") or {}
    merged: dict[str, dict[str, Any]] = {}

    elig_gpu = {g.upper() for g in eligible_gpus}
    inelig_gpu = {g.upper() for g in ineligible_gpus}
    elig_tpu = {t.upper() for t in eligible_tpus}
    has_live = bool(elig_gpu or inelig_gpu or elig_tpu)

    all_keys: list[str] = ["CPU"]
    for k in [*raw_models.keys(), *eligible_gpus, *ineligible_gpus, *eligible_tpus]:
        ku = str(k).upper()
        if ku not in all_keys:
            all_keys.append(ku)

    for key in all_keys:
        base = dict(raw_models.get(key) or {})
        is_tpu = key in elig_tpu or base.get("category") == "tpu" or key.startswith(("V5", "V6"))
        category = "cpu" if key == "CPU" else ("tpu" if is_tpu else "gpu")
        supports_hm = False if key in SINGLE_SHAPE_ACCELERATORS else bool(base.get("supports_high_mem", True))

        rate_std = base.get("rate_standard")
        rate_hm = base.get("rate_high_mem") if supports_hm else None
        rate_std_src = catalog_source if rate_std is not None else "unknown"
        rate_hm_src = catalog_source if (supports_hm and rate_hm is not None) else "unknown"
        obs_at: Optional[str] = None

        obs_std = observed.get(f"{key}:Standard")
        if isinstance(obs_std, dict) and obs_std.get("rate") is not None:
            rate_std = float(obs_std["rate"])
            rate_std_src = "live"
            obs_at = obs_std.get("observed_at")

        obs_hm = observed.get(f"{key}:High-RAM")
        if isinstance(obs_hm, dict) and obs_hm.get("rate") is not None:
            if supports_hm:
                rate_hm = float(obs_hm["rate"])
                rate_hm_src = "live"
            else:
                rate_std = float(obs_hm["rate"])
                rate_std_src = "live"
            obs_at = obs_hm.get("observed_at") or obs_at

        eligible = True if (key == "CPU" or not has_live) else (key in elig_gpu or key in elig_tpu)
        r_std = round(float(rate_std), 2) if rate_std is not None else None
        r_hm = round(float(rate_hm), 2) if rate_hm is not None else None

        merged[key] = {
            "accelerator": key,
            "category": category,
            "vram_gb": float(base.get("vram_gb") or 0.0),
            "vram": base.get("vram") or ("无 GPU" if key == "CPU" else "动态探测"),
            "ram_standard": base.get("ram_standard") or "Standard",
            "ram_high_mem": base.get("ram_high_mem") if supports_hm else None,
            "supports_high_mem": supports_hm,
            "rate_standard": r_std,
            "rate_high_mem": r_hm,
            "rate_standard_source": rate_std_src,
            "rate_high_mem_source": rate_hm_src,
            "rate_observed_at": obs_at,
            "eligible": eligible,
            "est_max_hours": round(balance_cu / r_std, 1) if (balance_cu is not None and r_std and r_std > 0) else None,
            "est_high_mem_hours": round(balance_cu / r_hm, 1) if (balance_cu is not None and r_hm and r_hm > 0) else None,
            "note": base.get("note") or ("新增机型，运行后自动记录实测费率" if not base else ""),
        }

    return merged, len(observed)
