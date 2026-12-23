"""Hybrid Local RTX + Multi-Account Colab Pool Smart Router & Server-Side Budget Gate."""

from __future__ import annotations

from typing import Any, Optional

from settings import collect_preferences

PRECISION_BYTES: dict[str, float] = {
    "fp32": 4.0,
    "bf16": 2.0,
    "fp16": 2.0,
    "fp8": 1.0,
    "int8": 1.0,
    "int4": 0.55,
    "q4": 0.55,
}

GPU_BF16_CAPABLE = frozenset({"L4", "A100", "G4", "H100"})
CLOUD_GPU_ORDER = ("T4", "L4", "A100", "G4", "H100")


def estimate_vram_from_model(
    model_size_b: float,
    task_type: str = "inference",
    precision: str = "bf16",
) -> float:
    if model_size_b <= 0:
        return 0.0
    b_per_param = PRECISION_BYTES.get(precision.lower().strip(), 2.0)
    weights_gb = model_size_b * b_per_param
    task = (task_type or "inference").lower().strip()
    if task in {"training", "pretrain"}:
        return round(weights_gb * 4.2 + 2.0, 1)
    if task in {"finetune", "lora", "qlora"}:
        mult = 1.65 if precision.lower().strip() in {"int4", "q4"} else 2.2
        return round(weights_gb * mult + 1.5, 1)
    return round(weights_gb * 1.25 + 1.0, 1)


def _match_preferred_account(acc: dict[str, Any], preferred_account: str) -> bool:
    q = (preferred_account or "").strip().lower()
    if not q:
        return True
    return q in {
        str(acc.get("account_id") or "").strip().lower(),
        str(acc.get("email") or "").strip().lower(),
        str(acc.get("label") or "").strip().lower(),
    }


def _filter_authenticated_pool(
    accounts_pool: Optional[list[dict[str, Any]]],
    preferred_account: str = "",
) -> list[dict[str, Any]]:
    auth = [a for a in (accounts_pool or []) if isinstance(a, dict) and a.get("authenticated", True) is not False]
    if preferred_account and preferred_account.strip():
        return [a for a in auth if _match_preferred_account(a, preferred_account)]
    return auth


def _has_idle_assignment(acc: dict[str, Any], required_accelerator: str) -> bool:
    req = required_accelerator.upper()
    for rt in acc.get("assignments") or []:
        if str(rt.get("hardware") or "").upper() == req and rt.get("kernel_status") != "busy":
            return True
    return False


def _has_any_assignment(acc: dict[str, Any], required_accelerator: str) -> bool:
    req = required_accelerator.upper()
    for rt in acc.get("assignments") or []:
        if str(rt.get("hardware") or "").upper() == req:
            return True
    return False


def _is_account_viable_for_gpu(
    acc: dict[str, Any],
    required_accelerator: str,
    estimated_cost_cu: float,
) -> bool:
    req = required_accelerator.upper()
    if _has_idle_assignment(acc, req):
        return True
    elig = {str(g).upper() for g in (acc.get("eligible_gpus") or [])}
    if req != "CPU" and elig and req not in elig:
        return False
    bal = acc.get("balance")
    if bal is not None and isinstance(bal, (int, float)):
        if float(bal) < max(0.2, float(estimated_cost_cu)):
            return False
    return True


