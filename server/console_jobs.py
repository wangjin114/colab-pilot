"""Async streaming execution job manager supporting BOTH Local RTX and Colab Cloud kernels."""

from __future__ import annotations

import logging
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from colab_client import ColabManager, hardware_label
from executor import CloudExecutor, strip_ansi
from local_gpu import execute_local_python, interrupt_local_kernel

logger = logging.getLogger("colab-pilot.jobs")

MAX_STREAM_CHARS = 32000
MAX_RETAINED_JOBS = 20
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
    target: str = "colab"  # "local" | "colab"
    account: str = ""
    status: str = "starting"  # starting | running | done | error | interrupted
    session: str = ""
    endpoint: str = ""
    hardware: str = "CPU"
    shape: str = "Standard"
    auto_created: bool = False
    auto_stop: bool = False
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
    local_proc: Optional[subprocess.Popen[str]] = None


class ConsoleJobManager:
    """Streams live console execution logs and supports live interrupt for Local & Colab."""

    def __init__(
        self,
        manager: ColabManager,
        executor: CloudExecutor,
        on_finished: Optional[Callable[[ConsoleJob], None]] = None,
    ) -> None:
        self._manager = manager
        self._executor = executor
        self._on_finished = on_finished
        self._lock = threading.Lock()
        self._jobs: dict[str, ConsoleJob] = {}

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
            target="local" if is_local else "colab",
            account=account,
            session=local_sess if is_local else session,
            endpoint="local" if is_local else "",
            hardware="LOCAL_GPU" if is_local else (accelerator or "CPU").upper(),
            shape="Local" if is_local else ("High-RAM" if high_mem else "Standard"),
            auto_stop=auto_stop,
        )
        with self._lock:
            self._prune_locked(now)
            self._jobs[job.job_id] = job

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

        def _on_session_ready(s: Any, was_created: bool, account_id: str) -> None:
            with self._lock:
                job.status = "running"
                job.account = account_id
                job.session = s.name
                job.endpoint = s.endpoint
                job.hardware = hardware_label(s.accelerator)
                job.auto_created = was_created

        def _on_local_proc(proc: subprocess.Popen[str]) -> None:
            with self._lock:
                job.status = "running"
                job.local_proc = proc

        def _worker() -> None:
            try:
                if is_local:
                    with self._lock:
                        if job.status == "starting":
                            job.status = "running"
                    res = execute_local_python(
                        code=cleaned,
                        timeout=timeout,
                        include_image_preview=True,
                        output_hook=_on_output,
                        on_proc_started=_on_local_proc,
                        stateful=True,
                        session=local_sess,
                    )
                else:
                    res = self._executor.run_code(
                        code=cleaned,
                        session=session,
                        accelerator=accelerator,
                        high_mem=high_mem,
                        auto_create=auto_create,
                        auto_stop=auto_stop,
                        timeout=timeout,
                        include_image_preview=True,
                        output_hook=_on_output,
                        on_session_ready=_on_session_ready,
                        account=account,
                        confirmed=confirmed,
                        pull_artifacts=pull_artifacts,
                        local_artifact_dir=local_artifact_dir,
                    )
                with self._lock:
                    job.session = res.get("session") or job.session
                    job.endpoint = res.get("endpoint") or job.endpoint
                    job.hardware = res.get("hardware") or job.hardware
                    job.shape = res.get("shape") or job.shape
                    job.auto_created = bool(res.get("auto_created", job.auto_created))
                    job.stdout = res.get("stdout", job.stdout)
                    job.stderr = res.get("stderr", job.stderr)
                    job.display = res.get("display", job.display)
                    job.errors = res.get("errors") or []
                    job.images = res.get("images") or []
                    job.image_previews = res.get("image_previews") or []
                    job.final_result = res
                    job.finished_at = time.monotonic()
                    if job.interrupt_requested and not res.get("ok"):
                        job.status = "interrupted"
                    else:
                        job.status = "done" if res.get("ok") else "error"
            except Exception as exc:
                with self._lock:
                    job.error_message = str(exc)
                    job.finished_at = time.monotonic()
                    job.status = "interrupted" if job.interrupt_requested else "error"
            finally:
                if self._on_finished is not None:
                    try:
                        self._on_finished(job)
                    except Exception:
                        pass

        threading.Thread(target=_worker, daemon=True).start()
        return self.get_job_view(job.job_id)

    def get_job_view(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError(f"未找到控制台任务：{job_id}")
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
                "ok": job.error_message is None and job.status != "error",
                "job_id": job.job_id,
                "target": job.target,
                "status": job.status,
                "finished": finished,
                "interrupt_requested": job.interrupt_requested,
                "elapsed_seconds": elapsed,
                "error": job.error_message,
                "execution": execution,
            }

    def interrupt_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError(f"未找到控制台任务：{job_id}")
            if job.finished_at is not None:
                return {"ok": True, "job_id": job.job_id, "status": job.status, "already_finished": True}
            job.interrupt_requested = True
            is_local = job.target == "local"
            proc = job.local_proc
            local_sess = job.session or "local"
            target_ep = job.endpoint or job.session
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
            if proc is not None and proc.poll() is None:
                proc.terminate()
                return {"ok": True, "job_id": job_id, "target": "local", "interrupt_requested": True}
            raise RuntimeError("本地任务进程正在初始化中，请稍候重试")

        if not target_ep:
            raise RuntimeError("云端实例仍在分配预热中，请稍候再点中断")
        res = self._manager.interrupt_kernel(session=target_ep, account=job_acc)
        return {**res, "job_id": job_id, "interrupt_requested": True, "timestamp": datetime.now(timezone.utc).isoformat()}
