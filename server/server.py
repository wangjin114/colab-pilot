"""ColabPilot MCP Server — Hybrid Local RTX + Multi-Account Google Colab Pro Workbench."""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from mcp import types
from mcp.server.mcpserver import Context, MCPServer

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from auth import (  # noqa: E402
    begin_oauth_flow,
    complete_oauth_flow,
    create_colab_client,
    fetch_raw_ccu_info,
    get_user_email,
    load_credentials_for_account,
    open_state_store,
    rename_account,
    sign_out,
    switch_account,
)
from colab_client import BudgetGateError, ColabManager, _is_capacity_or_429_error, hardware_label  # noqa: E402
from connect import CLIENTS, setup_commands  # noqa: E402
from console_jobs import ConsoleJob, ConsoleJobManager  # noqa: E402
from executor import CloudExecutor  # noqa: E402
from local_gpu import (  # noqa: E402
    execute_local_notebook,
    execute_local_python,
    execute_local_shell,
    probe_local_gpu,
    restart_local_kernel as _restart_local_kernel,
)
from pricing import build_merged_catalog, load_pricing_catalog, observe_live_rate  # noqa: E402
from renewal import (  # noqa: E402
    compute_expiring_info,
    compute_renewal_info,
    set_account_billing,
    update_balance_tracking,
)
from router import CLOUD_GPU_ORDER, check_budget_gate, recommend_compute_target  # noqa: E402
from settings import (  # noqa: E402
    ALLOWED_ACCELERATORS,
    ALLOWED_POLL_INTERVALS,
    PLUGIN_ROOT,
    append_console_history,
    collect_preferences,
    get_account_bucket,
    get_active_account_id,
    get_runtime_activities,
    remove_runtime_activity,
    runtime_activity_key,
    list_registered_accounts,
    load_settings,
    pricing_cache_path,
    resolve_account_id,
    set_data_dir,
    update_settings,
    validate_pricing_url,
)
from sync import CloudFileSync  # noqa: E402
from updates import check_and_notify_on_startup, collect_update_info, get_plugin_version  # noqa: E402
from watchdog import IdleWatchdog  # noqa: E402
from web_bridge import LocalWebBridge  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s [colab-pilot] %(levelname)s %(message)s",
)
logger = logging.getLogger("colab-pilot")

APP_URI = "ui://colab-pilot/dashboard.html"
DEFAULT_HTML_PATH = PLUGIN_ROOT / "ui" / "dist" / "dashboard.html"

PANE_META = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "ColabPilot · 云算领航"},
            {"type": "global", "title": "ColabPilot · 云算领航"},
        ]
    },
}
MODEL_AND_APP_META = {"ui": {"visibility": ["model", "app"]}}
APP_ONLY_META = {"ui": {"visibility": ["app"]}}

mcp = MCPServer("colab-pilot")
CLI_CLIENT = ""


async def _report_progress(
    ctx: Optional[Context],
    progress: float,
    total: Optional[float] = None,
    message: Optional[str] = None,
) -> None:
    if ctx is None:
        return
    try:
        await ctx.report_progress(progress=progress, total=total, message=message)
    except Exception as exc:
        logger.debug("Progress notification skipped: %s", exc)

OTHER_ACCOUNTS_CACHE_TTL_SEC = 45.0
_accounts_cache_lock = threading.Lock()
_accounts_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _invalidate_accounts_cache(account_id: Optional[str] = None) -> None:
    with _accounts_cache_lock:
        if account_id:
            _accounts_cache.pop(account_id.lower(), None)
        else:
            _accounts_cache.clear()


def _prune_stale_account_activities(
    activities: dict[str, Any],
    account_id: str,
    live_endpoints: set[str],
) -> None:
    norm_aid = (account_id or "").strip().lower() or "default"
    for rec in activities.values():
        if not isinstance(rec, dict):
            continue
        if (str(rec.get("account_id") or "").strip().lower() or "default") != norm_aid:
            continue
        ep = str(rec.get("endpoint") or "").strip()
        if ep and ep not in live_endpoints:
            remove_runtime_activity(ep, norm_aid)


def _watchdog_list_active_across_accounts() -> list[dict[str, Any]]:
    settings = load_settings()
    activities = get_runtime_activities(settings)
    registered = list_registered_accounts(settings)
    if not registered:
        creds, _, aid = load_credentials_for_account("")
        if creds is None:
            return []
        eff_aid = aid or "default"
        _, client = create_colab_client(creds)
        by_ep = {s.endpoint: s for s in open_state_store(eff_aid).list().values()}
        assignments = client.list_assignments()
        _prune_stale_account_activities(activities, eff_aid, {a.endpoint for a in assignments})
        return [
            {
                "account_id": eff_aid,
                "endpoint": a.endpoint,
                "hardware": hardware_label(a.accelerator.value),
                "last_execution": by_ep[a.endpoint].last_execution if by_ep.get(a.endpoint) else None,
            }
            for a in assignments
            if activities.get(runtime_activity_key(a.endpoint, eff_aid), {}).get("managed") is True
        ]
    rows: list[dict[str, Any]] = []
    for item in registered:
        aid = item["account_id"]
        try:
            creds, _, _ = load_credentials_for_account(aid)
            if creds is None:
                continue
            _, client = create_colab_client(creds)
            by_ep = {s.endpoint: s for s in open_state_store(aid).list().values()}
            assignments = client.list_assignments()
            _prune_stale_account_activities(activities, aid, {a.endpoint for a in assignments})
            for a in assignments:
                if activities.get(runtime_activity_key(a.endpoint, aid), {}).get("managed") is not True:
                    continue
                st = by_ep.get(a.endpoint)
                rows.append(
                    {
                        "account_id": aid,
                        "endpoint": a.endpoint,
                        "hardware": hardware_label(a.accelerator.value),
                        "last_execution": st.last_execution if st else None,
                    }
                )
        except Exception:
            continue
    return rows


def has_guarded_active_runtimes() -> bool:
    """Return True when the idle auto-stop watchdog still has managed cloud VMs to protect."""
    settings = load_settings()
    prefs = collect_preferences(settings)
    if int(prefs.get("idle_auto_stop_minutes") or 0) <= 0:
        return False
    activities = get_runtime_activities(settings)
    if not any(isinstance(v, dict) and v.get("managed") is True for v in activities.values()):
        return False
    try:
        if _watchdog_list_active_across_accounts():
            return True
    except Exception:
        return True
    # Only a successful inventory prunes managed records. An unavailable account
    # keeps the host alive within its existing deadline, never authorizes a stop.
    return any(v.get("managed") is True for v in get_runtime_activities().values())


def _watchdog_stop_endpoint(endpoint: str, account_id: str) -> Any:
    _invalidate_accounts_cache(account_id)
    return colab_manager.stop_runtime(endpoint, account=account_id)


def _central_budget_gate_checker(
    accelerator: str,
    high_mem: bool,
    estimated_minutes: float,
    confirmed: bool,
    account: str,
) -> tuple[bool, dict[str, Any]]:
    cloud, _, _ = collect_cloud_and_accounts(account=account)
    if not cloud.get("authenticated"):
        raise RuntimeError(cloud.get("error") or "尚未登录 Google Colab")
    allowed, gate = check_budget_gate(
        accelerator=accelerator,
        high_mem=high_mem,
        estimated_minutes=estimated_minutes,
        confirmed=confirmed,
        cloud_catalog=cloud.get("catalog") or {},
        balance_cu=(cloud.get("usage") or {}).get("balance"),
        preferences=collect_preferences(),
    )
    if not allowed:
        gate["message"] = (
            f"预算守卫拦截建机（{gate['accelerator']}，费率 {gate['rate_cu_per_hr']:.2f} CU/小时）："
            + "；".join(gate.get("reasons") or [])
        )
    return allowed, gate


def _central_failover_resolver(
    accelerator: str,
    high_mem: bool,
    account: str,
    estimated_minutes: float = 15.0,
) -> tuple[bool, list[dict[str, Any]]]:
    prefs = collect_preferences()
    if accelerator.upper() not in CLOUD_GPU_ORDER or not prefs.get("auto_failover_gpu", True):
        return False, []
    cloud, accounts_ov, _ = collect_cloud_and_accounts(account=account, all_accounts=True)
    cat = cloud.get("catalog") or {}
    req_vram = float((cat.get(accelerator.upper()) or {}).get("vram_gb") or 0.0)
    rec = recommend_compute_target(
        local_gpu={"available": False},
        cloud_catalog=cat,
        cloud_connected=bool(cloud.get("authenticated")),
        balance_cu=(cloud.get("usage") or {}).get("balance"),
        preferences=prefs,
        accounts_pool=[a for a in (accounts_ov or {}).get("items", []) if a.get("account_id") == cloud.get("account_id")],
        preferred_account=cloud.get("account_id") or "",
        estimated_vram_gb=req_vram,
        estimated_minutes=estimated_minutes,
        high_mem=high_mem,
    )
    cands: list[dict[str, Any]] = []
    if rec.get("target") == "colab" and rec.get("accelerator"):
        cands.append(
            {
                "account_id": rec.get("recommended_account"),
                "accelerator": rec["accelerator"],
                "high_mem": bool(rec.get("high_mem", high_mem)),
            }
        )
    cands.extend(rec.get("failover_candidates") or [])
    return len(cands) > 0, cands


watchdog = IdleWatchdog(
    list_active_across_accounts=_watchdog_list_active_across_accounts,
    stop_endpoint=_watchdog_stop_endpoint,
    poll_seconds=30.0,
)
colab_manager = ColabManager(
    watchdog=watchdog,
    budget_gate_checker=_central_budget_gate_checker,
    failover_resolver=_central_failover_resolver,
)
watchdog._is_remotely_busy = lambda ep, acc: colab_manager.is_kernel_busy_remote(ep, acc)
cloud_executor = CloudExecutor(manager=colab_manager)
cloud_sync = CloudFileSync(manager=colab_manager, executor=cloud_executor)
cloud_executor.artifact_puller = cloud_sync.pull_artifacts


def _on_console_job_finished(job: ConsoleJob) -> None:
    append_console_history(
        {
            "target": job.target,
            "account": job.account,
            "session": job.session,
            "hardware": job.hardware,
            "code": job.code[:2000],
            "ok": job.status == "done",
            "status": job.status,
            "elapsed_seconds": round(max(0.0, (job.finished_at or job.started_at) - job.started_at), 2),
        }
    )


job_manager = ConsoleJobManager(
    manager=colab_manager,
    executor=cloud_executor,
    on_finished=_on_console_job_finished,
    persist=True,
)


def _cu_number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return round(number, 2) if math.isfinite(number) else None


