"""Async streaming execution job manager supporting BOTH Local RTX and Colab Cloud kernels."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from copy import copy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import psutil

from colab_client import ColabManager, hardware_label
from executor import CloudExecutor, strip_ansi
from local_gpu import execute_local_python, interrupt_local_kernel
from settings import atomic_write_json, get_data_dir

logger = logging.getLogger("colab-pilot.jobs")

MAX_STREAM_CHARS = 32000
MAX_RETAINED_JOBS = 20
MAX_STEPS = 12
JOB_TTL_SECONDS = 900.0


def _append_capped(buf: str, chunk: str, limit: int = MAX_STREAM_CHARS) -> str:
    if not chunk:
        return buf
    combined = buf + chunk
    if len(combined) > limit:
        return "…(早期输出已截断)…\n" + combined[-(limit - 32):]
    return combined


@dataclass
class ConsoleJob:
    job_id: str
    code: str
    started_at: float
    started_wall_iso: str = ""
    target: str = "colab"  # "local" | "colab"
    account: str = ""
    status: str = "starting"  # starting | running | done | error | interrupted
    session: str = ""
    endpoint: str = ""
    hardware: str = "CPU"
    shape: str = "Standard"
    high_mem: bool = False
    auto_created: bool = False
    auto_stop: bool = False
    pull_artifacts: list[str] = field(default_factory=list)
    stdout: str = ""
    stderr: str = ""
    display: str = ""
    errors: list[dict[str, Any]] = field(default_factory=list)
    image_previews: list[dict[str, str]] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    error_message: Optional[str] = None
    interrupt_requested: bool = False
    finished_at: Optional[float] = None
    final_result: Optional[dict[str, Any]] = None
    dismissed: bool = False
    scope_dir: str = ""
    pending: list[tuple[str, str]] = field(default_factory=list)
    completed: list[dict[str, Any]] = field(default_factory=list)
    skipped: int = 0
    step_started: float = 0.0


class ConsoleJobManager:
    """Streams live console execution logs and supports live interrupt for Local & Colab."""

    def __init__(
        self,
        manager: ColabManager,
        executor: CloudExecutor,
        on_finished: Optional[Callable[[ConsoleJob], None]] = None,
        *,
        persist: bool = False,
    ) -> None:
        self._manager = manager
        self._executor = executor
        self._on_finished = on_finished
        self._persist = persist
        self._lock = threading.Lock()
        self._jobs: dict[str, ConsoleJob] = {}
        self._write_lock = threading.Lock()
        self._last_ckpt_mono: float = 0.0

    def _checkpoint_path(self) -> Path:
        return get_data_dir() / "console_job_checkpoint.json"

    def _current_scope(self) -> str:
        return str(get_data_dir()) if self._persist else ""

    def _build_job_view_locked(self, job: ConsoleJob) -> dict[str, Any]:
        end_ts = job.finished_at if job.finished_at is not None else time.monotonic()
        elapsed = round(max(0.0, end_ts - job.started_at), 2)
        finished = job.finished_at is not None
        execution = job.final_result or {
            "ok": job.status == "done",
            "target": job.target,
            "session": job.session,
            "endpoint": job.endpoint,
            "hardware": job.hardware,
            "shape": job.shape,
            "auto_created": job.auto_created,
            "elapsed_seconds": elapsed,
            "stdout": job.stdout,
            "stderr": job.stderr,
            "display": job.display,
            "images": list(job.images),
            "image_previews": list(job.image_previews),
            "errors": list(job.errors),
        }
        return {
            "ok": job.error_message is None and job.status not in {"error", "interrupted"},
            "job_id": job.job_id,
            "step": len(job.completed) + 1,
            "max_steps": MAX_STEPS,
            "completed_steps": list(job.completed),
            "queue": [{"id": key, "title": src.splitlines()[0][:90]} for key, src in job.pending],
            "skipped": job.skipped,
            "code": job.code,
            "started_at": job.started_wall_iso,
            "target": job.target,
            "account": job.account,
            "high_mem": job.high_mem,
            "auto_stop": job.auto_stop,
            "pull_artifacts": list(job.pull_artifacts),
            "status": job.status,
            "finished": finished,
            "interrupt_requested": job.interrupt_requested,
            "elapsed_seconds": elapsed,
            "error": job.error_message,
            "execution": execution,
        }

    def _persist_job(self, job: ConsoleJob, *, force: bool = False) -> None:
        if not self._persist:
            return
        with self._write_lock:
            self._write_checkpoint(job, force)

    def _write_checkpoint(self, job: ConsoleJob, force: bool) -> None:
        now_mono = time.monotonic()
        with self._lock:
            if any(j is not job and j.started_at > job.started_at and j.scope_dir == job.scope_dir
                   for j in self._jobs.values()):
                return
            if not force and (now_mono - self._last_ckpt_mono) < 0.8:
                return
            self._last_ckpt_mono = now_mono
            payload = {
                "pid": os.getpid(),
                "saved_at_epoch": time.time(),
                "dismissed": job.dismissed,
                **self._build_job_view_locked(job),
            }
            # Pending source is memory-only. A checkpoint is never a work order.
            payload["pending_count"] = len(payload.pop("queue"))
            ckpt_path = Path(job.scope_dir) / "console_job_checkpoint.json" if job.scope_dir else self._checkpoint_path()
        try:
            atomic_write_json(ckpt_path, payload)
        except OSError:
            pass

    def has_running_jobs(self) -> bool:
        with self._lock:
            return any(job.finished_at is None for job in self._jobs.values())

    def _prune_locked(self, now: float) -> None:
        expired = [
            jid
            for jid, job in self._jobs.items()
            if job.finished_at is not None and (now - job.finished_at) > JOB_TTL_SECONDS
        ]
        for jid in expired:
            self._jobs.pop(jid, None)
        if len(self._jobs) > MAX_RETAINED_JOBS:
            done_jobs = sorted(
                (j for j in self._jobs.values() if j.finished_at is not None),
                key=lambda j: j.finished_at or 0.0,
            )
            while len(self._jobs) > MAX_RETAINED_JOBS and done_jobs:
                self._jobs.pop(done_jobs.pop(0).job_id, None)

    def _live_locked(self, job_id: str) -> ConsoleJob:
        job = self._jobs.get(job_id)
        if not job or job.scope_dir != self._current_scope() or job.finished_at is not None:
            raise ValueError("该任务已结束或不属于当前服务")
        return job

    def enqueue(self, job_id: str, code: str) -> dict[str, Any]:
        src = code.strip()
        if not src or len(src) > 100_000:
            raise ValueError("排队代码需为 1 至 100000 个字符")
        with self._lock:
            job = self._live_locked(job_id)
            if job.interrupt_requested or job.status != "running":
                raise ValueError("请等待任务进入运行状态")
            if job.target == "colab" and (job.auto_stop or not job.endpoint or not job.account):
                raise ValueError("自动关机任务或未确认实例不支持追加执行")
            if 1 + len(job.completed) + len(job.pending) >= MAX_STEPS:
                raise ValueError(f"单次任务最多 {MAX_STEPS} 步")
            job.pending.append((uuid.uuid4().hex[:12], src))
            view = self._build_job_view_locked(job)
        self._persist_job(job, force=True)
        return view

    def dequeue(self, job_id: str, item_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._live_locked(job_id)
            for i, (key, _) in enumerate(job.pending):
                if key == item_id:
                    job.pending.pop(i)
                    break
            else:
                raise ValueError("步骤已启动或已移除")
            view = self._build_job_view_locked(job)
        self._persist_job(job, force=True)
        return view

    def start_job(
        self,
        *,
        code: str,
        target: str = "colab",
        session: str = "",
        accelerator: str = "",
        high_mem: bool = False,
        auto_create: bool = True,
        auto_stop: bool = False,
        timeout: float = 300.0,
        account: str = "",
        confirmed: bool = False,
        pull_artifacts: Optional[list[str]] = None,
        local_artifact_dir: str = "",
    ) -> dict[str, Any]:
        cleaned = (code or "").strip()
        if not cleaned:
            raise ValueError("请先输入 Python 代码或 !shell 命令")

        now = time.monotonic()
        is_local = target == "local"
        local_sess = (session or "local").strip() or "local"
        job = ConsoleJob(
            job_id=uuid.uuid4().hex[:12],
            code=cleaned,
            started_at=now,
            step_started=now,
            started_wall_iso=datetime.now(timezone.utc).isoformat(),
            target="local" if is_local else "colab",
            account=account,
            session=local_sess if is_local else session,
            endpoint="local" if is_local else "",
            hardware="LOCAL_GPU" if is_local else (accelerator or "CPU").upper(),
            shape="Local" if is_local else ("High-RAM" if high_mem else "Standard"),
            high_mem=False if is_local else bool(high_mem),
            auto_stop=auto_stop,
            pull_artifacts=[str(x).strip() for x in (pull_artifacts or []) if str(x).strip()],
            scope_dir=self._current_scope(),
        )
        with self._lock:
            self._prune_locked(now)
            if any(j.scope_dir == job.scope_dir and j.finished_at is None for j in self._jobs.values()):
                raise ValueError("当前控制台已有运行中的任务，请使用追加执行")
            self._jobs[job.job_id] = job
        self._persist_job(job, force=True)

        def _on_output(out: dict[str, Any]) -> None:
            otype = out.get("output_type")
            with self._lock:
                if job.status == "starting":
                    job.status = "running"
                if otype == "stream":
                    txt = strip_ansi(str(out.get("text") or ""))
                    if out.get("name") == "stderr":
                        job.stderr = _append_capped(job.stderr, txt)
                    else:
                        job.stdout = _append_capped(job.stdout, txt)
                elif "data" in out:
                    data = out.get("data") or {}
                    plain = data.get("text/plain")
                    if isinstance(plain, list):
                        plain = "".join(plain)
                    if plain:
                        job.display = _append_capped(job.display, strip_ansi(str(plain)) + "\n")
                elif otype == "error":
                    tb = [strip_ansi(str(line)) for line in (out.get("traceback") or [])]
                    job.errors.append(
                        {
                            "ename": str(out.get("ename") or "Error"),
                            "evalue": strip_ansi(str(out.get("evalue") or "")),
                            "traceback": "\n".join(tb),
                        }
                    )
            self._persist_job(job, force=False)

        def _on_session_ready(s: Any, was_created: bool, account_id: str) -> None:
            with self._lock:
                if job.completed and (was_created or account_id != job.account or s.endpoint != job.endpoint):
                    raise RuntimeError("原账号或实例已变化，已停止排队执行")
                job.status = "running"
                job.account = account_id
                job.session = s.name
                job.endpoint = s.endpoint
                job.hardware = hardware_label(s.accelerator)
                job.auto_created = was_created
            self._persist_job(job, force=True)

        kernel = None

        def _check_kernel(identity: Any) -> None:
            nonlocal kernel
            with self._lock:
                if job.interrupt_requested:
                    raise RuntimeError("已取消执行")
                if job.completed and (not kernel or kernel != identity):
                    raise RuntimeError("原内核已断开或重启，已停止排队执行")
                kernel = identity

        def _run_step() -> dict[str, Any]:
            if is_local:
                with self._lock:
                    job.status = "running"
                return execute_local_python(
                    code=job.code, timeout=timeout, include_image_preview=True,
                    output_hook=_on_output, stateful=True, session=local_sess,
                    kernel_guard=_check_kernel,
                )
            follow = bool(job.completed)
            return self._executor.run_code(
                code=job.code,
                session=job.endpoint if follow else session,
                accelerator="" if follow else accelerator,
                high_mem=high_mem,
                auto_create=False if follow else auto_create,
                auto_stop=False if follow else auto_stop,
                timeout=timeout,
                include_image_preview=True,
                output_hook=_on_output,
                on_session_ready=_on_session_ready,
                account=job.account if follow else account,
                confirmed=False if follow else confirmed,
                pull_artifacts=None if follow else pull_artifacts,
                local_artifact_dir=local_artifact_dir,
                kernel_guard=_check_kernel,
            )

        def _worker() -> None:
            while True:
                try:
                    res = _run_step()
                except Exception as exc:
                    res = {"ok": False, "error": str(exc)}
                with self._lock:
                    now = time.monotonic()
                    job.error_message = res.get("error")
                    job.status = "done" if res.get("ok") else "error"
                    if job.interrupt_requested and (not res.get("ok") or job.skipped):
                        job.status = "interrupted"
                    if not job.error_message:
                        job.final_result = res
                        job.session = res.get("session") or job.session
                        job.endpoint = res.get("endpoint") or job.endpoint
                        job.hardware = res.get("hardware") or job.hardware
                        job.shape = res.get("shape") or job.shape
                        job.auto_created = bool(res.get("auto_created", job.auto_created))
                    ended = copy(job)
                    ended.pending = []
                    ended.completed = list(job.completed)
                    ended.started_at = job.step_started
                    ended.finished_at = now
                    advance = job.status == "done" and bool(job.pending)
                    if advance:
                        text = "\n".join(str(res[k]) for k in ("stdout", "display", "stderr") if res.get(k))
                        job.completed.append({
                            "title": job.code.splitlines()[0][:90],
                            "seconds": round(now - job.step_started, 2),
                            "output": _append_capped("", text, 4096),
                        })
                        _, job.code = job.pending.pop(0)
                        job.step_started = now
                        job.status = "starting"
                        job.stdout = job.stderr = job.display = ""
                        job.errors = []
                        job.final_result = None
                    else:
                        job.skipped += len(job.pending)
                        job.pending.clear()
                        job.finished_at = now
                self._persist_job(job, force=True)
                if self._on_finished is not None:
                    try:
                        self._on_finished(ended)
                    except Exception:
                        logger.exception("Could not save console history")
                if not advance:
                    break

        threading.Thread(target=_worker, daemon=True).start()
        return self.get_job_view(job.job_id)

    def get_job_view(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job.scope_dir == self._current_scope():
                return self._build_job_view_locked(job)
        if self._persist:
            rec = self.get_recoverable_job_view()
            if rec and rec.get("job_id") == job_id:
                return rec
        raise KeyError(f"未找到控制台任务：{job_id}")

    def get_recoverable_job_view(self) -> Optional[dict[str, Any]]:
        now = time.monotonic()
        scope = self._current_scope()
        with self._lock:
            self._prune_locked(now)
            scoped = [
                j
                for j in self._jobs.values()
                if not j.dismissed and (not self._persist or j.scope_dir == scope)
            ]
            running = [j for j in scoped if j.finished_at is None]
            if running:
                latest_run = max(running, key=lambda j: j.started_at)
                return {**self._build_job_view_locked(latest_run), "recovered": True}
            recent_done = [
                j
                for j in scoped
                if j.finished_at is not None and (now - j.finished_at) <= JOB_TTL_SECONDS
            ]
            if recent_done:
                latest_done = max(recent_done, key=lambda j: j.finished_at or 0.0)
                return {**self._build_job_view_locked(latest_done), "recovered": True}

        if not self._persist:
            return None
        path = self._checkpoint_path()
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict) or raw.get("dismissed") or not raw.get("job_id"):
            return None

        saved_at = float(raw.get("saved_at_epoch") or 0.0)
        age = max(0.0, time.time() - saved_at) if saved_at > 0 else 999999.0
        view = {k: v for k, v in raw.items() if k not in {"pid", "saved_at_epoch", "dismissed"}}
        if not raw.get("finished"):
            if age > 86400.0:
                return None
            saved_pid = int(raw.get("pid") or -1)
            if saved_pid == os.getpid() or not psutil.pid_exists(saved_pid):
                msg = (
                    str(raw.get("error") or "").strip()
                    or "本地服务已重启，前次控制台实时流已断开；已恢复代码与断连前输出（若为云端任务，可在算力总览查看实例状态）"
                )
                view["skipped"] = view.get("skipped", 0) + view.pop("pending_count", 0)
                exec_obj = dict(raw.get("execution") or {})
                errs = list(exec_obj.get("errors") or [])
                if not errs:
                    errs.append({"ename": "ConnectionInterrupted", "evalue": msg, "traceback": ""})
                exec_obj["errors"] = errs
                exec_obj["ok"] = False
                return {
                    **view,
                    "ok": False,
                    "status": "interrupted",
                    "finished": True,
                    "error": msg,
                    "execution": exec_obj,
                    "recovered": True,
                    "recovered_after_restart": True,
                }
            # Only the process owning the worker can change its queue or interrupt it.
            return {**view, "recovered": True, "read_only": True}

        if age <= JOB_TTL_SECONDS:
            return {**view, "recovered": True}
        return None

    def dismiss_job(self, job_id: str = "") -> dict[str, Any]:
        target_id = (job_id or "").strip()
        scope = self._current_scope()
        with self._lock:
            for j in self._jobs.values():
                if self._persist and j.scope_dir != scope:
                    continue
                if not target_id or j.job_id == target_id:
                    if j.finished_at is not None or j.job_id == target_id:
                        j.dismissed = True
        if self._persist:
            path = self._checkpoint_path()
            if path.exists():
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict) and (not target_id or raw.get("job_id") == target_id):
                        raw["dismissed"] = True
                        atomic_write_json(path, raw)
                except (OSError, json.JSONDecodeError):
                    pass
        return {"ok": True, "job_id": target_id, "status": "dismissed"}

    def interrupt_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.scope_dir != self._current_scope():
                raise KeyError(f"未找到控制台任务：{job_id}")
            if job.finished_at is not None:
                return {"ok": True, "job_id": job.job_id, "status": job.status, "already_finished": True}
            job.interrupt_requested = True
            job.skipped += len(job.pending)
            job.pending.clear()
            if job.status == "starting" and job.completed:
                return {"ok": True, "job_id": job_id, "interrupt_requested": True}
            is_local = job.target == "local"
            local_sess = job.session or "local"
            target_ep = job.endpoint
            job_acc = job.account

        if is_local:
            intr_res = interrupt_local_kernel(session=local_sess)
            if intr_res.get("ok"):
                return {
                    **intr_res,
                    "ok": True,
                    "job_id": job_id,
                    "target": "local",
                    "interrupt_requested": True,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            raise RuntimeError("本地任务进程正在初始化中，请稍候重试")

        if not target_ep:
            raise RuntimeError("云端实例仍在分配预热中，请稍候再点中断")
        res = self._manager.interrupt_kernel(session=target_ep, account=job_acc)
        return {**res, "job_id": job_id, "interrupt_requested": True, "timestamp": datetime.now(timezone.utc).isoformat()}
