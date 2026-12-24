"""Multi-account Colab VM lifecycle manager, startup bootstrapper, and hardware prober."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional
from urllib.parse import quote, urljoin

import requests
from google.auth.transport.requests import AuthorizedSession

from colab_cli.client import (
    Accelerator,
    Assignment,
    Client,
    ColabRequestError,
    ListedAssignment,
    PostAssignmentResponse,
    Shape,
    TooManyAssignmentsError,
    Variant,
    resolve_assign_shape,
    shape_display_label,
)
from colab_cli.runtime import ColabRuntime
from colab_cli.state import SessionState
from colab_cli.utils import get_status_code

from auth import create_colab_client, load_credentials_for_account, open_state_store
from settings import (
    runtime_lock,
    record_runtime_activity,
    get_account_bucket,
    get_mutable_account_bucket,
    load_settings,
    normalize_account_id,
    resolve_account_id,
    update_settings,
)
from watchdog import IdleWatchdog

logger = logging.getLogger("colab-pilot.colab")

TOKEN_REFRESH_MARGIN_SEC = 180.0
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Only these accelerators offer a distinct High-RAM (shape=hm) machine shape on /tun/m/assign.
# Single-shape accelerators (L4, G4, H100, V5E1, V6E1) reject shape=hm with HTTP 400.
HIGH_MEM_SUPPORTED_ACCELERATORS = frozenset(
    {Accelerator.NONE, Accelerator.T4, Accelerator.A100}
)

SPECS_PROBE_SCRIPT = r"""
import importlib.metadata as _cp_meta
import json, os, platform, re, shutil, subprocess
out = {
    "hostname": platform.node(),
    "cwd": os.getcwd(),
    "python": platform.python_version(),
    "cpu_count": os.cpu_count(),
    "gpu": None,
    "cuda": None,
    "torch": None,
    "ram_total_gb": None,
    "ram_used_gb": None,
    "disk_total_gb": None,
    "disk_used_gb": None,
}
try:
    with open("/proc/meminfo") as f:
        mi = {}
        for line in f:
            parts = line.split(":")
            if len(parts) == 2:
                mi[parts[0].strip()] = int(parts[1].strip().split()[0])
    if "MemTotal" in mi:
        tot = mi["MemTotal"] / (1024 * 1024)
        avail = mi.get("MemAvailable", mi.get("MemFree", 0)) / (1024 * 1024)
        out["ram_total_gb"] = round(tot, 1)
        out["ram_used_gb"] = round(max(0.0, tot - avail), 1)
except Exception:
    pass
try:
    du = shutil.disk_usage("/content" if os.path.exists("/content") else "/")
    out["disk_total_gb"] = round(du.total / (1024 ** 3), 1)
    out["disk_used_gb"] = round(du.used / (1024 ** 3), 1)
except Exception:
    pass
try:
    out["torch"] = _cp_meta.version("torch")
except Exception:
    pass
if shutil.which("nvidia-smi"):
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,driver_version", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5
        )
        if r.returncode == 0 and r.stdout.strip():
            p = [x.strip() for x in r.stdout.strip().splitlines()[0].split(",")]
            if len(p) >= 6:
                out["gpu"] = {
                    "name": p[0],
                    "vram_used_gb": round(float(p[1]) / 1024.0, 2),
                    "vram_total_gb": round(float(p[2]) / 1024.0, 2),
                    "utilization_pct": int(float(p[3])) if p[3].replace(".", "", 1).isdigit() else None,
                    "temperature_c": int(float(p[4])) if p[4].replace(".", "", 1).isdigit() else None,
                    "driver": p[5],
                }
        hdr = subprocess.run(["nvidia-smi"], capture_output=True, text=True, timeout=5)
        m = re.search(r"CUDA Version:\s*([0-9.]+)", hdr.stdout or "")
        if m:
            out["cuda"] = m.group(1)
    except Exception:
        pass
if out["torch"] is None or out["cuda"] is None:
    try:
        import torch
        if out["torch"] is None:
            out["torch"] = torch.__version__
        if out["cuda"] is None:
            out["cuda"] = torch.version.cuda
    except Exception:
        pass