def _read_account(session, client, aid: str, timeout: float) -> dict[str, Any]:
    # Billing and VM listings fail independently. Keep either successful observation.
    usage, assignments, errors = {}, [], []
    try:
        usage = fetch_raw_ccu_info(session, timeout=timeout)
        if not isinstance(usage, dict):
            usage = {}
    except Exception:
        errors.append("无法读取算力用量")
    rate = _cu_number(usage.get("consumptionRateHourly"))
    balance = _cu_number(usage.get("currentBalance"))
    inventory_known = False
    try:
        assignments = colab_manager.list_assignments_data(client, aid)
        inventory_known = True
    except Exception:
        errors.append("无法读取实例列表")

    def models(field: str) -> list[str]:
        values = usage.get(field)
        return [g.upper() for g in values if isinstance(g, str)] if isinstance(values, list) else []

    return {
        "authenticated": True,
        "error": "，".join(errors) or None,
        "usage_known": rate is not None,
        "inventory_known": inventory_known,
        "balance": balance,
        "burn_rate": rate or 0.0,  # numeric compatibility with older panels
        "assignments": assignments,
        "assignments_count": len(assignments),
        "eligible_gpus": models("eligibleGpus"),
        "ineligible_gpus": models("ineligibleGpus"),
        "eligible_tpus": models("eligibleTpus"),
    }


def _unavailable(entry, error):
    return {**entry, "authenticated": False, "error": error or "请重新授权",
            "balance": None, "burn_rate": 0.0, "usage_known": False, "inventory_known": False,
            "assignments_count": 0, "assignments": [], "eligible_gpus": [],
            "expiring_units": None, "expiring_days": None}


def _probe_single_account_brief(account_entry: dict[str, Any], force: bool = False) -> dict[str, Any]:
    aid = str(account_entry["account_id"])
    now = time.monotonic()
    with _accounts_cache_lock:
        cached = _accounts_cache.get(aid)
        if not force and cached and now - cached[0] < OTHER_ACCOUNTS_CACHE_TTL_SEC:
            return {**cached[1], **account_entry, "cached": True}
        _accounts_cache.pop(aid, None)
    try:
        creds, err, _ = load_credentials_for_account(aid)
        if creds is None:
            return _unavailable(account_entry, err)
        session, client = create_colab_client(creds)
    except Exception:
        return _unavailable(account_entry, "账号连接失败")
    summary = {**account_entry, **_read_account(session, client, aid, 6.0)}
    balance = summary["balance"]
    if balance is not None:
        settings, _ = update_balance_tracking(balance, account_id=aid)
        exp = compute_expiring_info(get_account_bucket(settings, aid), balance)
        summary.update(expiring_units=exp["units"] if exp else None,
                       expiring_days=exp["days_until_expiry"] if exp else None)
    if not summary["error"] and summary["usage_known"] and balance is not None:
        with _accounts_cache_lock:
            _accounts_cache[aid] = (now, summary)
    return summary


def _account_overview(settings, aid, cur_summary, all_accounts):
    reg_accounts = list_registered_accounts(settings)
    others = [r for r in reg_accounts if r["account_id"] != aid]
    other_summaries: list[dict[str, Any]] = []
    if others:
        with ThreadPoolExecutor(max_workers=min(4, len(others))) as pool:
            futs = [pool.submit(_probe_single_account_brief, item, all_accounts) for item in others]
            other_summaries = [f.result() for f in futs]

    all_items: list[dict[str, Any]] = []
    by_id = {s["account_id"]: s for s in other_summaries}
    if cur_summary:
        by_id[aid] = cur_summary
    for r in reg_accounts:
        all_items.append(by_id.get(r["account_id"], r))
    if cur_summary and aid not in {r["account_id"] for r in reg_accounts}:
        all_items.append(cur_summary)

    other_burning = [
        {
            "account_id": s["account_id"],
            "email": s.get("email") or s["account_id"],
            "label": s.get("label") or "",
            "assignments_count": s.get("assignments_count") or 0,
            "burn_rate": s.get("burn_rate") or 0.0,
            "usage_known": s.get("usage_known", False),
            "inventory_known": s.get("inventory_known", False),
            "hardwares": [a.get("hardware", "CPU") for a in (s.get("assignments") or [])],
            "assignments": [
                {
                    "endpoint": str(a.get("endpoint") or ""),
                    "name": str(a.get("name") or a.get("endpoint") or ""),
                    "hardware": str(a.get("hardware") or "CPU"),
                    "shape": str(a.get("shape") or "Standard"),
                    "kernel_status": str(a.get("kernel_status") or "ready"),
                }
                for a in (s.get("assignments") or [])
                if a.get("endpoint")
            ],
        }
        for s in other_summaries
        if (s.get("assignments_count") or 0) > 0 or (s.get("burn_rate") or 0.0) > 0.0
    ]

    return {
        "active_account": get_active_account_id(settings) or aid,
        "total_accounts": len(all_items),
        "items": all_items,
        "other_burning_accounts": other_burning,
    }


def collect_cloud_and_accounts(
    refresh_pricing: bool = False,
    account: str = "",
    all_accounts: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], Optional[str]]:
    try:
        creds, err, target_aid = load_credentials_for_account(account)
        if creds is not None:
            session, client = create_colab_client(creds)
    except Exception:
        creds, err = None, "账号连接失败"
        target_aid = account or get_active_account_id(load_settings())
    settings = load_settings()
    raw_cat, pricing_meta = load_pricing_catalog(force_remote=refresh_pricing, settings=settings)

    if creds is None:
        merged_cat, obs_cnt = build_merged_catalog(raw_cat, pricing_meta["source"], settings, [], [], [], None)
        pricing_meta["observed_count"] = obs_cnt
        entry = next((r for r in list_registered_accounts(settings) if r["account_id"] == target_aid), None)
        if entry:
            _invalidate_accounts_cache(target_aid)
        overview = _account_overview(settings, target_aid, _unavailable(entry, err) if entry else None, all_accounts)
        return (
            {
                "authenticated": False,
                "account_id": target_aid,
                "email": None,
                "label": "",
                "error": err,
                "usage": None,
                "renewal": compute_renewal_info(get_account_bucket(settings, target_aid)),
                "expiring": None,
                "assignments": [],
                "eligible_gpus": [],
                "ineligible_gpus": [],
                "eligible_tpus": [],
                "catalog": merged_cat,
                "pricing_meta": pricing_meta,
            },
            overview,
            None,
        )

    aid = target_aid or get_active_account_id(settings) or "default"
    bucket = get_account_bucket(settings, aid)
    email = bucket.get("email") or get_user_email(creds) or aid

    observed = _read_account(session, client, aid, 10.0)
    cloud_err = observed["error"]
    assignments = observed["assignments"]
    balance_f, burn_f = observed["balance"], observed["burn_rate"]
    elig_gpus, inelig_gpus = observed["eligible_gpus"], observed["ineligible_gpus"]
    elig_tpus = observed["eligible_tpus"]

    grant_notice: Optional[str] = None
    if balance_f is not None:
        settings, grant_notice = update_balance_tracking(balance_f, account_id=aid)
        bucket = get_account_bucket(settings, aid)

    if assignments and observed["usage_known"]:
        obs_updated = observe_live_rate(assignments, burn_f)
        if obs_updated is not None:
            settings = obs_updated

    merged_cat, obs_cnt = build_merged_catalog(
        raw_cat,
        pricing_meta["source"],
        settings,
        elig_gpus,
        inelig_gpus,
        elig_tpus,
        balance_cu=balance_f,
    )
    pricing_meta["observed_count"] = obs_cnt

    # Annotate per-assignment hourly rate and reference specs from merged catalog
    for a in assignments:
        hw_info = merged_cat.get(a["hardware"]) or {}
        is_hm = "HIGH" in str(a.get("shape") or "").upper()
        use_hm = bool(is_hm and hw_info.get("supports_high_mem") and hw_info.get("rate_high_mem") is not None)
        a["rate_hourly"] = hw_info.get("rate_high_mem") if use_hm else hw_info.get("rate_standard")
        a["rate_source"] = hw_info.get("rate_high_mem_source") if use_hm else hw_info.get("rate_standard_source")
        a["estimated_specs"] = {
            "vram": hw_info.get("vram"),
            "ram_standard": hw_info.get("ram_standard"),
            "ram_high_mem": hw_info.get("ram_high_mem"),
        }

    renewal = compute_renewal_info(bucket)
    expiring = compute_expiring_info(bucket, balance_f)

    # Update cache for current account
    active_global = get_active_account_id(settings)
    cur_summary = {
        "account_id": aid,
        "email": email,
        "label": bucket.get("label") or "",
        "is_active": aid == active_global,
        "billing_day": bucket.get("billing_day"),
        "monthly_grant_units": bucket.get("monthly_grant_units") or 100,
        **observed,
        "expiring_units": expiring["units"] if expiring else None,
        "expiring_days": expiring["days_until_expiry"] if expiring else None,
    }
    with _accounts_cache_lock:
        _accounts_cache.pop(aid, None)
        if not cloud_err and observed["usage_known"] and balance_f is not None:
            _accounts_cache[aid] = (time.monotonic(), cur_summary)

    accounts_overview = _account_overview(settings, aid, cur_summary, all_accounts)
    cloud_data = {
        "authenticated": True,
        "account_id": aid,
        "email": email,
        "label": bucket.get("label") or "",
        "error": cloud_err,
        "usage": {
            "balance": balance_f,
            "burn_rate_hourly": burn_f,
            "usage_known": observed["usage_known"],
            "inventory_known": observed["inventory_known"],
            "assignments_count": len(assignments),
        },
        "renewal": renewal,
        "expiring": expiring,
        "assignments": assignments,
        "eligible_gpus": elig_gpus,
        "ineligible_gpus": inelig_gpus,
        "eligible_tpus": elig_tpus,
        "catalog": merged_cat,
        "pricing_meta": pricing_meta,
    }
    return cloud_data, accounts_overview, grant_notice