def _rank_viable_accounts(
    accounts_pool: list[dict[str, Any]],
    required_accelerator: str,
    estimated_cost_cu: float,
    preferred_account: str = "",
) -> list[tuple[dict[str, Any], Optional[str]]]:
    """Return viable accounts sorted by priority along with a human-readable selection reason."""
    pool = _filter_authenticated_pool(accounts_pool, preferred_account=preferred_account)
    if not pool:
        return []

    req = required_accelerator.upper()
    viable = [a for a in pool if _is_account_viable_for_gpu(a, req, estimated_cost_cu)]
    if not viable:
        return []

    if preferred_account and preferred_account.strip():
        out_pref: list[tuple[dict[str, Any], Optional[str]]] = []
        for a in viable:
            disp = a.get("label") or a.get("email") or a.get("account_id")
            out_pref.append((a, f"使用指定账号 {disp}"))
        return out_pref

    ranked: list[tuple[dict[str, Any], Optional[str]]] = []
    seen_ids: set[str] = set()

    # 1. Idle matching assignments (0 cold-start latency)
    for a in viable:
        aid = str(a.get("account_id") or "")
        if _has_idle_assignment(a, req) and aid not in seen_ids:
            seen_ids.add(aid)
            disp = a.get("label") or a.get("email") or aid
            ranked.append((a, f"账号 {disp} 已有在线空闲 {req} 实例，直接复用免冷启动"))

    # 2. Expiring 90-day FIFO units within 30 days
    expiring_soon = [
        a
        for a in viable
        if str(a.get("account_id") or "") not in seen_ids
        and isinstance(a.get("expiring_days"), int)
        and a["expiring_days"] <= 30
        and (a.get("expiring_units") or 0) > 0
    ]
    expiring_soon.sort(key=lambda a: (a["expiring_days"], -(a.get("expiring_units") or 0)))
    for a in expiring_soon:
        aid = str(a.get("account_id") or "")
        seen_ids.add(aid)
        disp = a.get("label") or a.get("email") or aid
        ranked.append(
            (
                a,
                f"优先选用账号 {disp}（有 {a.get('expiring_units')} CU 将在 {a['expiring_days']} 天后过期，优先消耗临期额度）",
            )
        )

    # 3. Remaining viable accounts: prefer idle account with highest balance
    rest = [a for a in viable if str(a.get("account_id") or "") not in seen_ids]
    rest.sort(
        key=lambda a: (
            0 if (a.get("assignments_count") or 0) == 0 else 1,
            -(float(a.get("balance") or 0.0)),
        )
    )
    multi = len(accounts_pool) > 1
    for a in rest:
        aid = str(a.get("account_id") or "")
        seen_ids.add(aid)
        disp = a.get("label") or a.get("email") or aid
        reason = f"从多账号池中优选余额充足且空闲的账号 {disp}（余额 {a.get('balance')} CU）" if multi else None
        ranked.append((a, reason))

    return ranked


def select_best_account_from_pool(
    accounts_pool: list[dict[str, Any]],
    required_accelerator: str,
    estimated_cost_cu: float,
    preferred_account: str = "",
    strict_viable: bool = False,
) -> tuple[Optional[str], Optional[str]]:
    """Choose the best Google account across connected accounts for a cloud GPU job."""
    if not accounts_pool:
        return None, None

    ranked = _rank_viable_accounts(
        accounts_pool,
        required_accelerator=required_accelerator,
        estimated_cost_cu=estimated_cost_cu,
        preferred_account=preferred_account,
    )
    if ranked:
        best, reason = ranked[0]
        return best.get("account_id"), reason

    if strict_viable:
        return None, None

    # Legacy non-strict fallback when called directly without strict_viable
    if preferred_account:
        for acc in accounts_pool:
            if _match_preferred_account(acc, preferred_account):
                return acc.get("account_id"), f"使用指定账号 {acc.get('label') or acc.get('email')}"

    fallback = sorted(
        accounts_pool,
        key=lambda a: (
            0 if (a.get("assignments_count") or 0) == 0 else 1,
            -(float(a.get("balance") or 0.0)),
        ),
    )
    best = fallback[0]
    disp = best.get("label") or best.get("email") or best.get("account_id")
    if len(accounts_pool) > 1:
        return best.get("account_id"), f"从多账号池中优选余额充足且空闲的账号 {disp}（余额 {best.get('balance')} CU）"
    return best.get("account_id"), None


