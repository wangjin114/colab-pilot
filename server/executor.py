"""Cloud Jupyter Kernel execution engine for Python, Shell, Notebooks, and package installs."""

from __future__ import annotations

import base64
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote, urljoin

import nbformat
import requests
from colab_cli.runtime import ColabRuntime
from colab_cli.state import SessionState
from colab_cli.utils import is_terminal_error

from auth import open_state_store
from colab_client import ColabManager, build_env_prelude, get_endpoint_lock, hardware_label
from settings import record_runtime_activity, runtime_lock

logger = logging.getLogger("colab-pilot.executor")

ANSI_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
MAX_OUTPUT_CHARS = 24000
TITLE_REGEX = re.compile(r"^\s*#\s*@title\s+(.*)", re.MULTILINE)


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "")


def truncate_text(text: str, limit: int = MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    if not text or limit <= 0 or len(text) <= limit:
        return text, False
    head = limit // 2
    tail = limit - head
    omitted = len(text) - limit
    return (
        f"{text[:head]}\n\n... [输出过长，已安全截断中间 {omitted} 字符 / omitted {omitted} chars] ...\n\n{text[-tail:]}",
        True,
    )


def extract_kernel_outputs(
    outputs: list[dict[str, Any]],
    save_images_dir: str = "",
    include_image_preview: bool = True,
    prefix: str = "colab_fig",
    max_output_chars: Optional[int] = MAX_OUTPUT_CHARS,
) -> dict[str, Any]:
    stdout_parts: list[str] = []
    stderr_parts: list[str] = []
    display_parts: list[str] = []
    image_previews: list[dict[str, str]] = []
    saved_images: list[str] = []
    errors: list[dict[str, Any]] = []

    img_dir: Optional[Path] = None
    if save_images_dir:
        img_dir = Path(save_images_dir).expanduser().resolve()
        img_dir.mkdir(parents=True, exist_ok=True)

    img_idx = 0
    for msg in outputs or []:
        otype = msg.get("output_type")
        if otype == "stream":
            txt = strip_ansi(str(msg.get("text") or ""))
            if msg.get("name") == "stderr":
                stderr_parts.append(txt)
            else:
                stdout_parts.append(txt)
        elif otype in {"execute_result", "display_data"}:
            data = msg.get("data") or {}
            if "text/plain" in data:
                val = data["text/plain"]
                if isinstance(val, list):
                    val = "".join(val)
                display_parts.append(strip_ansi(str(val)))
            for mime in ("image/png", "image/jpeg"):
                if mime in data:
                    raw = data[mime]
                    if isinstance(raw, list):
                        raw = "".join(raw)
                    b64 = str(raw).strip()
                    img_idx += 1
                    if img_dir is not None:
                        ext = "png" if mime == "image/png" else "jpg"
                        out_p = img_dir / f"{prefix}_{img_idx}.{ext}"
                        out_p.write_bytes(base64.b64decode(b64))
                        saved_images.append(str(out_p))
                    if include_image_preview:
                        image_previews.append({"mime": mime, "data_b64": b64})
        elif otype == "error":
            tb = [strip_ansi(str(line)) for line in (msg.get("traceback") or [])]
            errors.append(
                {
                    "ename": str(msg.get("ename") or "Error"),
                    "evalue": strip_ansi(str(msg.get("evalue") or "")),
                    "traceback": "\n".join(tb),
                }
            )

    limit = int(max_output_chars) if (max_output_chars is not None and max_output_chars > 0) else 0
    stdout_text, stdout_trunc = truncate_text("".join(stdout_parts), limit=limit)
    stderr_text, stderr_trunc = truncate_text("".join(stderr_parts), limit=limit)
    display_text, display_trunc = truncate_text("\n".join(display_parts), limit=limit)

    return {
        "stdout": stdout_text,
        "stderr": stderr_text,
        "display": display_text,
        "images": saved_images,
        "image_previews": image_previews,
        "errors": errors,
        "truncated": stdout_trunc or stderr_trunc or display_trunc,
    }


class CloudExecutor:
    """Executes code, shell commands, Jupyter notebooks, and package installs on Colab VMs."""

    def __init__(
        self,
        manager: ColabManager,
        artifact_puller: Optional[Callable[[list[str], str, str, str], dict[str, Any]]] = None,
    ) -> None:
        self.manager = manager
        self.artifact_puller = artifact_puller

    def _finish_session(self, s: SessionState, aid: str, target: dict[str, Any],
                        auto_stop: bool, patterns: Optional[list[str]], local_dir: str) -> None:
        paths = [p.strip() for p in patterns or [] if p.strip()]
        target["auto_stopped"] = False
        if paths:
            try:
                if not self.artifact_puller:
                    raise RuntimeError("未配置产物下载器")
                result = self.artifact_puller(paths, local_dir, s.name, aid)
                target["pulled_artifacts"] = result.get("files") or []
                target["artifact_dir"] = result.get("local_dir")
                errors = result.get("errors") or []
                if not errors and (not target["pulled_artifacts"] or result.get("ok") is False):
                    errors = [{"error": "未完整下载指定产物"}]
            except Exception as exc:
                target["pulled_artifacts"] = []
                errors = [{"error": str(exc)}]
            target["artifact_pull_errors"] = errors
            if errors:
                target["ok"] = False
                if auto_stop:
                    target["auto_stop_error"] = "产物回传失败，已取消本次自动关机。实例可能继续计费，闲置守卫仍生效。"
                return
        if auto_stop:
            try:
                self.manager.stop_runtime(s.endpoint, account=aid)
                target["auto_stopped"] = True
            except Exception as exc:
                target["auto_stop_error"] = str(exc)

    def _execute_on_session(
        self,
        s: SessionState,
        account_id: str,
        code: str,
        timeout: float = 180.0,
        output_hook: Optional[Callable[[dict[str, Any]], None]] = None,
        *,
        label: str = "code",
        allow_retry: bool = True,
        kernel_guard: Optional[Callable[[Any], None]] = None,
    ) -> list[dict[str, Any]]:
        s, account_id = self.manager.refresh_token_if_needed(s, account=account_id)
        store = open_state_store(account_id)
        with get_endpoint_lock(s.endpoint):
            s.running = label
            s.last_execution = (label, None, datetime.now(timezone.utc).isoformat())
            store.add(s)
            record_runtime_activity(s.endpoint, account_id, busy=True, label=label)
            if self.manager.watchdog:
                self.manager.watchdog.set_busy(s.endpoint, True, account_id)
            try:
                def _run_once(cur_s: SessionState) -> list[dict[str, Any]]:
                    if kernel_guard:
                        kernel_guard(cur_s.kernel_id)
                    was_fresh = not bool(cur_s.kernel_id)

                    def on_k(kid: str) -> None:
                        if kernel_guard:
                            kernel_guard(kid)
                        cur_s.kernel_id = kid
                        store.add(cur_s)

                    def on_s(sid: str) -> None:
                        cur_s.session_id = sid
                        store.add(cur_s)

                    rt = ColabRuntime(
                        cur_s.url,
                        cur_s.token,
                        session_name=cur_s.name,
                        kernel_id=cur_s.kernel_id,
                        session_id=cur_s.session_id,
                        on_kernel_started=on_k,
                        on_session_started=on_s,
                    )
                    try:
                        if was_fresh:
                            rt.execute_code(
                                "import os; os.makedirs('/content', exist_ok=True); os.chdir('/content')",
                                timeout=30.0,
                            )
                        return rt.execute_code(code, timeout=float(timeout), output_hook=output_hook)
                    finally:
                        rt.stop(shutdown_kernel=False)

                had_kernel = bool(s.kernel_id)
                try:
                    return _run_once(s)
                except Exception as exc:
                    if allow_retry and had_kernel and is_terminal_error(exc):
                        logger.warning(
                            "Detected dead kernel on %s (%s); clearing kernel state and retrying once",
                            s.endpoint,
                            exc,
                        )
                        s.kernel_id = None
                        s.session_id = None
                        s.token_expires_at = None
                        store.add(s)
                        s, account_id = self.manager.refresh_token_if_needed(s, account=account_id)
                        store = open_state_store(account_id)
                        s.running = label
                        s.last_execution = (label, None, datetime.now(timezone.utc).isoformat())
                        store.add(s)
                        return _run_once(s)
                    raise
            finally:
                s.running = None
                try:
                    store.add(s)
                except Exception:
                    pass
                record_runtime_activity(s.endpoint, account_id, busy=False)
                if self.manager.watchdog:
                    self.manager.watchdog.set_busy(s.endpoint, False, account_id)

    def run_code(
        self,
        *,
        code: str = "",
        file_path: str = "",
        session: str = "",
        accelerator: str = "",
        high_mem: bool = False,
        auto_create: bool = True,
        auto_stop: bool = False,
        timeout: float = 180.0,
        save_images_dir: str = "",
        include_image_preview: bool = True,
        env: Optional[dict[str, str]] = None,
        output_hook: Optional[Callable[[dict[str, Any]], None]] = None,
        on_session_ready: Optional[Callable[[SessionState, bool, str], None]] = None,
        kernel_guard: Optional[Callable[[Any], None]] = None,
        account: str = "",
        pull_artifacts: Optional[list[str]] = None,
        local_artifact_dir: str = "",
        confirmed: bool = False,
        estimated_minutes: float = 15.0,
        max_output_chars: Optional[int] = MAX_OUTPUT_CHARS,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        src = code
        if file_path:
            p = Path(file_path).expanduser().resolve()
            if not p.exists():
                raise FileNotFoundError(f"未找到本地脚本：{p}")
            src = p.read_text(encoding="utf-8")
        if not (src or "").strip():
            raise ValueError("请提供 code 或 file_path")

        prelude = build_env_prelude(env)
        if prelude:
            src = prelude + "\n" + src

        s, created, aid = self.manager.resolve_or_create_session(
            session=session,
            accelerator=accelerator,
            high_mem=high_mem,
            auto_create=auto_create,
            account=account,
            on_session_ready=on_session_ready,
            estimated_minutes=estimated_minutes,
            confirmed=confirmed,
        )
        with runtime_lock(s.endpoint):
            res: dict[str, Any] = {
                "ok": False,
                "target": "colab",
                "account_id": aid,
                "session": s.name,
                "endpoint": s.endpoint,
                "hardware": hardware_label(s.accelerator),
                "shape": "High-RAM" if "HIGH" in str(s.machine_shape or "").upper() else "Standard",
                "auto_created": created,
                "auto_stopped": False,
            }
            try:
                if getattr(self._execute_on_session, "__func__", None) is CloudExecutor._execute_on_session:
                    raw = self._execute_on_session(
                        s,
                        aid,
                        src,
                        timeout=timeout,
                        output_hook=output_hook,
                        label=Path(file_path).name if file_path else "code",
                        kernel_guard=kernel_guard,
                        allow_retry=kernel_guard is None,
                    )
                else:
                    raw = self._execute_on_session(s, aid, src, timeout=timeout, output_hook=output_hook)
                parsed = extract_kernel_outputs(
                    raw,
                    save_images_dir=save_images_dir,
                    include_image_preview=include_image_preview,
                    max_output_chars=max_output_chars,
                )
                res.update(parsed)
                res["ok"] = len(parsed["errors"]) == 0
            finally:
                res["elapsed_seconds"] = round(time.perf_counter() - started, 2)
                self._finish_session(s, aid, res, auto_stop, pull_artifacts, local_artifact_dir)
            return res

    def run_shell(
        self,
        *,
        command: str,
        cwd: str = "",
        session: str = "",
        accelerator: str = "",
        high_mem: bool = False,
        auto_create: bool = True,
        auto_stop: bool = False,
        timeout: float = 180.0,
        account: str = "",
        pull_artifacts: Optional[list[str]] = None,
        local_artifact_dir: str = "",
        confirmed: bool = False,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        s, created, aid = self.manager.resolve_or_create_session(
            session=session,
            accelerator=accelerator,
            high_mem=high_mem,
            auto_create=auto_create,
            account=account,
            confirmed=confirmed,
        )
        with runtime_lock(s.endpoint):
            wrapper = (
                "import json as _j, os as _o, subprocess as _s\n"
                f"_cwd = {cwd!r} or _o.getcwd()\n"
                f"_r = _s.run({command!r}, shell=True, cwd=_cwd, capture_output=True, text=True)\n"
                "print('__CPILOT_SH__' + _j.dumps({'rc': _r.returncode, 'out': _r.stdout, 'err': _r.stderr}))\n"
            )
            res: dict[str, Any] = {
                "ok": False,
                "target": "colab",
                "account_id": aid,
                "session": s.name,
                "endpoint": s.endpoint,
                "hardware": hardware_label(s.accelerator),
                "auto_created": created,
                "auto_stopped": False,
                "exit_code": -1,
                "stdout": "",
                "stderr": "",
            }
            try:
                if getattr(self._execute_on_session, "__func__", None) is CloudExecutor._execute_on_session:
                    raw = self._execute_on_session(s, aid, wrapper, timeout=timeout, label="shell")
                else:
                    raw = self._execute_on_session(s, aid, wrapper, timeout=timeout)
                parsed = extract_kernel_outputs(raw, include_image_preview=False, max_output_chars=0)
                if parsed["errors"]:
                    err_txt = parsed["errors"][0].get("traceback") or parsed["errors"][0].get("evalue") or ""
                    res["stderr"], err_trunc = truncate_text(err_txt)
                    res["truncated"] = err_trunc
                else:
                    payload = None
                    for line in parsed["stdout"].splitlines():
                        if line.startswith("__CPILOT_SH__"):
                            payload = json.loads(line[len("__CPILOT_SH__"):])
                            break
                    if payload is not None:
                        res["exit_code"] = int(payload.get("rc", -1))
                        out_txt, out_trunc = truncate_text(str(payload.get("out") or ""))
                        err_txt, err_trunc = truncate_text(str(payload.get("err") or ""))
                        res["stdout"] = out_txt
                        res["stderr"] = err_txt
                        res["truncated"] = out_trunc or err_trunc
                        res["ok"] = res["exit_code"] == 0
                    else:
                        out_txt, out_trunc = truncate_text(parsed["stdout"])
                        err_txt, err_trunc = truncate_text(parsed["stderr"])
                        res["stdout"] = out_txt
                        res["stderr"] = err_txt
                        res["truncated"] = out_trunc or err_trunc
                        res["exit_code"] = 0
                        res["ok"] = True
            finally:
                res["elapsed_seconds"] = round(time.perf_counter() - started, 2)
                self._finish_session(s, aid, res, auto_stop, pull_artifacts, local_artifact_dir)
            return res

    def install_packages(
        self,
        *,
        packages: list[str],
        requirements_file: str = "",
        session: str = "",
        accelerator: str = "",
        high_mem: bool = False,
        auto_create: bool = True,
        timeout: float = 300.0,
        account: str = "",
        confirmed: bool = False,
    ) -> dict[str, Any]:
        pkg_list = [str(p).strip() for p in (packages or []) if str(p).strip()]
        req_bytes: Optional[bytes] = None
        if requirements_file:
            req_p = Path(requirements_file).expanduser().resolve()
            if not req_p.exists():
                raise FileNotFoundError(f"未找到 requirements 文件：{req_p}")
            req_bytes = req_p.read_bytes()

        if not pkg_list and (req_bytes is None or not req_bytes.strip()):
            raise ValueError("请提供包名列表或有效的 requirements_file")

        if req_bytes is not None:
            s, created, aid = self.manager.resolve_or_create_session(
                session=session,
                accelerator=accelerator,
                high_mem=high_mem,
                auto_create=auto_create,
                account=account,
                confirmed=confirmed,
            )
            s, aid = self.manager.refresh_token_if_needed(s, account=aid)
            tmp_name = f".cpilot_req_{uuid.uuid4().hex[:10]}.txt"
            tmp_rel = f"content/{tmp_name}"
            remote_req_path = f"/content/{tmp_name}"
            put_url = urljoin(s.url.rstrip("/") + "/", f"api/contents/{quote(tmp_rel, safe='/')}")
            headers = {
                "X-Colab-Runtime-Proxy-Token": s.token,
                "X-Colab-Client-Agent": "vscode",
                "Content-Type": "application/json",
            }
            resp = requests.put(
                put_url,
                headers=headers,
                json={
                    "type": "file",
                    "format": "base64",
                    "content": base64.b64encode(req_bytes).decode("ascii"),
                },
                timeout=60.0,
            )
            if not resp.ok:
                raise RuntimeError(f"上传 requirements 文件失败 (HTTP {resp.status_code}): {resp.text[:200]}")

            snippet = (
                "import os, shutil, subprocess, sys\n"
                f"req_path = {remote_req_path!r}\n"
                f"pkgs = {pkg_list!r}\n"
                "try:\n"
                "    uv = shutil.which('uv')\n"
                "    cmd = [uv, 'pip', 'install', '--system', '-r', req_path, *pkgs] if uv else [sys.executable, '-m', 'pip', 'install', '-r', req_path, *pkgs]\n"
                "    res = subprocess.run(cmd, capture_output=True, text=True)\n"
                "    print(res.stdout)\n"
                "    if res.stderr: print(res.stderr, file=sys.stderr)\n"
                "    if res.returncode != 0: raise RuntimeError(f'依赖安装失败，退出码 {res.returncode}')\n"
                "finally:\n"
                "    try:\n"
                "        if os.path.exists(req_path): os.remove(req_path)\n"
                "    except OSError:\n"
                "        pass\n"
            )
            try:
                out = self.run_code(
                    code=snippet,
                    session=s.name,
                    auto_create=False,
                    auto_stop=False,
                    timeout=timeout,
                    include_image_preview=False,
                    account=aid,
                    confirmed=confirmed,
                )
                out["auto_created"] = created
                return out
            finally:
                try:
                    requests.delete(put_url, headers=headers, timeout=10.0)
                except Exception:
                    pass

        snippet = (
            "import shutil, subprocess, sys\n"
            f"pkgs = {pkg_list!r}\n"
            "uv = shutil.which('uv')\n"
            "cmd = [uv, 'pip', 'install', '--system', *pkgs] if uv else [sys.executable, '-m', 'pip', 'install', *pkgs]\n"
            "res = subprocess.run(cmd, capture_output=True, text=True)\n"
            "print(res.stdout)\n"
            "if res.stderr: print(res.stderr, file=sys.stderr)\n"
            "if res.returncode != 0: raise RuntimeError(f'依赖安装失败，退出码 {res.returncode}')\n"
        )
        return self.run_code(
            code=snippet,
            session=session,
            accelerator=accelerator,
            high_mem=high_mem,
            auto_create=auto_create,
            auto_stop=False,
            timeout=timeout,
            include_image_preview=False,
            account=account,
            confirmed=confirmed,
        )

    def run_notebook(
        self,
        *,
        notebook_path: str,
        output_path: str = "",
        in_place: bool = True,
        cell_indices: Optional[list[int]] = None,
        stop_on_error: bool = True,
        session: str = "",
        accelerator: str = "",
        high_mem: bool = False,
        auto_create: bool = True,
        auto_stop: bool = False,
        timeout: float = 300.0,
        save_images_dir: str = "",
        account: str = "",
        pull_artifacts: Optional[list[str]] = None,
        local_artifact_dir: str = "",
        confirmed: bool = False,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        nb_file = Path(notebook_path).expanduser().resolve()
        if not nb_file.exists():
            raise FileNotFoundError(f"未找到 Notebook 文件：{nb_file}")
        nb = nbformat.read(str(nb_file), as_version=4)

        s, created, aid = self.manager.resolve_or_create_session(
            session=session,
            accelerator=accelerator,
            high_mem=high_mem,
            auto_create=auto_create,
            account=account,
            confirmed=confirmed,
            estimated_minutes=20.0,
        )
        with runtime_lock(s.endpoint):
            wanted = set(cell_indices) if cell_indices is not None else None
            executed = 0
            failed_cell: Optional[int] = None
            cell_results: list[dict[str, Any]] = []
            saved_images: list[str] = []
            dest: Optional[Path] = None
            pull_meta: dict[str, Any] = {}
            is_native_exec = getattr(self._execute_on_session, "__func__", None) is CloudExecutor._execute_on_session

            record_runtime_activity(s.endpoint, aid, busy=True, label=f"notebook:{nb_file.name}")
            try:
                for idx, cell in enumerate(nb.cells):
                    if not getattr(cell, "id", None):
                        cell.id = str(uuid.uuid4())
                    if cell.cell_type != "code":
                        continue
                    if wanted is not None and idx not in wanted:
                        continue
                    src = str(cell.source or "")
                    if not src.strip():
                        continue
                    title_match = TITLE_REGEX.search(src)
                    title = title_match.group(1).strip() if title_match else ""
                    if is_native_exec:
                        raw = self._execute_on_session(
                            s,
                            aid,
                            src,
                            timeout=timeout,
                            label=f"notebook:cell_{idx}",
                            allow_retry=(executed == 0),
                        )
                    else:
                        raw = self._execute_on_session(s, aid, src, timeout=timeout)
                    parsed = extract_kernel_outputs(
                        raw,
                        save_images_dir=save_images_dir,
                        include_image_preview=False,
                        prefix=f"nb_c{idx}",
                    )
                    saved_images.extend(parsed["images"])

                    nb_outs = []
                    for msg in raw or []:
                        otype = msg.get("output_type")
                        if otype == "stream":
                            nb_outs.append(nbformat.v4.new_output("stream", name=msg.get("name", "stdout"), text=msg.get("text", "")))
                        elif otype in {"execute_result", "display_data"}:
                            nb_outs.append(nbformat.v4.new_output(otype, data=msg.get("data", {}), metadata=msg.get("metadata", {})))
                        elif otype == "error":
                            nb_outs.append(
                                nbformat.v4.new_output(
                                    "error",
                                    ename=msg.get("ename", "Error"),
                                    evalue=msg.get("evalue", ""),
                                    traceback=msg.get("traceback", []),
                                )
                            )
                    cell.outputs = nb_outs
                    executed += 1
                    cell.execution_count = executed
                    err_obj = parsed["errors"][0] if parsed["errors"] else None
                    cell_results.append(
                        {
                            "cell_index": idx,
                            "title": title,
                            "ok": err_obj is None,
                            "stdout_preview": parsed["stdout"][:300],
                            "error": err_obj["evalue"] if err_obj else None,
                            "truncated": parsed["truncated"],
                        }
                    )
                    if err_obj is not None:
                        failed_cell = idx
                        if stop_on_error:
                            break

                dest = Path(output_path).expanduser().resolve() if output_path else (nb_file if in_place else None)
                if dest is not None:
                    nbformat.write(nb, str(dest))
            finally:
                record_runtime_activity(s.endpoint, aid, busy=False)
                self._finish_session(s, aid, pull_meta, auto_stop, pull_artifacts, local_artifact_dir)

            res: dict[str, Any] = {
                "ok": failed_cell is None,
                "target": "colab",
                "account_id": aid,
                "session": s.name,
                "endpoint": s.endpoint,
                "hardware": hardware_label(s.accelerator),
                "auto_created": created,
                "executed_cells": executed,
                "failed_cell": failed_cell,
                "output_notebook": str(dest) if dest else None,
                "images": saved_images,
                "cells": cell_results,
                "elapsed_seconds": round(time.perf_counter() - started, 2),
            }
            if pull_meta:
                res.update(pull_meta)
            return res