def collect_snapshot(
    refresh_pricing: bool = False,
    check_update: bool = False,
    account: str = "",
    all_accounts: bool = False,
) -> dict[str, Any]:
    local_gpu = probe_local_gpu()
    cloud, accounts_overview, grant_notice = collect_cloud_and_accounts(
        refresh_pricing=refresh_pricing,
        account=account,
        all_accounts=all_accounts,
    )
    settings = load_settings()
    prefs = collect_preferences(settings)
    balance_val = (cloud.get("usage") or {}).get("balance")
    alerts = watchdog.evaluate_alerts(
        assignments_data=cloud.get("assignments") or [],
        balance_cu=balance_val,
        preferences=prefs,
        account_id=cloud.get("account_id"),
    )
    update_info = collect_update_info(settings, force_check=check_update)

    return {
        "ok": True,
        "version": get_plugin_version(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "local": local_gpu,
        "cloud": cloud,
        "accounts": accounts_overview,
        "preferences": prefs,
        "alerts": alerts,
        "update": update_info,
        "watchdog_events": settings.get("watchdog_events") or [],
        "client_setup": setup_commands(),
        "console_history": settings.get("console_history") or [],
        "active_console_job": job_manager.get_recoverable_job_view(),
        "notice": grant_notice,
    }


def _status_result(snap: dict[str, Any]) -> types.CallToolResult:
    if CLI_CLIENT:
        # Keep past code, pending jobs and setup commands out of CLI model context.
        snap = {k: snap[k] for k in ("ok", "version", "timestamp", "local", "cloud", "accounts", "alerts")
                if k in snap}
    return _ok_result(format_snapshot_summary(snap), snap)


def format_snapshot_summary(snap: dict[str, Any]) -> str:
    lines: list[str] = [f"ColabPilot · 云算领航 v{snap.get('version', '1.4.0')}"]
    loc = snap.get("local") or {}
    p = loc.get("primary")
    py_env = loc.get("python_env") or {}
    py_tag = ""
    if py_env.get("executable"):
        t_txt = f"PyTorch {py_env['torch_version']}" if py_env.get("torch_available") else "无PyTorch"
        py_tag = f" | Python({py_env.get('source', 'auto')}): {t_txt}"
    if loc.get("available") and p:
        lines.append(
            f"本机显卡: {p['name']} | 空闲显存 {p['vram_free_gb']:.2f}/{p['vram_total_gb']:.2f} GB "
            f"| 负载 {p.get('utilization_pct')}% | 温度 {p.get('temperature_c')}°C | 主机内存 {loc.get('ram_used_gb')}/{loc.get('ram_total_gb')} GB{py_tag}"
        )
    else:
        lines.append(f"本机显卡: 不可用 ({loc.get('error') or '无'}){py_tag}")

    cloud = snap.get("cloud") or {}
    if cloud.get("authenticated"):
        usage = cloud.get("usage") or {}
        bal = f"{usage['balance']:.2f} CU" if usage.get("balance") is not None else "未知"
        disp = f"{cloud['label']} ({cloud['email']})" if cloud.get("label") else (cloud.get("email") or "已登录")
        rate = "未知" if usage.get("usage_known") is False else f"{usage.get('burn_rate_hourly', 0.0):.2f} CU/hr"
        exp = cloud.get("expiring")
        exp_str = f" | 最近到期 {exp['units']:.2f} CU ({exp['days_until_expiry']} 天后 {exp['expires_at']})" if exp else ""
        lines.append(
            f"当前 Colab 账号 [{disp}]: 余额 {bal} | 消耗速率 {rate}{exp_str} "
            f"| 可用 GPU: {', '.join(cloud.get('eligible_gpus') or []) or '无'}"
        )
        for a in cloud.get("assignments") or []:
            wd = a.get("watchdog") or {}
            lines.append(
                f"  活跃实例: {a['name']} ({a['hardware']} {a['shape']}, {a['endpoint']}) "
                f"| 空闲 {wd.get('idle_minutes', 0)}m / 自动关机 {wd.get('auto_stop_minutes', 20)}m"
            )
        if not (cloud.get("assignments") or []):
            lines.append("  活跃实例: 未知" if usage.get("inventory_known") is False else "  活跃实例: 0 台")
    else:
        lines.append(f"Google Colab: 未登录 ({cloud.get('error') or '请在面板完成 OAuth 授权'})")

    others = (snap.get("accounts") or {}).get("other_burning_accounts") or []
    if others:
        for ob in others:
            count = "未知" if ob.get("inventory_known") is False else str(ob["assignments_count"])
            rate = "未知" if ob.get("usage_known") is False else f"{ob['burn_rate']:.2f} CU/hr"
            lines.append(f"  [跨账号预警] 非当前账号 {ob.get('label') or ob['email']} 实例数 {count}，消耗速率 {rate}")
    if any(a.get("usage_known") is False or a.get("inventory_known") is False
           for a in (snap.get("accounts") or {}).get("items", [])):
        lines.append("部分账号状态未确认，仍可能有实例计费。")
    if snap.get("notice"):
        lines.append(f"提示: {snap['notice']}")
    return "\n".join(lines)


def _ok_result(text: str, payload: dict[str, Any]) -> types.CallToolResult:
    if payload.get("auto_stop_error"):
        text += f"\n自动关机未完成，实例可能继续计费。{payload['auto_stop_error']}"
    for error in payload.get("artifact_pull_errors") or []:
        text += f"\n产物下载失败：{error.get('error')}"
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structuredContent=payload,
    )


def _err_result(message: str, extra: Optional[dict[str, Any]] = None) -> types.CallToolResult:
    data = {"ok": False, "error": message, **(extra or {})}
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)],
        structuredContent=data,
        isError=True,
    )


@mcp.resource(
    APP_URI,
    name="ColabPilot Workbench",
    mime_type="text/html;profile=mcp-app",
    meta={"ui": {"prefersBorder": False}},
)
def dashboard_html() -> str:
    html_path = Path(os.environ.get("COLAB_PILOT_APP_HTML", str(DEFAULT_HTML_PATH)))
    if not html_path.exists():
        return "<html><body><p>ColabPilot 前端包未找到，请在 ui 目录执行 npm run build。</p></body></html>"
    return html_path.read_text(encoding="utf-8")


# --- Shared core operations for MCP tools & LocalWebBridge ---


def _do_recommend(args: dict[str, Any]) -> dict[str, Any]:
    pref_acc = str(args.get("account") or "")
    snap = collect_snapshot(account=pref_acc, all_accounts=bool(args.get("scan_all_accounts", True)))
    usage = snap["cloud"].get("usage") or {}
    rec = recommend_compute_target(
        local_gpu=snap["local"],
        cloud_catalog=snap["cloud"]["catalog"],
        cloud_connected=bool(snap["cloud"]["authenticated"]),
        balance_cu=usage.get("balance"),
        preferences=snap["preferences"],
        accounts_pool=(snap.get("accounts") or {}).get("items") or [],
        preferred_account=pref_acc,
        task_type=str(args.get("task_type") or "general"),
        estimated_vram_gb=args.get("estimated_vram_gb"),
        estimated_minutes=float(args.get("estimated_minutes") or 10.0),
        model_size_b=args.get("model_size_b"),
        precision=str(args.get("precision") or "bf16"),
        requires_cuda=bool(args.get("requires_cuda", True)),
        requires_bf16=bool(args.get("requires_bf16", False)),
        prefer_local=bool(args.get("prefer_local", False)),
        high_mem=bool(args.get("high_mem", False)),
    )
    return {"ok": True, "recommendation": rec, "local": snap["local"], "accounts": snap["accounts"]}


def _do_create_runtime(args: dict[str, Any]) -> dict[str, Any]:
    acc = str(args.get("accelerator") or "CPU").strip().upper()
    high_mem = bool(args.get("high_mem", False))
    est_min = args.get("estimated_minutes")
    confirmed = bool(args.get("confirmed", False))
    account = str(args.get("account") or "")

    cloud, _, _ = collect_cloud_and_accounts(account=account)
    if not cloud["authenticated"]:
        raise RuntimeError(cloud.get("error") or "尚未登录 Google Colab")

    allowed, gate = check_budget_gate(
        accelerator=acc,
        high_mem=high_mem,
        estimated_minutes=float(est_min) if est_min is not None else None,
        confirmed=confirmed,
        cloud_catalog=cloud["catalog"],
        balance_cu=(cloud.get("usage") or {}).get("balance"),
        preferences=collect_preferences(),
    )
    if not allowed:
        return {
            "ok": False,
            "requires_confirmation": True,
            "gate": gate,
            "message": f"预算守卫拦截建机（{acc}，费率 {gate['rate_cu_per_hr']:.2f} CU/小时）：" + "；".join(gate["reasons"]),
        }

    _invalidate_accounts_cache(cloud.get("account_id"))
    aid = cloud.get("account_id") or "default"
    account = aid if aid != "default" else account
    failover_info: Optional[dict[str, Any]] = None
    try:
        s = colab_manager.create_runtime(
            accelerator=acc,
            name=str(args.get("name") or ""),
            high_mem=high_mem,
            init_kernel=bool(args.get("init_kernel", True)),
            work_dir=str(args.get("work_dir") or ""),
            packages=args.get("packages"),
            env=args.get("env"),
            startup_code=str(args.get("startup_code") or ""),
            probe_specs=bool(args.get("probe_specs", True)),
            account=account,
        )
    except Exception as primary_exc:
        allow_fo, fo_cands = (False, [])
        if _is_capacity_or_429_error(primary_exc):
            try:
                allow_fo, fo_cands = _central_failover_resolver(acc, high_mem, account, float(est_min or 15))
            except Exception:
                allow_fo, fo_cands = (False, [])
        if not (allow_fo and fo_cands):
            raise
        s = None  # type: ignore[assignment]
        tried = {(aid, acc, high_mem)}
        for cand in fo_cands:
            c_acc = str(cand.get("account_id") or account or "")
            c_hw = str(cand.get("accelerator") or acc).upper()
            c_hm = bool(cand.get("high_mem", False))
            if high_mem and not c_hm:
                continue
            c_aid = c_acc or aid
            if c_aid != aid or (c_aid, c_hw, c_hm) in tried:
                continue
            tried.add((c_aid, c_hw, c_hm))
            c_ok, c_gate = _central_budget_gate_checker(
                c_hw, c_hm, float(est_min) if est_min is not None else 15.0, False, c_acc
            )
            if not c_ok:
                continue
            try:
                s = colab_manager.create_runtime(
                    accelerator=c_hw,
                    name=str(args.get("name") or ""),
                    high_mem=c_hm,
                    init_kernel=bool(args.get("init_kernel", True)),
                    work_dir=str(args.get("work_dir") or ""),
                    packages=args.get("packages"),
                    env=args.get("env"),
                    startup_code=str(args.get("startup_code") or ""),
                    probe_specs=bool(args.get("probe_specs", True)),
                    account=c_acc,
                )
                failover_info = {
                    "from_account": aid,
                    "from_accelerator": acc,
                    "to_account": c_aid,
                    "to_accelerator": c_hw,
                    "reason": str(primary_exc),
                }
                aid = c_aid
                gate = c_gate
                _invalidate_accounts_cache(aid)
                break
            except Exception as exc:
                if not _is_capacity_or_429_error(exc):
                    raise
        if s is None:
            raise primary_exc

    out_payload: dict[str, Any] = {
        "ok": True,
        "account_id": aid,
        "session": s.name,
        "endpoint": s.endpoint,
        "hardware": hardware_label(s.accelerator),
        "web_url": colab_manager.get_web_url(s.name, account=aid)["web_url"],
        "specs": colab_manager.get_cached_specs(s.endpoint, aid),
        "gate": gate,
    }
    if failover_info:
        out_payload["failover"] = failover_info
    return out_payload