print("__CPILOT_SPECS__" + json.dumps(out))
"""

_endpoint_locks_guard = threading.Lock()
_endpoint_locks: dict[str, threading.Lock] = {}


def get_endpoint_lock(endpoint: str) -> threading.Lock:
    with _endpoint_locks_guard:
        lock = _endpoint_locks.get(endpoint)
        if lock is None:
            lock = threading.Lock()
            _endpoint_locks[endpoint] = lock
        return lock


def hardware_label(accel_value: Optional[str]) -> str:
    raw = (accel_value or "").strip().upper()
    if not raw or raw in {"NONE", "CPU"}:
        return "CPU"
    return raw


def resolve_hardware(accelerator: str, high_mem: bool = False) -> tuple[Variant, Accelerator, Shape]:
    key = (accelerator or "CPU").strip().upper()
    if key in {"", "CPU", "NONE"}:
        variant, accel = Variant.DEFAULT, Accelerator.NONE
    elif key in {"V5E1", "V6E1"}:
        variant, accel = Variant.TPU, Accelerator[key]
    elif key in {"T4", "L4", "A100", "G4", "H100"}:
        variant, accel = Variant.GPU, Accelerator[key]
    else:
        raise ValueError(f"不支持的机型 '{accelerator}'，可选：CPU, T4, L4, A100, G4, H100, V5E1, V6E1")
    effective_high_mem = bool(high_mem) and accel in HIGH_MEM_SUPPORTED_ACCELERATORS
    shape = resolve_assign_shape(accel, high_mem=effective_high_mem)
    return variant, accel, shape


def build_env_prelude(env: Optional[dict[str, str]]) -> str:
    if not env:
        return ""
    lines = ["import os as _cp_os"]
    for k, v in env.items():
        key = str(k).strip()
        if not ENV_KEY_RE.match(key):
            raise ValueError(f"环境变量名不合法：{key}")
        lines.append(f"_cp_os.environ[{key!r}] = {str(v)!r}")
    return "\n".join(lines)


def build_colab_web_url(endpoint: str, host: str = "https://colab.research.google.com") -> str:
    host_clean = host.rstrip("/")
    backend_path = f"/tun/m/{endpoint}"
    dbu_value = quote(backend_path, safe="")
    fragment_value = f"{host_clean}{backend_path}"
    return (
        f"{host_clean}/notebooks/empty.ipynb"
        f"?dbu={dbu_value}"
        f"#datalabBackendUrl={fragment_value}"
    )


def format_assignment_error(exc: Exception, accel: Accelerator) -> str:
    hw = hardware_label(accel.value)
    if isinstance(exc, TooManyAssignmentsError):
        return (
            "创建被拒绝（412）：当前活跃实例数达到上限，或该型号暂时无可用配额。"
            "请先停止闲置服务器或更换型号重试。"
        )
    status = get_status_code(exc)
    msg_lower = str(exc).lower()
    if status == 429 or any(
        kw in msg_lower
        for kw in ("429", "quota", "capacity", "resource exhausted", "too many requests", "rate limit", "no available")
    ):
        return (
            f"配额或容量暂满（429）：Google Colab 当前暂无可用的 {hw} 资源或已达速率限制。"
            "请稍后重试、切换其他机型（如 T4 / L4 / CPU）或切换到其他已绑定账号。"
        )
    if status == 403 or any(
        kw in msg_lower
        for kw in ("403", "forbidden", "not eligible", "subscription", "tier", "permission denied")
    ):
        return (
            f"账号套餐权限不足（403）：当前 Google 账号暂无权限申请 {hw} 机型。"
            "请升级 Colab 套餐、改选账号可用机型或切换到具备权限的其他账号。"
        )
    if isinstance(exc, ColabRequestError) and status == 400 and accel != Accelerator.NONE:
        return (
            f"当前账号套餐不支持或暂无配额创建 {hw}（400），"
            "请尝试其他可用型号（如 T4 / L4 / CPU）。"
        )
    return f"创建 Colab 实例失败：{exc}"


def _is_capacity_or_429_error(exc: Exception) -> bool:
    for err in (exc, getattr(exc, "__cause__", None)):
        if err is None:
            continue
        if get_status_code(err) == 429:
            return True
        msg_lower = str(err).lower()
        if any(
            kw in msg_lower
            for kw in (
                "429",
                "quota",
                "capacity",
                "resource exhausted",
                "too many requests",
                "rate limit",
                "no available",
                "配额或容量暂满",
            )
        ):
            return True
    return False


class BudgetGateError(RuntimeError):
    """Raised when a centralized budget gate blocks unconfirmed billable VM creation."""

    def __init__(self, gate: dict[str, Any], message: str = "") -> None:
        self.gate = dict(gate or {})
        reasons = self.gate.get("reasons") or []
        default_msg = "; ".join(str(r) for r in reasons) if reasons else "需要确认后才能创建该云端实例"
        super().__init__(message or default_msg)


class ColabManager:
    """Multi-account Colab VM lifecycle controller."""

    def __init__(
        self,
        watchdog: Optional[IdleWatchdog] = None,
        budget_gate_checker: Optional[
            Callable[[str, bool, float, bool, str], tuple[bool, dict[str, Any]]]
        ] = None,
        failover_resolver: Optional[
            Callable[[str, bool, str, float], tuple[bool, list[dict[str, Any]]]]
        ] = None,
    ) -> None:
        self.watchdog = watchdog
        self.budget_gate_checker = budget_gate_checker
        self.failover_resolver = failover_resolver
        self._request = threading.local()

    @property
    def last_failover_info(self) -> Optional[dict[str, Any]]:
        return getattr(self._request, "failover", None)

    def resolve_scope(self, account: str = "") -> Optional[str]:
        s = load_settings()
        cleaned = (account or "").strip()
        if cleaned:
            return resolve_account_id(s, cleaned, strict=True)
        return resolve_account_id(s, "", strict=False)

    def require_client(self, account: str = "") -> tuple[Client, AuthorizedSession, str]:
        creds, err, aid = load_credentials_for_account(account)
        if creds is None:
            raise RuntimeError(err or "尚未完成 Google Colab 授权，请先在工作台登录")
        session, client = create_colab_client(creds)
        return client, session, aid or "default"

    def _set_active_session_name(self, name: str, account_id: Optional[str]) -> None:
        def _mut(s: dict[str, Any]) -> None:
            bucket = get_mutable_account_bucket(s, account_id)
            bucket["active_session"] = name

        update_settings(_mut)

    def _get_active_session_name(self, account_id: Optional[str]) -> Optional[str]:
        bucket = get_account_bucket(load_settings(), account_id)
        return bucket.get("active_session")

    def get_cached_specs(self, endpoint: str, account_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        bucket = get_account_bucket(load_settings(), account_id)
        cache = bucket.get("runtime_specs_cache") or {}
        val = cache.get(endpoint)
        return val if isinstance(val, dict) else None

    def _save_cached_specs(self, endpoint: str, specs: dict[str, Any], account_id: Optional[str]) -> None:
        def _mut(s: dict[str, Any]) -> None:
            bucket = get_mutable_account_bucket(s, account_id)
            cache = dict(bucket.get("runtime_specs_cache") or {})
            cache[endpoint] = specs
            bucket["runtime_specs_cache"] = cache

        update_settings(_mut)

    def prune_specs_cache(self, active_endpoints: set[str], account_id: Optional[str]) -> None:
        def _mut(s: dict[str, Any]) -> None:
            bucket = get_mutable_account_bucket(s, account_id)
            cache = bucket.get("runtime_specs_cache")
            if not isinstance(cache, dict) or not cache:
                return
            pruned = {ep: val for ep, val in cache.items() if ep in active_endpoints}
            if len(pruned) != len(cache):
                bucket["runtime_specs_cache"] = pruned

        update_settings(_mut)

    def sync_sessions(
        self,
        client: Optional[Client] = None,
        account: str = "",
    ) -> tuple[dict[str, SessionState], list[ListedAssignment], str]:
        if client is None:
            client, _, aid = self.require_client(account=account)
        else:
            aid = self.resolve_scope(account) or "default"
        store = open_state_store(aid)
        assignments = client.list_assignments()
        by_ep = {a.endpoint: a for a in assignments}
        local_sessions = store.list()
        synced: dict[str, SessionState] = {}

        for name, s in local_sessions.items():
            if s.endpoint not in by_ep:
                try:
                    store.remove(name)
                except Exception:
                    pass
                continue
            a = by_ep[s.endpoint]
            s.token = a.runtime_proxy_info.token
            s.url = a.runtime_proxy_info.url
            s.token_expires_at = a.runtime_proxy_info.expires_at()
            s.accelerator = a.accelerator.value
            s.variant = a.variant.name
            s.machine_shape = a.machine_shape.name
            store.add(s)
            synced[name] = s

        known_eps = {s.endpoint for s in synced.values()}
        for a in assignments:
            if a.endpoint not in known_eps:
                adopted = self.adopt_assignment(a, account_id=aid)
                synced[adopted.name] = adopted

        self.prune_specs_cache(set(by_ep.keys()), aid)
        return synced, assignments, aid

    def adopt_assignment(
        self,
        a: ListedAssignment,
        preferred_name: str = "",
        account_id: Optional[str] = None,
    ) -> SessionState:
        hw = hardware_label(a.accelerator.value).lower()
        short = a.endpoint.split("-")[-1][:5]
        name = (preferred_name or "").strip() or f"{hw}-{short}"
        store = open_state_store(account_id)
        existing = store.get(name)
        if existing and existing.endpoint != a.endpoint:
            name = f"{name}-{uuid.uuid4().hex[:4]}"
        s = SessionState(
            name=name,
            token=a.runtime_proxy_info.token,
            url=a.runtime_proxy_info.url,
            endpoint=a.endpoint,
            token_expires_at=a.runtime_proxy_info.expires_at(),
            variant=a.variant.name,
            accelerator=a.accelerator.value,
            machine_shape=a.machine_shape.name,
        )
        store.add(s)
        return s

    def create_runtime(
        self,
        accelerator: str = "CPU",
        name: str = "",
        high_mem: bool = False,
        init_kernel: bool = True,
        work_dir: str = "",
        packages: Optional[list[str]] = None,
        env: Optional[dict[str, str]] = None,
        startup_code: str = "",
        probe_specs: bool = True,
        account: str = "",
    ) -> SessionState:
        # Validate env var names before allocating any billable VM
        env_prelude = build_env_prelude(env)
        clean_pkgs = [str(p).strip() for p in (packages or []) if str(p).strip()]
        clean_workdir = (work_dir or "").strip()
        if clean_workdir and not clean_workdir.startswith("/"):
            clean_workdir = f"/content/{clean_workdir.lstrip('./')}"
        clean_startup = (startup_code or "").strip()

        client, _, aid = self.require_client(account=account)
        variant, accel, shape = resolve_hardware(accelerator, high_mem=high_mem)
        session_name = (
            (name or "").strip()
            or f"{('cpu' if accel == Accelerator.NONE else accel.value.lower())}-{uuid.uuid4().hex[:5]}"
        )

        try:
            res = client.assign(uuid.uuid4(), variant=variant, accelerator=accel, shape=shape)
        except Exception as exc:
            raise RuntimeError(format_assignment_error(exc, accel)) from exc
        if isinstance(res, PostAssignmentResponse):
            endpoint = res.endpoint
            proxy = res.runtime_proxy_info
            accel_val = res.accelerator.value if res.accelerator else accel.value
            variant_name = res.variant.name if res.variant else variant.name
        elif isinstance(res, Assignment):
            endpoint = res.endpoint
            proxy = res.runtime_proxy_info
            accel_val = accel.value
            variant_name = variant.name
        else:
            raise RuntimeError(f"Colab 实例分配返回未知结构：{type(res).__name__}")

        s = SessionState(
            name=session_name,
            token=proxy.token,
            url=proxy.url,
            endpoint=endpoint,
            token_expires_at=proxy.expires_at(),
            variant=variant_name,
            accelerator=accel_val,
            machine_shape=Shape.HIGH_RAM.name if shape == Shape.HIGH_RAM else Shape.STANDARD.name,
        )
        record_runtime_activity(endpoint, aid, managed=True)
        store = open_state_store(aid)
        store.add(s)
        self._set_active_session_name(s.name, aid)
        if self.watchdog:
            self.watchdog.mark_active(s.endpoint, aid)

        if init_kernel or clean_workdir or clean_pkgs or env_prelude or clean_startup or probe_specs:
            try:
                self._bootstrap_runtime(
                    s,
                    account_id=aid,
                    work_dir=clean_workdir,
                    packages=clean_pkgs,
                    env_prelude=env_prelude,
                    startup_code=clean_startup,
                    probe_specs=probe_specs,
                )
            except Exception as exc:
                logger.warning("Runtime %s created, bootstrap warning: %s", s.endpoint, exc)
        return s

    def _bootstrap_runtime(
        self,
        s: SessionState,
        account_id: str,
        work_dir: str = "",
        packages: Optional[list[str]] = None,
        env_prelude: str = "",
        startup_code: str = "",
        probe_specs: bool = True,
    ) -> Optional[dict[str, Any]]:
        store = open_state_store(account_id)
        with runtime_lock(s.endpoint), get_endpoint_lock(s.endpoint):
            if self.watchdog:
                self.watchdog.set_busy(s.endpoint, True, account_id)
            try:
                def on_k(kid: str) -> None:
                    s.kernel_id = kid
                    store.add(s)

                def on_s(sid: str) -> None:
                    s.session_id = sid
                    store.add(s)

                rt = ColabRuntime(
                    s.url,
                    s.token,
                    session_name=s.name,
                    kernel_id=s.kernel_id,
                    session_id=s.session_id,
                    on_kernel_started=on_k,
                    on_session_started=on_s,
                )
                try:
                    if work_dir:
                        rt.execute_code(
                            f"import os; os.makedirs({work_dir!r}, exist_ok=True); os.chdir({work_dir!r})",
                            timeout=30,
                        )
                    if env_prelude:
                        rt.execute_code(env_prelude, timeout=20)
                    if packages:
                        pkg_code = (
                            "import shutil, subprocess, sys\n"
                            f"pkgs = {packages!r}\n"
                            "uv = shutil.which('uv')\n"
                            "cmd = [uv, 'pip', 'install', '--system', *pkgs] if uv else [sys.executable, '-m', 'pip', 'install', '-q', *pkgs]\n"
                            "subprocess.run(cmd, check=True)\n"
                        )
                        rt.execute_code(pkg_code, timeout=300)
                    if startup_code:
                        rt.execute_code(startup_code, timeout=120)
                    if probe_specs:
                        outputs = rt.execute_code(SPECS_PROBE_SCRIPT, timeout=30)
                        specs = self._parse_specs(outputs)
                        if specs:
                            self._save_cached_specs(s.endpoint, specs, account_id)
                            return specs
                finally:
                    rt.stop(shutdown_kernel=False)
            finally:
                if self.watchdog:
                    self.watchdog.set_busy(s.endpoint, False, account_id)
        return None

    def _parse_specs(self, outputs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
        for msg in outputs or []:
            txt = str(msg.get("text") or "")
            for line in txt.splitlines():
                if line.startswith("__CPILOT_SPECS__"):
                    try:
                        data = json.loads(line[len("__CPILOT_SPECS__"):])
                        if isinstance(data, dict):
                            data.setdefault("probed_at", datetime.now(timezone.utc).isoformat())
                            return data
                    except json.JSONDecodeError:
                        pass
        return None

    def is_kernel_busy_remote(self, endpoint_or_session: str, account: str = "") -> bool:
        """Only a successful probe with no active kernels permits an idle stop."""
        target, _ = self.resolve_existing_session(endpoint_or_session, account=account)
        resp = requests.get(
            urljoin(target.url.rstrip("/") + "/", "api/kernels"),
            headers={"X-Colab-Runtime-Proxy-Token": target.token, "X-Colab-Client-Agent": "vscode"},
            timeout=4.0,
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            raise ValueError("无法确认远端内核状态")
        return any(not isinstance(k, dict) or k.get("execution_state") != "idle" for k in data)

    def refresh_token_if_needed(self, s: SessionState, account: str = "") -> tuple[SessionState, str]:
        aid = self.resolve_scope(account) or "default"
        now = time.time()
        exp_ts: Optional[float] = None
        if isinstance(s.token_expires_at, datetime):
            dt = s.token_expires_at
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            exp_ts = dt.timestamp()
        elif isinstance(s.token_expires_at, (int, float)):
            exp_ts = float(s.token_expires_at)
        if exp_ts is not None and (exp_ts - now) > TOKEN_REFRESH_MARGIN_SEC:
            return s, aid
        synced, _, aid = self.sync_sessions(account=account)
        for item in synced.values():
            if item.endpoint == s.endpoint:
                return item, aid
        raise RuntimeError(f"云端实例 {s.name} ({s.endpoint}) 已离线或被释放")

    def resolve_existing_session(self, session: str = "", account: str = "") -> tuple[SessionState, str]:
        synced, _, aid = self.sync_sessions(account=account)
        if not synced:
            raise RuntimeError("当前账号没有运行中的 Colab 实例")
        key = (session or "").strip()
        if key:
            for candidate in synced.values():
                if candidate.endpoint == key:
                    return candidate, aid
            if key in synced:
                return synced[key], aid
            for s in synced.values():
                if s.endpoint == key or s.name.lower() == key.lower():
                    return s, aid
            raise RuntimeError(f"未找到活跃会话：{key}")
        active_name = self._get_active_session_name(aid)
        if active_name and active_name in synced:
            return synced[active_name], aid
        return next(iter(synced.values())), aid

    def resolve_or_create_session(
        self,
        session: str = "",
        accelerator: str = "",
        high_mem: bool = False,
        auto_create: bool = True,
        account: str = "",
        on_session_ready: Optional[Callable[[SessionState, bool, str], None]] = None,
        confirmed: bool = False,
        estimated_minutes: float = 15.0,
        allow_failover: bool = False,
        failover_candidates: Optional[list[dict[str, Any]]] = None,
    ) -> tuple[SessionState, bool, str]:
        synced, _, aid = self.sync_sessions(account=account)
        key = (session or "").strip()
        account = aid if aid and aid != "default" else account
        self._request.failover = None
        want_hw = hardware_label(accelerator) if accelerator else ""

        chosen: Optional[SessionState] = None
        if key:
            chosen = next((s for s in synced.values() if s.endpoint == key), None) or synced.get(key)
            if chosen is None and not auto_create:
                raise RuntimeError(f"会话 '{key}' 不存在且未启用自动建机")
        elif want_hw:
            for s in synced.values():
                if high_mem and "HIGH" not in str(s.machine_shape).upper():
                    continue
                if hardware_label(s.accelerator) == want_hw:
                    chosen = s
                    break
        elif synced:
            active_name = self._get_active_session_name(aid)
            chosen = synced.get(active_name) if (active_name and active_name in synced) else next(iter(synced.values()))

        if chosen is not None:
            if on_session_ready:
                on_session_ready(chosen, False, aid)
            return chosen, False, aid

        if not auto_create:
            raise RuntimeError("当前无匹配的活跃实例且 auto_create=False")

        eff_hw = want_hw or "T4"
        if self.budget_gate_checker is not None:
            allowed, gate = self.budget_gate_checker(eff_hw, high_mem, estimated_minutes, confirmed, account)
            if not allowed:
                raise BudgetGateError(gate, str((gate or {}).get("message") or ""))

        try:
            created = self.create_runtime(
                accelerator=eff_hw,
                high_mem=high_mem,
                probe_specs=True,
                account=account,
            )
            if on_session_ready:
                on_session_ready(created, True, aid)
            return created, True, aid
        except Exception as primary_exc:
            eff_allow = allow_failover
            eff_cands = failover_candidates
            if not eff_cands and self.failover_resolver is not None and _is_capacity_or_429_error(primary_exc):
                try:
                    eff_allow, eff_cands = self.failover_resolver(eff_hw, high_mem, account, estimated_minutes)
                except Exception:
                    eff_allow, eff_cands = False, None
            if eff_allow and eff_cands and _is_capacity_or_429_error(primary_exc):
                tried = {(aid, eff_hw, bool(high_mem))}
                for cand in eff_cands:
                    if not isinstance(cand, dict):
                        continue
                    cand_acc = str(cand.get("account_id") or cand.get("account") or account or "").strip()
                    cand_hw = hardware_label(cand.get("accelerator") or eff_hw)
                    cand_hm = bool(cand.get("high_mem", False))
                    if high_mem and not cand_hm:
                        continue
                    # A capacity retry may change hardware, never the billing principal.
                    if cand_acc and cand_acc != aid:
                        continue
                    cand_aid, cand_acc = aid, account
                    sig = (cand_aid, cand_hw, cand_hm)
                    if sig in tried:
                        continue
                    tried.add(sig)

                    if self.budget_gate_checker is not None:
                        cand_allowed, _ = self.budget_gate_checker(
                            cand_hw, cand_hm, estimated_minutes, False, cand_acc
                        )
                        if not cand_allowed:
                            continue

                    try:
                        created = self.create_runtime(
                            accelerator=cand_hw,
                            high_mem=cand_hm,
                            probe_specs=True,
                            account=cand_acc,
                        )
                        used_aid = cand_aid
                        self._request.failover = {
                            "from_account": aid,
                            "from_accelerator": eff_hw,
                            "to_account": used_aid,
                            "to_accelerator": cand_hw,
                            "to_high_mem": cand_hm,
                            "reason": str(primary_exc),
                        }
                        if on_session_ready:
                            on_session_ready(created, True, used_aid)
                        return created, True, used_aid
                    except Exception as cand_exc:
                        if not _is_capacity_or_429_error(cand_exc):
                            raise
                        logger.warning(
                            "Failover candidate (%s on %s) failed: %s",
                            cand_hw,
                            cand_aid,
                            cand_exc,
                        )
                        continue
            raise

    def probe_runtime_specs(self, session: str = "", account: str = "") -> dict[str, Any]:
        s, aid = self.resolve_existing_session(session=session, account=account)
        specs = self._bootstrap_runtime(s, account_id=aid, probe_specs=True)
        return {
            "session": s.name,
            "endpoint": s.endpoint,
            "hardware": hardware_label(s.accelerator),
            "shape": "High-RAM" if "HIGH" in str(s.machine_shape or "").upper() else "Standard",
            "specs": specs or self.get_cached_specs(s.endpoint, aid) or {},
        }

    def stop_runtime(
        self,
        endpoint_or_name: str = "",
        account: str = "",
        *,
        guarded: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        key = (endpoint_or_name or "").strip()
        req_acc = normalize_account_id(account)
        if guarded and (not key or key.lower() == "all" or not req_acc):
            raise ValueError("请选择具体账号和实例")
        client, _, aid = self.require_client(account=account)
        if guarded and normalize_account_id(aid) != req_acc:
            raise ValueError("请选择具体账号和实例")
        scope = aid if aid != "default" else account
        synced, assignments, aid = self.sync_sessions(client=client, account=scope)
        if not assignments:
            return {"stopped": [], "count": 0, "account_id": aid, "message": "当前无活跃实例需要关闭"}

        targets: list[tuple[str, str, Optional[SessionState]]] = []
        by_ep = {s.endpoint: s for s in synced.values()}
        if not key or key.lower() == "all":
            for a in assignments:
                targets.append((a.endpoint, hardware_label(a.accelerator.value), by_ep.get(a.endpoint)))
        else:
            matched_ep = None
            if not guarded and not any(a.endpoint == key for a in assignments) and key in synced:
                matched_ep = synced[key].endpoint
            for a in assignments:
                if a.endpoint == key or a.endpoint == matched_ep:
                    targets.append((a.endpoint, hardware_label(a.accelerator.value), by_ep.get(a.endpoint)))
                    break
            if not targets:
                raise RuntimeError(f"未在当前活跃实例中找到：{key}")

        store = open_state_store(aid)
        stopped: list[dict[str, str]] = []
        for ep, hw, st in targets:
            with runtime_lock(ep), get_endpoint_lock(ep):
                if guarded and not force:
                    try:
                        busy_now = self.is_kernel_busy_remote(ep, scope)
                    except Exception as exc:
                        raise RuntimeError(
                            "无法确认实例内核是否空闲，为防误断任务已暂停停机；如需立即停止计费请点击「强制停机」"
                        ) from exc
                    if busy_now:
                        raise RuntimeError("实例仍在执行任务，请先中断任务，或再次点击「强制停机」")
                client.unassign(ep)
                if st:
                    try:
                        store.remove(st.name)
                    except Exception:
                        pass
                if self.watchdog:
                    self.watchdog.remove(ep, aid)
                stopped.append({"endpoint": ep, "hardware": hw, "name": st.name if st else ep})

        self.prune_specs_cache({a.endpoint for a in assignments} - {t[0] for t in targets}, aid)
        return {"stopped": stopped, "count": len(stopped), "account_id": aid}

    def restart_kernel(self, session: str = "", account: str = "") -> dict[str, Any]:
        s, aid = self.resolve_existing_session(session=session, account=account)
        s, aid = self.refresh_token_if_needed(s, account=account)
        store = open_state_store(aid)
        with runtime_lock(s.endpoint), get_endpoint_lock(s.endpoint):
            if self.watchdog:
                self.watchdog.mark_active(s.endpoint, aid)
            rt = ColabRuntime(s.url, s.token, session_name=s.name, kernel_id=s.kernel_id, session_id=s.session_id)
            try:
                rt.restart()
            finally:
                rt.stop(shutdown_kernel=False)
            store.add(s)
        return {"ok": True, "session": s.name, "endpoint": s.endpoint, "account_id": aid}

    def interrupt_kernel(self, session: str = "", account: str = "") -> dict[str, Any]:
        s, aid = self.resolve_existing_session(session=session, account=account)
        s, aid = self.refresh_token_if_needed(s, account=account)
        if not s.kernel_id:
            raise RuntimeError(f"会话 '{s.name}' 尚未启动内核，无法发送中断")
        url = urljoin(s.url.rstrip("/") + "/", f"api/kernels/{s.kernel_id}/interrupt")
        resp = requests.post(
            url,
            headers={"X-Colab-Runtime-Proxy-Token": s.token, "X-Colab-Client-Agent": "vscode"},
            timeout=10.0,
        )
        if not resp.ok:
            raise RuntimeError(f"中断内核失败 (HTTP {resp.status_code}): {resp.text[:200]}")
        if self.watchdog:
            self.watchdog.mark_active(s.endpoint, aid)
        return {"ok": True, "session": s.name, "endpoint": s.endpoint, "kernel_id": s.kernel_id, "account_id": aid}

    def get_web_url(self, session: str = "", account: str = "") -> dict[str, Any]:
        s, aid = self.resolve_existing_session(session=session, account=account)
        url = build_colab_web_url(s.endpoint)
        return {"ok": True, "session": s.name, "endpoint": s.endpoint, "account_id": aid, "web_url": url}

    def list_assignments_data(self, client: Client, account_id: str) -> list[dict[str, Any]]:
        synced, assignments, _ = self.sync_sessions(client=client, account=account_id)
        by_ep = {s.endpoint: s for s in synced.values()}
        rows: list[dict[str, Any]] = []
        for a in assignments:
            st = by_ep.get(a.endpoint)
            hw = hardware_label(a.accelerator.value)
            rows.append(
                {
                    "name": st.name if st else a.endpoint,
                    "endpoint": a.endpoint,
                    "hardware": hw,
                    "variant": a.variant.name,
                    "shape": shape_display_label(a.machine_shape),
                    "kernel_id": st.kernel_id if st else None,
                    "kernel_status": "busy" if (st and st.running) else "ready",
                    "last_execution": st.last_execution if st else None,
                    "web_url": build_colab_web_url(a.endpoint),
                    "specs": self.get_cached_specs(a.endpoint, account_id),
                }
            )
        return rows