def recommend_compute_target(
    *,
    local_gpu: dict[str, Any],
    cloud_catalog: dict[str, dict[str, Any]],
    cloud_connected: bool,
    balance_cu: Optional[float],
    preferences: Optional[dict[str, Any]] = None,
    accounts_pool: Optional[list[dict[str, Any]]] = None,
    preferred_account: str = "",
    task_type: str = "general",
    estimated_vram_gb: Optional[float] = None,
    estimated_minutes: float = 10.0,
    model_size_b: Optional[float] = None,
    precision: str = "bf16",
    requires_cuda: bool = True,
    requires_bf16: bool = False,
    prefer_local: bool = False,
    high_mem: bool = False,
) -> dict[str, Any]:
    prefs = preferences or collect_preferences()
    margin_gb = float(prefs.get("local_vram_margin_gb", 1.2))
    max_local_min = float(prefs.get("max_local_minutes", 15))
    auto_max_min = float(prefs.get("auto_approve_max_minutes", 20))
    auto_max_cu = float(prefs.get("auto_approve_max_cu", 1.5))
    low_bal = float(prefs.get("low_balance_threshold", 20.0))
    confirm_tiers = {str(t).upper() for t in prefs.get("require_confirm_tiers", ["A100", "G4", "H100", "V5E1", "V6E1"])}

    req_vram = estimated_vram_gb
    vram_source = "手动指定"
    if req_vram is None:
        if model_size_b is not None and model_size_b > 0:
            req_vram = estimate_vram_from_model(model_size_b, task_type=task_type, precision=precision)
            vram_source = f"按 {model_size_b}B {precision.upper()} {task_type} 自动估算"
        elif not requires_cuda:
            req_vram = 0.0
            vram_source = "纯 CPU 任务"
        else:
            req_vram = 4.0
            vram_source = "默认 CUDA 任务预估"

    req_vram = max(0.0, round(float(req_vram), 2))
    est_min = max(1.0, round(float(estimated_minutes), 1))

    primary = local_gpu.get("primary") if local_gpu.get("available") else None
    local_free_gb = float(primary.get("vram_free_gb", 0.0)) if primary else 0.0
    local_usable_gb = max(0.0, round(local_free_gb - margin_gb, 2))
    local_name = primary.get("name") if primary else "未检测到本机 NVIDIA 显卡"

    reasons: list[str] = []

    if not requires_cuda and (est_min <= max_local_min or prefer_local or not cloud_connected):
        reasons.append(f"任务无需 CUDA，且预计 {est_min:.0f} 分钟可在本机直接完成（消耗 0 CU）。")
        return {
            "target": "local",
            "accelerator": "LOCAL_CPU",
            "recommended_account": None,
            "local_gpu_name": local_name,
            "required_vram_gb": req_vram,
            "vram_source": vram_source,
            "local_free_vram_gb": local_free_gb,
            "local_usable_vram_gb": local_usable_gb,
            "estimated_minutes": est_min,
            "rate_cu_per_hr": 0.0,
            "estimated_cost_cu": 0.0,
            "approval_required": False,
            "approval_reasons": [],
            "reasons": reasons,
            "alternatives": [],
            "failover_candidates": [],
        }

    local_fits_vram = bool(primary) and (req_vram <= local_usable_gb)
    local_fits_time = est_min <= max_local_min
    if local_fits_vram and (local_fits_time or prefer_local or not cloud_connected):
        reasons.append(
            f"本机 {local_name} 当前空闲显存 {local_free_gb:.2f} GB（扣除 {margin_gb:.1f} GB 安全余量后可用 {local_usable_gb:.2f} GB），满足需求 {req_vram:.2f} GB。"
        )
        if local_fits_time:
            reasons.append(f"预计耗时 {est_min:.0f} 分钟在本机上限（{max_local_min:.0f} 分钟）以内，本地零成本执行（0 CU）。")
        elif prefer_local:
            reasons.append("已开启优先本机执行，显存可容纳，零算力消耗。")
        else:
            reasons.append("云端 Colab 尚未登录，自动回退至本机 GPU。")
        return {
            "target": "local",
            "accelerator": "LOCAL_GPU",
            "recommended_account": None,
            "local_gpu_name": local_name,
            "required_vram_gb": req_vram,
            "vram_source": vram_source,
            "local_free_vram_gb": local_free_gb,
            "local_usable_vram_gb": local_usable_gb,
            "estimated_minutes": est_min,
            "rate_cu_per_hr": 0.0,
            "estimated_cost_cu": 0.0,
            "approval_required": False,
            "approval_reasons": [],
            "reasons": reasons,
            "alternatives": _build_alternatives(cloud_catalog, req_vram, est_min, high_mem),
            "failover_candidates": [],
        }

    if not primary:
        reasons.append("本机无可用 NVIDIA GPU，需调度至 Google Colab 云端。")
    else:
        if not local_fits_vram:
            reasons.append(
                f"需求显存 {req_vram:.2f} GB 超出本机 {local_name} 安全可用显存（{local_usable_gb:.2f} GB）。"
            )
        if not local_fits_time:
            reasons.append(
                f"预计耗时 {est_min:.0f} 分钟超过本机时长上限（{max_local_min:.0f} 分钟），上云避免长时间占满本机。"
            )

    if not cloud_connected:
        reasons.append("尚未完成 Google Colab 授权，请先在工作台登录或减小批次后改用本机运行。")
        return {
            "target": "blocked",
            "accelerator": None,
            "recommended_account": None,
            "local_gpu_name": local_name,
            "required_vram_gb": req_vram,
            "vram_source": vram_source,
            "local_free_vram_gb": local_free_gb,
            "local_usable_vram_gb": local_usable_gb,
            "estimated_minutes": est_min,
            "rate_cu_per_hr": None,
            "estimated_cost_cu": None,
            "approval_required": True,
            "approval_reasons": ["Google Colab 尚未登录授权"],
            "reasons": reasons,
            "alternatives": [],
            "failover_candidates": [],
        }

    raw_pool = list(accounts_pool or [])
    relevant_pool = _filter_authenticated_pool(raw_pool, preferred_account=preferred_account)
    use_pool = len(raw_pool) > 0
    pool_has_elig = any(bool(a.get("eligible_gpus")) for a in relevant_pool)

    candidates: list[dict[str, Any]] = []
    for acc in CLOUD_GPU_ORDER:
        info = cloud_catalog.get(acc)
        if not info:
            continue

        vram = float(info.get("vram_gb") or 0.0)
        if vram < req_vram:
            continue
        if requires_bf16 and acc not in GPU_BF16_CAPABLE:
            continue

        if use_pool:
            if not relevant_pool:
                continue
            in_pool = (acc == "CPU") or any(
                acc in {str(g).upper() for g in (a.get("eligible_gpus") or [])}
                or _has_any_assignment(a, acc)
                for a in relevant_pool
            )
            if pool_has_elig:
                pool_eligible = in_pool
            else:
                pool_eligible = bool(info.get("eligible", False)) or in_pool
            if not pool_eligible:
                continue
        else:
            if not info.get("eligible", False):
                continue

        eff_high_mem = bool(high_mem and info.get("supports_high_mem"))
        rate = (
            info.get("rate_high_mem")
            if (eff_high_mem and info.get("rate_high_mem") is not None)
            else info.get("rate_standard")
        )
        rate_f = float(rate or 0.0)
        est_cu = round(rate_f * (est_min / 60.0), 2)

        ranked_accounts: list[tuple[dict[str, Any], Optional[str]]] = []
        if use_pool:
            ranked_accounts = _rank_viable_accounts(
                relevant_pool,
                required_accelerator=acc,
                estimated_cost_cu=est_cu,
                preferred_account=preferred_account,
            )
            if not ranked_accounts:
                continue
        else:
            if balance_cu is not None and float(balance_cu) < max(0.2, est_cu):
                continue

        candidates.append(
            {
                "accelerator": acc,
                "vram_gb": vram,
                "rate": rate_f,
                "est_cu": est_cu,
                "high_mem": eff_high_mem,
                "info": info,
                "viable_accounts": ranked_accounts,
            }
        )

    if not candidates:
        block_msg = "已绑定账号算力余额不足或无符合显存/精度要求的可用机型"
        reasons.append(f"{block_msg}（需求显存 >= {req_vram:.1f} GB，BF16={requires_bf16}）。")
        return {
            "target": "blocked",
            "accelerator": None,
            "recommended_account": None,
            "local_gpu_name": local_name,
            "required_vram_gb": req_vram,
            "vram_source": vram_source,
            "local_free_vram_gb": local_free_gb,
            "local_usable_vram_gb": local_usable_gb,
            "estimated_minutes": est_min,
            "rate_cu_per_hr": None,
            "estimated_cost_cu": None,
            "approval_required": True,
            "approval_reasons": [block_msg],
            "reasons": reasons,
            "alternatives": _build_alternatives(cloud_catalog, 0.0, est_min, high_mem),
            "failover_candidates": [],
        }

    candidates.sort(key=lambda c: (c["rate"], c["vram_gb"]))
    chosen = candidates[0]
    acc = chosen["accelerator"]
    rate = chosen["rate"]
    est_cu = chosen["est_cu"]
    chosen_high_mem = chosen["high_mem"]

    reasons.append(
        f"自动匹配最低成本达标机型 Colab {acc}（{chosen['vram_gb']:.1f} GB 显存，费率 {rate:.2f} CU/小时，预计消耗 {est_cu:.2f} CU）。"
    )

    rec_account: Optional[str] = None
    acc_reason: Optional[str] = None
    eff_balance: Optional[float] = balance_cu
    if chosen["viable_accounts"]:
        best_acc_dict, acc_reason = chosen["viable_accounts"][0]
        rec_account = best_acc_dict.get("account_id")
        sel_bal = best_acc_dict.get("balance")
        if sel_bal is not None and isinstance(sel_bal, (int, float)):
            eff_balance = float(sel_bal)
    if acc_reason:
        reasons.append(acc_reason)

    # Build ordered failover candidates (up to 4 backups):
    # 1) other viable accounts for the same chosen accelerator
    # 2) next viable GPU tiers paired with their best viable account
    failover_candidates: list[dict[str, Any]] = []
    seen_pairs: set[tuple[Optional[str], str]] = {(rec_account, acc)}
    for alt_acc_dict, _ in chosen["viable_accounts"][1:]:
        alt_aid = alt_acc_dict.get("account_id")
        if (alt_aid, acc) in seen_pairs:
            continue
        seen_pairs.add((alt_aid, acc))
        failover_candidates.append(
            {
                "account_id": alt_aid,
                "accelerator": acc,
                "high_mem": chosen_high_mem,
                "rate_cu_per_hr": rate,
            }
        )
        if len(failover_candidates) >= 4:
            break

    if len(failover_candidates) < 4:
        for cand in candidates[1:]:
            alt_hw = cand["accelerator"]
            alt_hm = cand["high_mem"]
            alt_rate = cand["rate"]
            alt_aid = cand["viable_accounts"][0][0].get("account_id") if cand["viable_accounts"] else None
            if (alt_aid, alt_hw) in seen_pairs:
                continue
            seen_pairs.add((alt_aid, alt_hw))
            failover_candidates.append(
                {
                    "account_id": alt_aid,
                    "accelerator": alt_hw,
                    "high_mem": alt_hm,
                    "rate_cu_per_hr": alt_rate,
                }
            )
            if len(failover_candidates) >= 4:
                break

    approval_reasons: list[str] = []
    if acc in confirm_tiers:
        approval_reasons.append(f"{acc} 属于高费率受控机型（{rate:.2f} CU/小时），需确认后放行")
    if est_min > auto_max_min:
        approval_reasons.append(f"预计耗时 {est_min:.0f} 分钟超过免确认上限（{auto_max_min:.0f} 分钟）")
    if est_cu > auto_max_cu:
        approval_reasons.append(f"预计消耗 {est_cu:.2f} CU 超过单次自动放行上限（{auto_max_cu:.2f} CU）")
    if eff_balance is not None and eff_balance <= low_bal:
        approval_reasons.append(f"当前算力余额 {eff_balance:.2f} CU 已触及低余额预警线（{low_bal:.1f} CU）")

    return {
        "target": "colab",
        "accelerator": acc,
        "high_mem": chosen_high_mem,
        "recommended_account": rec_account,
        "local_gpu_name": local_name,
        "required_vram_gb": req_vram,
        "vram_source": vram_source,
        "local_free_vram_gb": local_free_gb,
        "local_usable_vram_gb": local_usable_gb,
        "estimated_minutes": est_min,
        "rate_cu_per_hr": rate,
        "estimated_cost_cu": est_cu,
        "balance_cu": eff_balance,
        "approval_required": len(approval_reasons) > 0,
        "approval_reasons": approval_reasons,
        "reasons": reasons,
        "alternatives": [
            {
                "accelerator": c["accelerator"],
                "vram_gb": c["vram_gb"],
                "rate_cu_per_hr": c["rate"],
                "estimated_cost_cu": c["est_cu"],
            }
            for c in candidates[1:4]
        ],
        "failover_candidates": failover_candidates,
    }