def _do_update_settings(args: dict[str, Any]) -> dict[str, Any]:
    account = str(args.get("account") or "")
    pricing_url_raw = args.get("pricing_url")
    validated_url: Optional[str] = None
    if pricing_url_raw is not None:
        validated_url, url_err = validate_pricing_url(str(pricing_url_raw))
        if url_err:
            raise ValueError(url_err)

    if args.get("poll_interval_seconds") is not None:
        p_check = int(args["poll_interval_seconds"])
        if p_check not in ALLOWED_POLL_INTERVALS:
            raise ValueError("刷新间隔仅支持 0（关闭）、15、30 或 60 秒")
    if args.get("default_accelerator"):
        da_check = str(args["default_accelerator"]).strip().upper()
        if da_check not in ALLOWED_ACCELERATORS:
            raise ValueError(f"不支持的默认机型：{da_check}")
    if args.get("billing_day") is not None:
        bd_check = int(args["billing_day"])
        if bd_check < 0 or bd_check > 31:
            raise ValueError("发放日必须在 1~31 之间，或传 0 清空转为自动检测")
    if args.get("monthly_grant_units") is not None:
        mg_check = int(args["monthly_grant_units"])
        if mg_check < 1 or mg_check > 100000:
            raise ValueError("每月发放额度必须在 1 到 100000 CU 之间")
    local_py_raw = args.get("local_python_path")
    validated_local_py: Optional[str] = None
    if local_py_raw is not None:
        cleaned_py = str(local_py_raw).strip()
        if cleaned_py:
            py_p = Path(cleaned_py).expanduser()
            if not py_p.is_file():
                raise ValueError(f"指定的本机 Python 解释器不存在：{cleaned_py}")
            validated_local_py = str(py_p.resolve())
        else:
            validated_local_py = ""

    def _mutate(s: dict[str, Any]) -> None:
        prefs = collect_preferences(s)
        if args.get("poll_interval_seconds") is not None:
            p = int(args["poll_interval_seconds"])
            if p in ALLOWED_POLL_INTERVALS:
                prefs["poll_interval_seconds"] = p
        if args.get("default_accelerator"):
            da = str(args["default_accelerator"]).strip().upper()
            if da in ALLOWED_ACCELERATORS:
                prefs["default_accelerator"] = da
        if args.get("local_vram_margin_gb") is not None:
            prefs["local_vram_margin_gb"] = round(max(0.2, min(6.0, float(args["local_vram_margin_gb"]))), 2)
        if args.get("max_local_minutes") is not None:
            prefs["max_local_minutes"] = max(1, min(240, int(args["max_local_minutes"])))
        if args.get("auto_approve_max_minutes") is not None:
            prefs["auto_approve_max_minutes"] = max(1, min(240, int(args["auto_approve_max_minutes"])))
        if args.get("auto_approve_max_cu") is not None:
            prefs["auto_approve_max_cu"] = round(max(0.1, min(100.0, float(args["auto_approve_max_cu"]))), 2)
        if args.get("idle_alert_minutes") is not None:
            prefs["idle_alert_minutes"] = max(0, min(1440, int(args["idle_alert_minutes"])))
        if args.get("idle_auto_stop_minutes") is not None:
            prefs["idle_auto_stop_minutes"] = max(0, min(1440, int(args["idle_auto_stop_minutes"])))
        if args.get("low_balance_threshold") is not None:
            prefs["low_balance_threshold"] = round(max(0.0, min(100000.0, float(args["low_balance_threshold"]))), 2)
        if args.get("console_history_limit") is not None:
            limit = max(1, min(50, int(args["console_history_limit"])))
            prefs["console_history_limit"] = limit
            s["console_history"] = list(s.get("console_history") or [])[:limit]
        if args.get("auto_check_updates") is not None:
            prefs["auto_check_updates"] = bool(args["auto_check_updates"])
        if args.get("auto_failover_gpu") is not None:
            prefs["auto_failover_gpu"] = bool(args["auto_failover_gpu"])
        if validated_local_py is not None:
            prefs["local_python_path"] = validated_local_py
        if validated_url is not None:
            prefs["pricing_url"] = "" if validated_url == "off" else validated_url
        if isinstance(args.get("require_confirm_tiers"), list):
            prefs["require_confirm_tiers"] = sorted(
                {str(t).strip().upper() for t in args["require_confirm_tiers"] if str(t).strip()}
            )
        s["preferences"] = prefs

        if args.get("dismiss_update_version"):
            s["dismissed_update_version"] = str(args["dismiss_update_version"]).strip().lstrip("vV")
        if args.get("clear_history"):
            s["console_history"] = []
        if args.get("clear_watchdog_events"):
            s["watchdog_events"] = []
        if args.get("clear_observed_rates"):
            s["observed_rates"] = {}

    update_settings(_mutate)

    if args.get("clear_pricing_cache") and pricing_cache_path().exists():
        try:
            pricing_cache_path().unlink()
        except OSError:
            pass

    if args.get("billing_day") is not None or args.get("monthly_grant_units") is not None:
        settings_now = load_settings()
        aid = resolve_account_id(settings_now, account, strict=False)
        bucket = get_account_bucket(settings_now, aid)
        b_day = int(args["billing_day"]) if args.get("billing_day") is not None else (bucket.get("billing_day") or 0)
        m_units = int(args.get("monthly_grant_units") or bucket.get("monthly_grant_units") or 100)
        set_account_billing(b_day, m_units, account_id=aid)
        _invalidate_accounts_cache(aid)

    snap = collect_snapshot(account=account)
    return {"ok": True, "snapshot": snap}


def _do_run_code(args: dict[str, Any]) -> dict[str, Any]:
    target = str(args.get("target") or "auto").strip().lower()
    code = str(args.get("code") or "")
    file_path = str(args.get("file_path") or "")
    session = str(args.get("session") or "")
    accelerator = str(args.get("accelerator") or "").strip().upper()
    high_mem = bool(args.get("high_mem", False))
    auto_create = bool(args.get("auto_create", True))
    auto_stop = bool(args.get("auto_stop", False))
    confirmed = bool(args.get("confirmed", False))
    timeout = float(args.get("timeout") or 180.0)
    save_images_dir = str(args.get("save_images_dir") or "")
    env = args.get("env")
    account = str(args.get("account") or "")
    est_min = float(args.get("estimated_minutes") or 10.0)
    routing: Optional[dict[str, Any]] = None

    if target in {a.lower() for a in ALLOWED_ACCELERATORS}:
        accelerator = target.upper()
        target = "colab"

    if target == "auto":
        if session:
            target = "colab"
        else:
            rec_res = _do_recommend({**args, "account": account})
            routing = rec_res["recommendation"]
            if routing["target"] == "local":
                target = "local"
            elif routing["target"] == "colab":
                if routing["approval_required"] and not confirmed:
                    return {
                        "ok": False,
                        "requires_confirmation": True,
                        "routing": routing,
                        "message": "混合路由触发预算确认闸门：" + "；".join(routing.get("approval_reasons") or []),
                    }
                target = "colab"
                accelerator = str(routing["accelerator"])
                high_mem = bool(routing.get("high_mem", high_mem))
                if not account and routing.get("recommended_account"):
                    account = str(routing["recommended_account"])
            else:
                return {"ok": False, "routing": routing, "error": "；".join(routing.get("reasons") or ["无法调度该任务"])}

    if target == "local":
        res = execute_local_python(
            code=code,
            file_path=file_path,
            cwd=str(args.get("cwd") or ""),
            timeout=timeout,
            env=env,
            python_bin=str(args.get("python_bin") or ""),
            save_images_dir=save_images_dir,
            stateful=bool(args.get("stateful", True)),
            session=session or "local",
        )
        res["routing"] = routing
        append_console_history(
            {
                "target": "local",
                "hardware": "LOCAL_GPU",
                "code": (code or file_path)[:2000],
                "ok": res.get("ok"),
                "elapsed_seconds": res.get("elapsed_seconds"),
            }
        )
        return res

    cloud, _, _ = collect_cloud_and_accounts(account=account)
    if not cloud["authenticated"]:
        raise RuntimeError(cloud.get("error") or "尚未登录 Google Colab")
    active = cloud.get("assignments") or []
    reuses = bool(
        (session and any(a["name"] == session or a["endpoint"] == session for a in active))
        or (accelerator and any(a["hardware"] == accelerator for a in active))
        or (not session and not accelerator and active)
    )
    eff_acc = accelerator or str(collect_preferences().get("default_accelerator", "T4"))
    if not reuses:
        allowed, gate = check_budget_gate(
            accelerator=eff_acc,
            high_mem=high_mem,
            estimated_minutes=est_min,
            confirmed=confirmed,
            cloud_catalog=cloud["catalog"],
            balance_cu=(cloud.get("usage") or {}).get("balance"),
            preferences=collect_preferences(),
        )
        if not allowed:
            return {
                "ok": False,
                "requires_confirmation": True,
                "gate": gate,
                "routing": routing,
                "message": "预算守卫要求先获用户确认：" + "；".join(gate["reasons"]),
            }
        accelerator = eff_acc

    _invalidate_accounts_cache(cloud.get("account_id"))
    try:
        res = cloud_executor.run_code(
            code=code,
            file_path=file_path,
            session=session,
            accelerator=accelerator,
            high_mem=high_mem,
            auto_create=auto_create,
            auto_stop=auto_stop,
            timeout=timeout,
            save_images_dir=save_images_dir,
            env=env,
            account=account,
            estimated_minutes=est_min,
            pull_artifacts=args.get("pull_artifacts"),
            local_artifact_dir=str(args.get("local_artifact_dir") or ""),
            confirmed=confirmed,
        )
    except BudgetGateError as bg_exc:
        return {
            "ok": False,
            "requires_confirmation": True,
            "gate": bg_exc.gate,
            "routing": routing,
            "message": str(bg_exc),
        }
    if colab_manager.last_failover_info:
        res["failover"] = colab_manager.last_failover_info
    res["routing"] = routing
    append_console_history(
        {
            "target": "colab",
            "account": res.get("account_id"),
            "session": res.get("session"),
            "hardware": res.get("hardware"),
            "code": (code or file_path)[:2000],
            "ok": res.get("ok"),
            "elapsed_seconds": res.get("elapsed_seconds"),
        }
    )
    return res