def _build_alternatives(
    cloud_catalog: dict[str, dict[str, Any]],
    min_vram_gb: float,
    est_min: float,
    high_mem: bool,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for acc in CLOUD_GPU_ORDER:
        info = cloud_catalog.get(acc)
        if not info or not info.get("eligible", False):
            continue
        vram = float(info.get("vram_gb") or 0.0)
        if vram < min_vram_gb:
            continue
        rate = (
            info.get("rate_high_mem")
            if (high_mem and info.get("supports_high_mem") and info.get("rate_high_mem") is not None)
            else info.get("rate_standard")
        )
        r = float(rate or 0.0)
        out.append(
            {
                "accelerator": acc,
                "vram_gb": vram,
                "rate_cu_per_hr": r,
                "estimated_cost_cu": round(r * (est_min / 60.0), 2),
            }
        )
    return out


def check_budget_gate(
    *,
    accelerator: str,
    high_mem: bool,
    estimated_minutes: Optional[float],
    confirmed: bool,
    cloud_catalog: dict[str, dict[str, Any]],
    balance_cu: Optional[float],
    preferences: Optional[dict[str, Any]] = None,
) -> tuple[bool, dict[str, Any]]:
    prefs = preferences or collect_preferences()
    acc = (accelerator or "CPU").strip().upper()
    info = cloud_catalog.get(acc) or {}
    rate = (
        info.get("rate_high_mem")
        if (high_mem and info.get("supports_high_mem") and info.get("rate_high_mem") is not None)
        else info.get("rate_standard")
    )
    rate_f = float(rate or 0.0)
    est_min = float(estimated_minutes) if estimated_minutes is not None else 15.0
    est_cu = round(rate_f * (est_min / 60.0), 2)

    confirm_tiers = {str(t).upper() for t in prefs.get("require_confirm_tiers", ["A100", "G4", "H100", "V5E1", "V6E1"])}
    auto_max_min = float(prefs.get("auto_approve_max_minutes", 20))
    auto_max_cu = float(prefs.get("auto_approve_max_cu", 1.5))
    low_bal = float(prefs.get("low_balance_threshold", 20.0))

    reasons: list[str] = []
    if acc in confirm_tiers:
        reasons.append(f"{acc} 为高费率受控机型（{rate_f:.2f} CU/小时），必须经用户确认")
    if estimated_minutes is not None and est_min > auto_max_min and acc != "CPU":
        reasons.append(f"预计运行时长 {est_min:.0f} 分钟超过自动放行上限（{auto_max_min:.0f} 分钟）")
    if est_cu > auto_max_cu and acc != "CPU":
        reasons.append(f"预计消耗 {est_cu:.2f} CU 超过单次免确认上限（{auto_max_cu:.2f} CU）")
    if balance_cu is not None and balance_cu <= low_bal and acc != "CPU":
        reasons.append(f"当前账号余额 {balance_cu:.2f} CU 已低于预警线（{low_bal:.1f} CU）")

    allowed = confirmed or len(reasons) == 0
    return allowed, {
        "allowed": allowed,
        "confirmed": confirmed,
        "accelerator": acc,
        "rate_cu_per_hr": rate_f,
        "estimated_minutes": est_min,
        "estimated_cost_cu": est_cu,
        "reasons": reasons,
    }