def _do_auth_action(args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action") or "").strip().lower()
    account = str(args.get("account") or "")
    label = str(args.get("label") or "")
    if action == "begin":
        return {"ok": True, "auth_url": begin_oauth_flow(label=label)}
    if action == "complete":
        res = complete_oauth_flow(code=str(args.get("code") or ""), label=label)
        _invalidate_accounts_cache()
        return {**res, "snapshot": collect_snapshot()}
    if action == "switch":
        res = switch_account(account)
        return {**res, "snapshot": collect_snapshot()}
    if action == "rename":
        res = rename_account(account, label)
        _invalidate_accounts_cache(res.get("account_id"))
        return {**res, "snapshot": collect_snapshot()}
    if action == "sign_out":
        res = sign_out(account)
        _invalidate_accounts_cache()
        return {**res, "snapshot": collect_snapshot()}
    raise ValueError(f"未知的认证操作：{action}")


def _do_console_job(args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action") or "start").strip().lower()
    if action == "start":
        target = str(args.get("target") or "colab").strip().lower()
        account = str(args.get("account") or "")
        session = str(args.get("session") or "")
        accelerator = str(args.get("accelerator") or "").strip().upper()
        high_mem = bool(args.get("high_mem", False))
        confirmed = bool(args.get("confirmed", False))

        if target == "auto":
            rec = _do_recommend({"account": account})["recommendation"]
            if rec["target"] == "local":
                target = "local"
            elif rec["target"] == "colab":
                if rec["approval_required"] and not confirmed:
                    return {
                        "ok": False,
                        "requires_confirmation": True,
                        "routing": rec,
                        "error": "；".join(rec["approval_reasons"]),
                    }
                target = "colab"
                accelerator = str(rec["accelerator"] or "T4")
                if not account and rec.get("recommended_account"):
                    account = str(rec["recommended_account"])
            else:
                raise RuntimeError("；".join(rec.get("reasons") or ["无法自动选卡"]))

        if target == "colab" and not session and accelerator:
            cloud, _, _ = collect_cloud_and_accounts(account=account)
            reuses = any(a["hardware"] == accelerator for a in (cloud.get("assignments") or []))
            if not reuses:
                allowed, gate = check_budget_gate(
                    accelerator=accelerator,
                    high_mem=high_mem,
                    estimated_minutes=15.0,
                    confirmed=confirmed,
                    cloud_catalog=cloud["catalog"],
                    balance_cu=(cloud.get("usage") or {}).get("balance"),
                    preferences=collect_preferences(),
                )
                if not allowed:
                    return {
                        "ok": False,
                        "requires_confirmation": True,
                        "gate": gate,
                        "error": "预算守卫拦截：" + "；".join(gate["reasons"]),
                    }

        _invalidate_accounts_cache()
        try:
            return job_manager.start_job(
                code=str(args.get("code") or ""),
                target=target,
                session=session,
                accelerator=accelerator,
                high_mem=high_mem,
                auto_create=bool(args.get("auto_create", True)),
                auto_stop=bool(args.get("auto_stop", False)),
                timeout=float(args.get("timeout") or 300.0),
                account=account,
                confirmed=confirmed,
                pull_artifacts=args.get("pull_artifacts"),
                local_artifact_dir=str(args.get("local_artifact_dir") or ""),
            )
        except BudgetGateError as bg_exc:
            return {
                "ok": False,
                "requires_confirmation": True,
                "gate": bg_exc.gate,
                "error": str(bg_exc),
            }
    if action == "enqueue":
        return job_manager.enqueue(str(args.get("job_id") or ""), str(args.get("code") or ""))
    if action == "dequeue":
        return job_manager.dequeue(str(args.get("job_id") or ""), str(args.get("item_id") or ""))
    if action == "poll":
        return job_manager.get_job_view(str(args.get("job_id") or ""))
    if action == "interrupt":
        return job_manager.interrupt_job(str(args.get("job_id") or ""))
    if action == "active":
        return {"ok": True, "status": "ok", "job": job_manager.get_recoverable_job_view()}
    if action == "dismiss":
        return job_manager.dismiss_job(str(args.get("job_id") or ""))
    raise ValueError(f"未知的控制台任务操作：{action}")


def _dispatch_web_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name in {"get_pilot_status", "open_colab_pilot"}:
        return collect_snapshot(
            refresh_pricing=bool(args.get("refresh_pricing", False)),
            check_update=bool(args.get("check_update", False)),
            account=str(args.get("account") or ""),
            all_accounts=bool(args.get("all_accounts", False)),
        )
    if name == "recommend_compute":
        return _do_recommend(args)
    if name == "create_colab_runtime":
        return _do_create_runtime(args)
    if name == "stop_colab_runtime":
        acc = str(args.get("account") or "").strip()
        endpoint = str(args.get("endpoint_or_name") or "").strip()
        if not acc or not endpoint or endpoint.lower() == "all":
            raise ValueError("面板停机需要具体账号和实例")
        res = colab_manager.stop_runtime(
            endpoint,
            account=acc,
            guarded=True,
            force=args.get("force") is True,
        )
        _invalidate_accounts_cache()
        return {"ok": True, **res, "snapshot": collect_snapshot()}
    if name == "restart_colab_kernel":
        return colab_manager.restart_kernel(str(args.get("session") or ""), account=str(args.get("account") or ""))
    if name == "restart_local_kernel":
        res = _restart_local_kernel(session=str(args.get("session") or "local"))
        return {"ok": True, **res, "snapshot": collect_snapshot()}
    if name == "interrupt_colab_kernel":
        return colab_manager.interrupt_kernel(str(args.get("session") or ""), account=str(args.get("account") or ""))
    if name == "inspect_colab_runtime":
        return {"ok": True, **colab_manager.probe_runtime_specs(str(args.get("session") or ""), account=str(args.get("account") or ""))}
    if name == "run_pilot_code":
        return _do_run_code(args)
    if name == "colab_list_files":
        return cloud_sync.list_files(str(args.get("path") or "/content"), str(args.get("session") or ""), str(args.get("account") or ""))
    if name == "colab_upload_file":
        try:
            return cloud_sync.upload_file(
                local_path=str(args.get("local_path") or ""),
                remote_path=str(args.get("remote_path") or ""),
                use_gitignore=bool(args.get("use_gitignore", True)),
                incremental=bool(args.get("incremental", True)),
                auto_create=False,
                delete_extraneous=bool(args.get("delete_extraneous", False)),
                confirmed=bool(args.get("confirmed", False)),
                session=str(args.get("session") or ""),
                account=str(args.get("account") or ""),
            )
        except BudgetGateError as bg_exc:
            return {"ok": False, "requires_confirmation": True, "gate": bg_exc.gate, "error": str(bg_exc)}
    if name == "colab_download_file":
        return cloud_sync.download_file(
            remote_path=str(args.get("remote_path") or ""),
            local_path=str(args.get("local_path") or ""),
            session=str(args.get("session") or ""),
            account=str(args.get("account") or ""),
            overwrite=bool(args.get("overwrite", False)),
        )
    if name == "colab_delete_file":
        return cloud_sync.delete_file(str(args.get("remote_path") or ""), str(args.get("session") or ""), str(args.get("account") or ""))
    if name == "app_update_settings":
        return _do_update_settings(args)
    if name == "app_colab_auth":
        return _do_auth_action(args)
    if name == "app_console_job":
        return _do_console_job(args)
    if name == "app_upload_file":
        return cloud_sync.upload_bytes(
            filename=str(args.get("filename") or "upload.bin"),
            data_b64=str(args.get("data_b64") or ""),
            remote_dir=str(args.get("remote_dir") or "/content"),
            session=str(args.get("session") or ""),
            account=str(args.get("account") or ""),
        )
    raise ValueError(f"不支持的面板调用工具：{name}")


web_bridge = LocalWebBridge(html_provider=dashboard_html, tool_dispatcher=_dispatch_web_tool)


# --- MCP Tool Registry (20 Agent tools + 4 App tools) ---


@mcp.tool(
    name="open_colab_pilot",
    title="打开 ColabPilot 云算领航",
    description="打开 ColabPilot 云算领航可视化工作台面板（展示本机 RTX 显卡遥测、多 Google 账号算力余额、90 天 FIFO 过期追踪、跨账号防忘关机、智能选卡模拟器、流式控制台与云端文件浏览器）。",
    meta=PANE_META,
)
async def open_colab_pilot() -> types.CallToolResult:
    if CLI_CLIENT:
        return await open_web_dashboard()
    snap = await asyncio.to_thread(collect_snapshot)
    return _status_result(snap)


@mcp.tool(
    name="open_web_dashboard",
    title="在浏览器打开云算领航工作台",
    description="按需启动本机 127.0.0.1 鉴权 Web 桥接并在浏览器打开 ColabPilot 可视化工作台（适用于 Claude Code、Codex、T3 Code 等终端或编辑器）。",
    meta=MODEL_AND_APP_META,
)
async def open_web_dashboard(open_browser: bool = True) -> types.CallToolResult:
    if CLI_CLIENT:
        if not open_browser:
            return _err_result("CLI 模式不返回带访问令牌的链接。请在本机请求打开工作台。")
        result = await asyncio.to_thread(web_bridge.open_in_browser, True)
        if not result.get("opened"):
            return _err_result("未能打开本机浏览器，请从桌面版进入工作台。")
        return _ok_result("已请求在本机浏览器打开 ColabPilot。", {"ok": True, "opened": True})
    res = await asyncio.to_thread(web_bridge.open_in_browser, open_browser)
    return _ok_result(f"ColabPilot 浏览器工作台已就绪：{res['url']} (自动打开={res['opened']})", res)


@mcp.tool(
    name="get_pilot_status",
    title="查询本机与云端混合算力状态",
    description="查询本机 NVIDIA 显卡实时显存/负载/温度/进程，以及 Google Colab 算力余额、消耗速率、90 天过期推算、各机型费率与活跃实例。支持 refresh_pricing=True 刷新远端费率、check_update=True 检查更新、account 指定账号、all_accounts=True 扫描全部已绑定账号。",
    meta=MODEL_AND_APP_META,
)
async def get_pilot_status(
    refresh_pricing: bool = False,
    check_update: bool = False,
    account: str = "",
    all_accounts: bool = False,
) -> types.CallToolResult:
    snap = await asyncio.to_thread(collect_snapshot, refresh_pricing, check_update, account, all_accounts)
    return _status_result(snap)


@mcp.tool(
    name="recommend_compute",
    title="混合算力智能选卡推荐",
    description="根据任务类型、预估显存（或模型参数量与精度）、预估耗时与 BF16 需求，结合本机 RTX 实时空闲显存与所有已绑定 Colab 账号余额/临期额度，推荐本机（0 CU）或最优 Colab 账号与机型。",
    meta=MODEL_AND_APP_META,
)
async def recommend_compute(
    task_type: str = "general",
    estimated_vram_gb: Optional[float] = None,
    estimated_minutes: float = 10.0,
    model_size_b: Optional[float] = None,
    precision: str = "bf16",
    requires_cuda: bool = True,
    requires_bf16: bool = False,
    prefer_local: bool = False,
    high_mem: bool = False,
    account: str = "",
) -> types.CallToolResult:
    res = await asyncio.to_thread(
        _do_recommend,
        {
            "task_type": task_type,
            "estimated_vram_gb": estimated_vram_gb,
            "estimated_minutes": estimated_minutes,
            "model_size_b": model_size_b,
            "precision": precision,
            "requires_cuda": requires_cuda,
            "requires_bf16": requires_bf16,
            "prefer_local": prefer_local,
            "high_mem": high_mem,
            "account": account,
        },
    )
    rec = res["recommendation"]
    acc_txt = f" | 推荐账号: {rec['recommended_account']}" if rec.get("recommended_account") else ""
    txt = (
        f"推荐目标: {rec['target']} ({rec.get('accelerator')}){acc_txt} | 需求显存: {rec['required_vram_gb']} GB ({rec['vram_source']}) "
        f"| 预计耗时: {rec['estimated_minutes']} 分钟 | 预计消耗: {rec.get('estimated_cost_cu')} CU | 需用户确认: {rec['approval_required']}\n"
        + "\n".join(f"- {r}" for r in rec.get("reasons") or [])
    )
    if rec.get("approval_reasons"):
        txt += "\n预算闸门:\n" + "\n".join(f"- {r}" for r in rec["approval_reasons"])
    return _ok_result(txt, res)


@mcp.tool(
    name="set_billing_day",
    title="设置自然月算力发放日与额度",
    description="设置指定或当前账号的自然月同号算力发放日（1~31，传 0 清除改为自动检测）与每月发放 CU 额度（如 100 / 200 / 500）。",
    meta=MODEL_AND_APP_META,
)
async def set_billing_day(
    day_of_month: int,
    monthly_grant_units: int = 0,
    account: str = "",
) -> types.CallToolResult:
    try:
        settings_now = load_settings()
        aid = resolve_account_id(settings_now, account, strict=bool(account.strip()))
        info = await asyncio.to_thread(set_account_billing, day_of_month, monthly_grant_units, aid)
        _invalidate_accounts_cache(aid)
        return _ok_result(
            f"已更新账号 {aid or 'default'} 账单周期：发放日={info['billing_day']}，每月额度={info['monthly_grant_units']} CU，下次发放={info['next_renewal_date']}",
            {"ok": True, "account_id": aid, "renewal": info},
        )
    except Exception as exc:
        return _err_result(f"设置发放日失败：{exc}")


@mcp.tool(
    name="create_colab_runtime",
    title="创建 Colab 云端实例",
    description="创建 CPU / T4 / L4 / G4 / A100 / H100 / V5E1 / V6E1 云端实例（支持高内存、预设工作目录、uv 预装依赖、环境变量、开机初始化脚本、自动硬件探针与服务端高价卡预算闸门）。",
    meta=MODEL_AND_APP_META,
)
async def create_colab_runtime(
    accelerator: str = "CPU",
    name: str = "",
    high_mem: bool = False,
    init_kernel: bool = True,
    work_dir: str = "",
    packages: Optional[list[str]] = None,
    env: Optional[dict[str, str]] = None,
    startup_code: str = "",
    estimated_minutes: Optional[float] = None,
    confirmed: bool = False,
    account: str = "",
    ctx: Optional[Context] = None,
) -> types.CallToolResult:
    await _report_progress(ctx, 0.1, 1.0, f"正在向 Google Colab 申请 {accelerator} 实例…")
    try:
        res = await asyncio.to_thread(
            _do_create_runtime,
            {
                "accelerator": accelerator,
                "name": name,
                "high_mem": high_mem,
                "init_kernel": init_kernel,
                "work_dir": work_dir,
                "packages": packages,
                "env": env,
                "startup_code": startup_code,
                "estimated_minutes": estimated_minutes,
                "confirmed": confirmed,
                "account": account,
            },
        )
        if res.get("requires_confirmation"):
            await _report_progress(ctx, 1.0, 1.0, "预算守卫等待用户确认")
            return _ok_result(res["message"], res)
        await _report_progress(ctx, 1.0, 1.0, f"实例 {res['session']} 已就绪")
        return _ok_result(
            f"已创建 Colab {res['hardware']} 实例 '{res['session']}' ({res['endpoint']})，网页直连：{res['web_url']}",
            res,
        )
    except Exception as exc:
        return _err_result(f"创建实例失败：{exc}")


@mcp.tool(
    name="inspect_colab_runtime",
    title="探针检测活跃实例硬件",
    description="实时探测活跃 Colab 实例的真实 GPU 型号、显存占用/利用率/温度、系统内存、vCPU、/content 磁盘与 Python/CUDA/PyTorch 版本。",
    meta=MODEL_AND_APP_META,
)
async def inspect_colab_runtime(session: str = "", account: str = "") -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(colab_manager.probe_runtime_specs, session, account)
        return _ok_result(f"实例 {res['session']} ({res['hardware']}) 硬件实测：{res['specs']}", {"ok": True, **res})
    except Exception as exc:
        return _err_result(f"硬件探针检测失败：{exc}")


@mcp.tool(
    name="restart_colab_kernel",
    title="重启远程 Python 内核",
    description="重启活跃 Colab 实例的 Python 内核以清空显存与内存，不销毁云端服务器。",
    meta=MODEL_AND_APP_META,
)
async def restart_colab_kernel(session: str = "", account: str = "") -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(colab_manager.restart_kernel, session, account)
        return _ok_result(f"已重启实例 {res['session']} ({res['endpoint']}) 的 Python 内核。", res)
    except Exception as exc:
        return _err_result(f"重启内核失败：{exc}")


@mcp.tool(
    name="restart_local_kernel",
    title="重启本机常驻 Python 内核",
    description="重启本机常驻有状态 Python 内核并清理其子进程树，彻底释放本机 RTX 显卡显存与系统内存。",
    meta=MODEL_AND_APP_META,
)
async def restart_local_kernel(session: str = "local") -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(_restart_local_kernel, session)
        return _ok_result(f"已重启本机常驻 Python 内核 ({session})，变量与本机显存已释放。", {"ok": True, **res})
    except Exception as exc:
        return _err_result(f"重启本机内核失败：{exc}")


@mcp.tool(
    name="interrupt_colab_kernel",
    title="中断远程内核当前任务",
    description="向正在运行的 Colab 远程内核发送 KeyboardInterrupt 中断长任务，保留已加载的变量与模型权重。",
    meta=MODEL_AND_APP_META,
)
async def interrupt_colab_kernel(session: str = "", account: str = "") -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(colab_manager.interrupt_kernel, session, account)
        return _ok_result(f"已向实例 {res['session']} (kernel={res['kernel_id']}) 发送中断信号。", res)
    except Exception as exc:
        return _err_result(f"中断内核失败：{exc}")


@mcp.tool(
    name="stop_colab_runtime",
    title="关闭并释放云端服务器",
    description="关闭并释放指定 Colab 实例（Claude Code 和 Codex 必须指定 account 与具体 endpoint，其他客户端可传 all），立即停止计算单元计费并返回最新余额与消耗速率。",
    meta=MODEL_AND_APP_META,
)
async def stop_colab_runtime(
    endpoint_or_name: str = "",
    account: str = "",
    guarded: bool = False,
    force: bool = False,
) -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(
            colab_manager.stop_runtime,
            endpoint_or_name,
            account,
            guarded=bool(CLI_CLIENT) or guarded,
            force=force,
        )
    except Exception as exc:
        return _err_result(f"释放实例失败：{exc}")

    _invalidate_accounts_cache()
    # The stop is complete. A failed follow-up read must not turn it into a failed stop.
    try:
        cloud, _, _ = await asyncio.to_thread(
            collect_cloud_and_accounts, False, res.get("account_id") or account, False
        )
        usage = cloud.get("usage") or {}
    except Exception:
        usage = {}
    rate = _cu_number(usage.get("burn_rate_hourly")) if usage.get("usage_known", True) else None
    balance = _cu_number(usage.get("balance"))
    rate_text = f"{rate:.2f} CU/hr" if rate is not None else "未知，请复核计费状态"
    balance_text = f"{balance:.2f} CU" if balance is not None else "未知"
    names = ", ".join(f"{x['hardware']}({x['endpoint']})" for x in (res.get("stopped") or [])) or "无"
    return _ok_result(
        f"已释放实例: {names} | 最新余额: {balance_text} | 当前消耗速率: {rate_text}",
        {"ok": True, **res, "balance": balance, "burn_rate_hourly": rate, "usage_known": rate is not None},
    )


@mcp.tool(
    name="get_colab_web_url",
    title="获取 Colab 网页挂载链接",
    description="获取在浏览器直接挂载到同一台运行中 Colab VM 的网页链接，不会重复创建新实例。",
    meta=MODEL_AND_APP_META,
)
async def get_colab_web_url(session: str = "", account: str = "") -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(colab_manager.get_web_url, session, account)
        return _ok_result(res["web_url"], res)
    except Exception as exc:
        return _err_result(f"获取网页链接失败：{exc}")


@mcp.tool(
    name="run_pilot_code",
    title="执行本地或云端 Python 代码",
    description="在 target='auto'（自动混合路由）、'local'（本机 RTX 零成本）或 'colab'（云端，支持指定 T4/L4/A100 与多账号）运行 Python/IPython 代码或本地 .py 脚本。支持 !shell 魔法、图表自动保存与一次性任务 auto_stop=True。",
    meta=MODEL_AND_APP_META,
)
async def run_pilot_code(
    code: str = "",
    file_path: str = "",
    target: str = "auto",
    session: str = "",
    accelerator: str = "",
    high_mem: bool = False,
    task_type: str = "general",
    estimated_vram_gb: Optional[float] = None,
    estimated_minutes: float = 10.0,
    model_size_b: Optional[float] = None,
    precision: str = "bf16",
    requires_cuda: bool = True,
    requires_bf16: bool = False,
    prefer_local: bool = False,
    auto_create: bool = True,
    auto_stop: bool = False,
    confirmed: bool = False,
    timeout: int = 180,
    cwd: str = "",
    python_bin: str = "",
    stateful: bool = True,
    save_images_dir: str = "",
    pull_artifacts: Optional[list[str]] = None,
    local_artifact_dir: str = "",
    env: Optional[dict[str, str]] = None,
    account: str = "",
    ctx: Optional[Context] = None,
) -> types.CallToolResult:
    await _report_progress(ctx, 0.1, 1.0, f"正在调度并执行代码（target={target}）…")
    try:
        res = await asyncio.to_thread(
            _do_run_code,
            {
                "code": code,
                "file_path": file_path,
                "target": target,
                "session": session,
                "accelerator": accelerator,
                "high_mem": high_mem,
                "task_type": task_type,
                "estimated_vram_gb": estimated_vram_gb,
                "estimated_minutes": estimated_minutes,
                "model_size_b": model_size_b,
                "precision": precision,
                "requires_cuda": requires_cuda,
                "requires_bf16": requires_bf16,
                "prefer_local": prefer_local,
                "auto_create": auto_create,
                "auto_stop": auto_stop,
                "confirmed": confirmed,
                "timeout": timeout,
                "cwd": cwd,
                "python_bin": python_bin,
                "stateful": stateful,
                "save_images_dir": save_images_dir,
                "pull_artifacts": pull_artifacts,
                "local_artifact_dir": local_artifact_dir,
                "env": env,
                "account": account,
            },
        )
        if res.get("requires_confirmation"):
            await _report_progress(ctx, 1.0, 1.0, "预算守卫等待用户确认")
            return _ok_result(res.get("message") or "需要用户确认后执行", res)
        await _report_progress(ctx, 1.0, 1.0, f"代码执行结束（ok={res.get('ok')}）")
        pulled_cnt = len(res.get("pulled_artifacts") or [])
        pulled_tag = f" [已拉回 {pulled_cnt} 个产物]" if pulled_cnt else ""
        parts = [
            f"[{res.get('target')}:{res.get('hardware')}] ok={res.get('ok')} ({res.get('elapsed_seconds')}s)"
            + pulled_tag
            + (" [已自动关机]" if res.get("auto_stopped") else "")
        ]
        if res.get("stdout"):
            parts.append(res["stdout"].rstrip())
        if res.get("display"):
            parts.append(res["display"].rstrip())
        if res.get("stderr"):
            parts.append(f"STDERR:\n{res['stderr'].rstrip()}")
        for err in res.get("errors") or []:
            parts.append(f"ERROR {err.get('ename')}: {err.get('evalue')}\n{err.get('traceback', '')}")
        return _ok_result("\n".join(parts), res)
    except Exception as exc:
        return _err_result(f"代码执行失败：{exc}")


@mcp.tool(
    name="run_pilot_shell",
    title="执行本地或云端 Shell 命令",
    description="在本机（target='local'）或 Colab VM（target='colab'）直接执行 Shell 命令并返回退出码与输出。",
    meta=MODEL_AND_APP_META,
)
async def run_pilot_shell(
    command: str,
    target: Literal["local", "colab"] = "colab",
    cwd: str = "",
    session: str = "",
    accelerator: str = "",
    high_mem: bool = False,
    auto_create: bool = True,
    auto_stop: bool = False,
    confirmed: bool = False,
    timeout: int = 180,
    pull_artifacts: Optional[list[str]] = None,
    local_artifact_dir: str = "",
    account: str = "",
) -> types.CallToolResult:
    try:
        if target == "local":
            res = await asyncio.to_thread(execute_local_shell, command, cwd, float(timeout))
        else:
            cloud, _, _ = await asyncio.to_thread(collect_cloud_and_accounts, False, account, False)
            active = cloud.get("assignments") or []
            eff_acc = accelerator.upper() if accelerator else str(collect_preferences().get("default_accelerator", "T4"))
            reuses = bool(
                (session and any(a["name"] == session or a["endpoint"] == session for a in active))
                or (accelerator and any(a["hardware"] == eff_acc for a in active))
                or (not session and not accelerator and active)
            )
            if not reuses:
                allowed, gate = check_budget_gate(
                    accelerator=eff_acc,
                    high_mem=high_mem,
                    estimated_minutes=15.0,
                    confirmed=confirmed,
                    cloud_catalog=cloud["catalog"],
                    balance_cu=(cloud.get("usage") or {}).get("balance"),
                    preferences=collect_preferences(),
                )
                if not allowed:
                    return _ok_result(
                        "预算闸门拦截：" + "；".join(gate["reasons"]),
                        {"ok": False, "requires_confirmation": True, "gate": gate},
                    )
            _invalidate_accounts_cache(cloud.get("account_id"))
            res = await asyncio.to_thread(
                cloud_executor.run_shell,
                command=command,
                cwd=cwd,
                session=session,
                accelerator=accelerator or eff_acc,
                high_mem=high_mem,
                auto_create=auto_create,
                auto_stop=auto_stop,
                timeout=float(timeout),
                account=account,
                pull_artifacts=pull_artifacts,
                local_artifact_dir=local_artifact_dir,
                confirmed=confirmed,
            )
        txt = f"[{res['target']}:{res['hardware']}] exit={res['exit_code']} ({res['elapsed_seconds']}s)\n{res.get('stdout', '')}"
        if res.get("stderr"):
            txt += f"\nSTDERR:\n{res['stderr']}"
        return _ok_result(txt.strip(), res)
    except BudgetGateError as bg_exc:
        return _ok_result(
            "预算闸门拦截：" + str(bg_exc),
            {"ok": False, "requires_confirmation": True, "gate": bg_exc.gate},
        )
    except Exception as exc:
        return _err_result(f"命令执行失败：{exc}")


@mcp.tool(
    name="run_pilot_notebook",
    title="在本机或 Colab 逐 Cell 执行本地 Notebook",
    description="在 target='colab'（云端）、'local'（本机常驻内核零成本）或 'auto'（自动选卡）逐 Cell 运行本地 .ipynb 文件并将输出与图表写回原文件，支持 pull_artifacts 关机前拉回产物与 auto_stop=True 跑完即关机。",
    meta=MODEL_AND_APP_META,
)
async def run_pilot_notebook(
    notebook_path: str,
    target: Literal["colab", "local", "auto"] = "colab",
    output_path: str = "",
    in_place: bool = True,
    cell_indices: Optional[list[int]] = None,
    stop_on_error: bool = True,
    session: str = "",
    accelerator: str = "",
    high_mem: bool = False,
    auto_create: bool = True,
    auto_stop: bool = False,
    confirmed: bool = False,
    timeout: int = 300,
    cwd: str = "",
    python_bin: str = "",
    save_images_dir: str = "",
    pull_artifacts: Optional[list[str]] = None,
    local_artifact_dir: str = "",
    account: str = "",
    ctx: Optional[Context] = None,
) -> types.CallToolResult:
    await _report_progress(ctx, 0.1, 1.0, f"正在准备执行 Notebook：{Path(notebook_path).name}（target={target}）…")
    try:
        eff_target = target.strip().lower()
        if eff_target == "auto":
            if session:
                eff_target = "colab"
            else:
                rec = (await asyncio.to_thread(_do_recommend, {"account": account, "estimated_minutes": 15.0}))["recommendation"]
                if rec["target"] == "local":
                    eff_target = "local"
                elif rec["target"] == "colab":
                    if rec["approval_required"] and not confirmed:
                        await _report_progress(ctx, 1.0, 1.0, "预算守卫等待用户确认")
                        return _ok_result(
                            "混合路由触发预算确认闸门：" + "；".join(rec.get("approval_reasons") or []),
                            {"ok": False, "requires_confirmation": True, "routing": rec},
                        )
                    eff_target = "colab"
                    accelerator = accelerator or str(rec.get("accelerator") or "T4")
                    high_mem = bool(rec.get("high_mem", high_mem))
                    if not account and rec.get("recommended_account"):
                        account = str(rec["recommended_account"])
                else:
                    return _err_result("；".join(rec.get("reasons") or ["无法自动调度该 Notebook"]))

        if eff_target == "local":
            await _report_progress(ctx, 0.3, 1.0, "正在本机常驻内核逐 Cell 执行 Notebook…")
            res = await asyncio.to_thread(
                execute_local_notebook,
                notebook_path=notebook_path,
                output_path=output_path,
                in_place=in_place,
                cell_indices=cell_indices,
                stop_on_error=stop_on_error,
                timeout=float(timeout),
                save_images_dir=save_images_dir,
                cwd=cwd,
                python_bin=python_bin,
                session=session or "local",
            )
            await _report_progress(ctx, 1.0, 1.0, f"本机 Notebook 执行完成（{res['executed_cells']} 个 Cell）")
            return _ok_result(
                f"Notebook 本机执行完成 (LOCAL_GPU, 0 CU): 共运行 {res['executed_cells']} 个 Cell, ok={res['ok']}",
                res,
            )

        cloud, _, _ = await asyncio.to_thread(collect_cloud_and_accounts, False, account, False)
        active = cloud.get("assignments") or []
        eff_acc = accelerator.upper() if accelerator else str(collect_preferences().get("default_accelerator", "T4"))
        reuses = bool(
            (session and any(a["name"] == session or a["endpoint"] == session for a in active))
            or (accelerator and any(a["hardware"] == eff_acc for a in active))
            or (not session and not accelerator and active)
        )
        if not reuses:
            allowed, gate = check_budget_gate(
                accelerator=eff_acc,
                high_mem=high_mem,
                estimated_minutes=20.0,
                confirmed=confirmed,
                cloud_catalog=cloud["catalog"],
                balance_cu=(cloud.get("usage") or {}).get("balance"),
                preferences=collect_preferences(),
            )
            if not allowed:
                await _report_progress(ctx, 1.0, 1.0, "预算守卫等待用户确认")
                return _ok_result(
                    "预算闸门拦截：" + "；".join(gate["reasons"]),
                    {"ok": False, "requires_confirmation": True, "gate": gate},
                )
        await _report_progress(ctx, 0.3, 1.0, "正在云端逐 Cell 执行 Notebook…")
        _invalidate_accounts_cache(cloud.get("account_id"))
        res = await asyncio.to_thread(
            cloud_executor.run_notebook,
            notebook_path=notebook_path,
            output_path=output_path,
            in_place=in_place,
            cell_indices=cell_indices,
            stop_on_error=stop_on_error,
            session=session,
            accelerator=accelerator or eff_acc,
            high_mem=high_mem,
            auto_create=auto_create,
            auto_stop=auto_stop,
            timeout=float(timeout),
            save_images_dir=save_images_dir,
            account=account,
            pull_artifacts=pull_artifacts,
            local_artifact_dir=local_artifact_dir,
            confirmed=confirmed,
        )
        await _report_progress(ctx, 1.0, 1.0, f"Notebook 执行完成（{res['executed_cells']} 个 Cell）")
        return _ok_result(
            f"Notebook 执行完成 ({res['hardware']}): 共运行 {res['executed_cells']} 个 Cell, ok={res['ok']}, 自动关机={res['auto_stopped']}",
            res,
        )
    except BudgetGateError as bg_exc:
        await _report_progress(ctx, 1.0, 1.0, "预算守卫等待用户确认")
        return _ok_result(
            "预算闸门拦截：" + str(bg_exc),
            {"ok": False, "requires_confirmation": True, "gate": bg_exc.gate},
        )
    except Exception as exc:
        return _err_result(f"Notebook 执行失败：{exc}")


@mcp.tool(
    name="install_colab_packages",
    title="在云端 VM 安装 Python 依赖",
    description="在 Colab VM 上优先使用 uv（回退 pip）安装 Python 包列表或上传本地 requirements.txt 原生安装（内置预算闸门保护）。",
    meta=MODEL_AND_APP_META,
)
async def install_colab_packages(
    packages: Optional[list[str]] = None,
    requirements_file: str = "",
    session: str = "",
    accelerator: str = "",
    high_mem: bool = False,
    auto_create: bool = True,
    confirmed: bool = False,
    timeout: int = 300,
    account: str = "",
    ctx: Optional[Context] = None,
) -> types.CallToolResult:
    await _report_progress(ctx, 0.1, 1.0, "正在 Colab 云端安装 Python 依赖…")
    try:
        res = await asyncio.to_thread(
            cloud_executor.install_packages,
            packages=packages or [],
            requirements_file=requirements_file,
            session=session,
            accelerator=accelerator,
            high_mem=high_mem,
            auto_create=auto_create,
            timeout=float(timeout),
            account=account,
            confirmed=confirmed,
        )
        await _report_progress(ctx, 1.0, 1.0, f"依赖安装结束（ok={res['ok']}）")
        return _ok_result(f"依赖安装完成 ok={res['ok']} ({res['session']}, {res['elapsed_seconds']}s)", res)
    except BudgetGateError as bg_exc:
        await _report_progress(ctx, 1.0, 1.0, "预算守卫等待用户确认")
        return _ok_result(
            "预算闸门拦截：" + str(bg_exc),
            {"ok": False, "requires_confirmation": True, "gate": bg_exc.gate, "message": str(bg_exc)},
        )
    except Exception as exc:
        return _err_result(f"安装依赖失败：{exc}")


@mcp.tool(
    name="colab_list_files",
    title="列出云端目录文件",
    description="列出 Colab VM 上 /content 或任意目录的文件与子文件夹。",
    meta=MODEL_AND_APP_META,
)
async def colab_list_files(path: str = "/content", session: str = "", account: str = "") -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(cloud_sync.list_files, path, session, account)
        lines = [f"[{'DIR' if it['type'] == 'directory' else 'FILE'}] {it['path']} ({it.get('size') or 0} B)" for it in res["items"]]
        return _ok_result("\n".join(lines) or f"{res['path']} 目录为空", res)
    except Exception as exc:
        return _err_result(f"读取目录失败：{exc}")


@mcp.tool(
    name="colab_upload_file",
    title="分块上传文件或按哈希增量同步项目到云端",
    description="按 4 MB 分块流式上传本地大文件，或按 SHA-256 清单与 gitignore 规则增量同步整个代码仓库到 Colab（默认 incremental=True 仅上传新增或修改的文件）。",
    meta=MODEL_AND_APP_META,
)
async def colab_upload_file(
    local_path: str,
    remote_path: str = "",
    use_gitignore: bool = True,
    incremental: bool = True,
    delete_extraneous: bool = False,
    extra_excludes: Optional[list[str]] = None,
    max_file_mb: float = 250.0,
    session: str = "",
    accelerator: str = "",
    high_mem: bool = False,
    auto_create: bool = True,
    confirmed: bool = False,
    account: str = "",
    ctx: Optional[Context] = None,
) -> types.CallToolResult:
    await _report_progress(ctx, 0.1, 1.0, f"正在同步 {Path(local_path).name} 到 Colab 云端…")
    try:
        res = await asyncio.to_thread(
            cloud_sync.upload_file,
            local_path=local_path,
            remote_path=remote_path,
            use_gitignore=use_gitignore,
            incremental=incremental,
            delete_extraneous=delete_extraneous,
            extra_excludes=extra_excludes,
            max_file_mb=max_file_mb,
            session=session,
            accelerator=accelerator,
            high_mem=high_mem,
            auto_create=auto_create,
            confirmed=confirmed,
            account=account,
        )
        await _report_progress(ctx, 1.0, 1.0, f"已同步 {res['uploaded_files']} 个文件至 {res['remote_path']}")
        unchanged = res.get("unchanged_files")
        skip_txt = f"，跳过 {unchanged} 个未修改文件" if unchanged else ""
        return _ok_result(
            f"已同步 {res['uploaded_files']} 个文件 ({res['size_bytes']} B){skip_txt} -> {res['remote_path']} ({res['session']})",
            res,
        )
    except BudgetGateError as bg_exc:
        await _report_progress(ctx, 1.0, 1.0, "预算守卫等待用户确认")
        return _ok_result(
            "预算闸门拦截：" + str(bg_exc),
            {"ok": False, "requires_confirmation": True, "gate": bg_exc.gate, "message": str(bg_exc)},
        )
    except Exception as exc:
        return _err_result(f"上传失败：{exc}")


@mcp.tool(
    name="colab_download_file",
    title="下载云端文件或目录到本地",
    description="将 Colab 云端单文件或整个文件夹打包下载到本地（local_path 留空时默认保存到本机 Downloads 目录）。",
    meta=MODEL_AND_APP_META,
)
async def colab_download_file(
    remote_path: str,
    local_path: str = "",
    session: str = "",
    account: str = "",
    overwrite: bool = False,
) -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(
            cloud_sync.download_file,
            remote_path,
            local_path,
            session,
            account,
            overwrite,
        )
        return _ok_result(f"已下载 {res['remote_path']} -> {res['local_path']} ({res['size_bytes']} B)", res)
    except Exception as exc:
        return _err_result(f"下载失败：{exc}")


@mcp.tool(
    name="colab_delete_file",
    title="删除云端文件或目录",
    description="删除 Colab VM 上的指定文件或子目录（禁止删除 /content 根目录）。",
    meta=MODEL_AND_APP_META,
)
async def colab_delete_file(remote_path: str, session: str = "", account: str = "") -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(cloud_sync.delete_file, remote_path, session, account)
        return _ok_result(f"已删除云端路径 {res['deleted']} ({res['session']})", res)
    except Exception as exc:
        return _err_result(f"删除失败：{exc}")


# --- Workbench Internal App Tools ---


@mcp.tool(
    name="app_update_settings",
    title="更新 ColabPilot 偏好与成本守卫设置",
    description="工作台内部工具：更新轮询间隔、默认机型、发放日与月度额度、本地显存余量、闲置预警与自动停机看门狗、低余额阈值、远端费率源与缓存重置。",
    meta=APP_ONLY_META,
)
async def app_update_settings(
    poll_interval_seconds: Optional[int] = None,
    default_accelerator: Optional[str] = None,
    billing_day: Optional[int] = None,
    monthly_grant_units: Optional[int] = None,
    local_vram_margin_gb: Optional[float] = None,
    max_local_minutes: Optional[int] = None,
    auto_approve_max_minutes: Optional[int] = None,
    auto_approve_max_cu: Optional[float] = None,
    idle_alert_minutes: Optional[int] = None,
    idle_auto_stop_minutes: Optional[int] = None,
    low_balance_threshold: Optional[float] = None,
    console_history_limit: Optional[int] = None,
    auto_check_updates: Optional[bool] = None,
    pricing_url: Optional[str] = None,
    local_python_path: Optional[str] = None,
    auto_failover_gpu: Optional[bool] = None,
    dismiss_update_version: Optional[str] = None,
    clear_history: bool = False,
    clear_watchdog_events: bool = False,
    clear_pricing_cache: bool = False,
    clear_observed_rates: bool = False,
    account: str = "",
) -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(
            _do_update_settings,
            {
                "poll_interval_seconds": poll_interval_seconds,
                "default_accelerator": default_accelerator,
                "billing_day": billing_day,
                "monthly_grant_units": monthly_grant_units,
                "local_vram_margin_gb": local_vram_margin_gb,
                "max_local_minutes": max_local_minutes,
                "auto_approve_max_minutes": auto_approve_max_minutes,
                "auto_approve_max_cu": auto_approve_max_cu,
                "idle_alert_minutes": idle_alert_minutes,
                "idle_auto_stop_minutes": idle_auto_stop_minutes,
                "low_balance_threshold": low_balance_threshold,
                "console_history_limit": console_history_limit,
                "auto_check_updates": auto_check_updates,
                "pricing_url": pricing_url,
                "local_python_path": local_python_path,
                "auto_failover_gpu": auto_failover_gpu,
                "dismiss_update_version": dismiss_update_version,
                "clear_history": clear_history,
                "clear_watchdog_events": clear_watchdog_events,
                "clear_pricing_cache": clear_pricing_cache,
                "clear_observed_rates": clear_observed_rates,
                "account": account,
            },
        )
        return _ok_result("设置已保存", res)
    except Exception as exc:
        return _err_result(f"保存设置失败：{exc}")


@mcp.tool(
    name="app_colab_auth",
    title="多账号 Google OAuth 管理",
    description="工作台内部工具：发起授权、完成授权、切换当前账号、修改账号备注或退出移除账号。",
    meta=APP_ONLY_META,
)
async def app_colab_auth(
    action: Literal["begin", "complete", "switch", "rename", "sign_out"],
    code: str = "",
    account: str = "",
    label: str = "",
) -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(
            _do_auth_action,
            {"action": action, "code": code, "account": account, "label": label},
        )
        return _ok_result(f"账号操作 {action} 成功", res)
    except Exception as exc:
        return _err_result(f"账号操作失败：{exc}")


@mcp.tool(
    name="app_console_job",
    title="异步流式控制台任务",
    description="工作台内部工具：启动、排队、移除待执行步骤、轮询或中断本地/云端流式代码执行任务。",
    meta=APP_ONLY_META,
)
async def app_console_job(
    action: Literal["start", "poll", "interrupt", "active", "dismiss", "enqueue", "dequeue"],
    code: str = "",
    job_id: str = "",
    target: str = "colab",
    session: str = "",
    accelerator: str = "",
    high_mem: bool = False,
    auto_create: bool = True,
    auto_stop: bool = False,
    confirmed: bool = False,
    timeout: int = 300,
    pull_artifacts: Optional[list[str]] = None,
    local_artifact_dir: str = "",
    account: str = "",
    item_id: str = "",
) -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(
            _do_console_job,
            {
                "action": action,
                "code": code,
                "job_id": job_id,
                "item_id": item_id,
                "target": target,
                "session": session,
                "accelerator": accelerator,
                "high_mem": high_mem,
                "auto_create": auto_create,
                "auto_stop": auto_stop,
                "confirmed": confirmed,
                "timeout": timeout,
                "pull_artifacts": pull_artifacts,
                "local_artifact_dir": local_artifact_dir,
                "account": account,
            },
        )
        return _ok_result(f"任务状态: {res.get('status')}", res)
    except Exception as exc:
        return _err_result(f"控制台任务失败：{exc}")


@mcp.tool(
    name="app_upload_file",
    title="网页端直接选文件上传",
    description="工作台内部工具：将浏览器选择的文件（≤20 MB Base64）直传到云端指定目录。",
    meta=APP_ONLY_META,
)
async def app_upload_file(
    filename: str,
    data_b64: str,
    remote_dir: str = "/content",
    session: str = "",
    account: str = "",
) -> types.CallToolResult:
    try:
        res = await asyncio.to_thread(
            cloud_sync.upload_bytes,
            filename=filename,
            data_b64=data_b64,
            remote_dir=remote_dir,
            session=session,
            account=account,
        )
        return _ok_result(f"已上传 {res['filename']} ({res['size_bytes']} B) -> {res['remote_path']}", res)
    except Exception as exc:
        return _err_result(f"上传文件失败：{exc}")


def main() -> None:
    global CLI_CLIENT
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--client", choices=CLIENTS, default="")
    parser.add_argument("--dashboard", action="store_true")
    parser.add_argument("--data-dir", dest="data_dir", default=None)
    args, _ = parser.parse_known_args()
    CLI_CLIENT = args.client
    if CLI_CLIENT:
        # Terminal clients do not all enforce MCP Apps visibility metadata.
        # The local web dashboard retains these actions through _dispatch_web_tool.
        for name in ("app_update_settings", "app_colab_auth", "app_console_job", "app_upload_file"):
            mcp.remove_tool(name)
    data_dir = args.data_dir or os.environ.get("COLAB_PILOT_DATA_DIR")
    if data_dir:
        set_data_dir(data_dir)
    check_and_notify_on_startup()
    watchdog.start()
    try:
        if args.dashboard:
            if not web_bridge.open_in_browser()["opened"]:
                raise RuntimeError("无法打开默认浏览器")
            while web_bridge.idle_seconds() < 300 or job_manager.has_running_jobs():
                time.sleep(5)
            web_bridge.shutdown()
            linger_deadline = time.monotonic() + 14400.0
            while time.monotonic() < linger_deadline and (
                job_manager.has_running_jobs() or has_guarded_active_runtimes()
            ):
                time.sleep(10)
        else:
            mcp.run(transport="stdio")
    finally:
        watchdog.stop()
        web_bridge.shutdown()
        try:
            _restart_local_kernel("local")
        except Exception:
            pass


if __name__ == "__main__":
    main()
