"""Local NVIDIA GPU + host telemetry probe, smart Python discovery, and persistent stateful local kernel."""

from __future__ import annotations

import atexit
import base64
import json
import logging
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

import nbformat
import psutil

from settings import SERVER_DIR, collect_preferences

logger = logging.getLogger("colab-pilot.local_gpu")

TITLE_REGEX = re.compile(r"^\s*#\s*@title\s+(.*)", re.MULTILINE)

_PYTHON_PROBE_TTL = 60.0
_PYTHON_PROBE_LOCK = threading.Lock()
_PYTHON_PROBE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

_SERVER_VENV_DIR = (SERVER_DIR / ".venv").resolve()

_PROBE_SNIPPET = (
    "import importlib.util, json, platform\n"
    "info = {'version': platform.python_version(), 'torch_available': False, "
    "'torch_version': None, 'cuda_available': False}\n"
    "if importlib.util.find_spec('torch') is not None:\n"
    "    try:\n"
    "        import torch\n"
    "        info['torch_available'] = True\n"
    "        info['torch_version'] = getattr(torch, '__version__', None)\n"
    "        info['cuda_available'] = bool(torch.cuda.is_available())\n"
    "    except Exception:\n"
    "        pass\n"
    "print(json.dumps(info))\n"
)

# Stdlib-only persistent local kernel worker script executed inside the target Python environment.
_KERNEL_WORKER_SCRIPT = r"""
import _thread
import ast
import base64
import builtins
import contextlib
import io
import json
import os
import pathlib
import platform
import queue
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback

AUTH_TOKEN = os.environ.pop("_CPILOT_KERNEL_TOKEN", "")
IS_WINDOWS = platform.system() == "Windows"

if IS_WINDOWS:
    try:
        import ctypes
    except Exception:
        ctypes = None
else:
    ctypes = None


def _win_sigint_handle():
    if not IS_WINDOWS or ctypes is None:
        return None
    try:
        fn = ctypes.pythonapi._PyOS_SigintEvent
        fn.restype = ctypes.c_void_p
        return fn()
    except Exception:
        return None


def _win_pulse_sigint():
    h = _win_sigint_handle()
    if h:
        try:
            ctypes.windll.kernel32.SetEvent(ctypes.c_void_p(h))
        except Exception:
            pass


def _win_reset_sigint():
    h = _win_sigint_handle()
    if h:
        try:
            ctypes.windll.kernel32.ResetEvent(ctypes.c_void_p(h))
        except Exception:
            pass


_exec_queue = queue.Queue()
_busy_event = threading.Event()
_shutdown_event = threading.Event()
_active_proc_lock = threading.Lock()
_active_proc = None
_active_emit_lock = threading.Lock()
_active_conn = None
_active_save_dir = ""
_active_include_preview = True
_active_image_prefix = "local_fig"
_active_fig_counter = 0


def _send_json(conn, obj):
    if conn is None:
        return
    try:
        payload = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        conn.sendall(payload)
    except Exception:
        pass


def _emit(obj):
    with _active_emit_lock:
        _send_json(_active_conn, obj)


def _kill_proc_tree_stdlib(proc):
    if proc is None:
        return
    try:
        pid = proc.pid
        if IS_WINDOWS:
            cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                creationflags=cf,
            )
        else:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except Exception:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _kill_active_subproc():
    global _active_proc
    with _active_proc_lock:
        proc = _active_proc
    if proc is not None and proc.poll() is None:
        _kill_proc_tree_stdlib(proc)


class _StreamForwarder(io.TextIOBase):
    def __init__(self, stream_name):
        self._name = stream_name

    @property
    def encoding(self):
        return "utf-8"

    def writable(self):
        return True

    def isatty(self):
        return False

    def write(self, s):
        if not isinstance(s, str):
            s = str(s)
        if s:
            _emit({"type": "stream", "name": self._name, "text": s})
        return len(s)

    def flush(self):
        pass


def _emit_image_bytes(raw_bytes, mime="image/png"):
    global _active_fig_counter
    _active_fig_counter += 1
    saved_path = ""
    if _active_save_dir:
        try:
            p = pathlib.Path(_active_save_dir)
            p.mkdir(parents=True, exist_ok=True)
            ext = "jpg" if mime == "image/jpeg" else "png"
            out_file = p / f"{_active_image_prefix}_{_active_fig_counter}.{ext}"
            out_file.write_bytes(raw_bytes)
            saved_path = str(out_file)
        except Exception:
            pass
    b64 = base64.b64encode(raw_bytes).decode("ascii") if _active_include_preview else ""
    _emit({"type": "image", "mime": mime, "data_b64": b64, "path": saved_path})


def _cp_display(*objs):
    for obj in objs:
        if obj is None:
            continue
        png_fn = getattr(obj, "_repr_png_", None)
        if callable(png_fn):
            try:
                raw = png_fn()
                if isinstance(raw, bytes):
                    _emit_image_bytes(raw, "image/png")
                    continue
                if isinstance(raw, str):
                    _emit_image_bytes(base64.b64decode(raw), "image/png")
                    continue
            except Exception:
                pass
        _emit({"type": "display", "text": repr(obj)})


def _cp_run_shell(cmd, check=False, shell_kind=""):
    global _active_proc
    cf = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0
    popen_kwargs = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if IS_WINDOWS:
        popen_kwargs["creationflags"] = cf
    else:
        popen_kwargs["start_new_session"] = True

    if shell_kind == "%%powershell":
        args = ["powershell", "-NoProfile", "-Command", cmd]
        popen_kwargs["shell"] = False
    elif shell_kind in ("%%bash", "%%sh") and not IS_WINDOWS:
        args = ["bash", "-lc", cmd]
        popen_kwargs["shell"] = False
    else:
        args = cmd
        popen_kwargs["shell"] = True

    proc = subprocess.Popen(args, **popen_kwargs)
    with _active_proc_lock:
        _active_proc = proc

    def _pump(pipe, target_stream):
        if pipe is None:
            return
        try:
            for line in iter(pipe.readline, ""):
                target_stream.write(line)
        except Exception:
            pass
        finally:
            try:
                pipe.close()
            except Exception:
                pass

    out_ref = sys.stdout
    err_ref = sys.stderr
    t1 = threading.Thread(target=_pump, args=(proc.stdout, out_ref), daemon=True)
    t2 = threading.Thread(target=_pump, args=(proc.stderr, err_ref), daemon=True)
    t1.start()
    t2.start()

    try:
        rc = proc.wait()
    except KeyboardInterrupt:
        _kill_proc_tree_stdlib(proc)
        raise
    finally:
        t1.join(timeout=1.5)
        t2.join(timeout=1.5)
        with _active_proc_lock:
            if _active_proc is proc:
                _active_proc = None

    if check and rc != 0:
        raise RuntimeError(f"Shell command exited with code {rc}")
    return rc


def _translate_code(code):
    lines = (code or "").splitlines()
    if not lines:
        return code, False, False
    first = lines[0].strip()
    if first in {"%%bash", "%%sh", "%%powershell"}:
        body = "\n".join(lines[1:])
        return f"_cp_run_shell({body!r}, check=True, shell_kind={first!r})\n", True, True

    out = []
    used_bang = False
    last_is_bang = False
    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith("!") and not stripped.startswith("!="):
            indent = line[: len(line) - len(stripped)]
            cmd = stripped[1:].strip()
            used_bang = True
            last_is_bang = True
            out.append(f"{indent}_cp_bang({cmd!r})")
        else:
            if stripped and not stripped.startswith("#"):
                last_is_bang = False
            out.append(line)
    if not used_bang:
        return code, False, False
    return "\n".join(out), True, last_is_bang


def _is_semicolon_suppressed(code):
    for line in reversed((code or "").splitlines()):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        code_part = s.split("#", 1)[0].rstrip()
        return code_part.endswith(";")
    return False


def _flush_matplotlib_figures():
    plt = sys.modules.get("matplotlib.pyplot")
    if plt is None:
        return
    try:
        fignums = list(plt.get_fignums())
    except Exception:
        return
    if not fignums:
        return
    try:
        for num in fignums:
            try:
                fig = plt.figure(num)
                buf = io.BytesIO()
                fig.savefig(buf, format="png", dpi=150, bbox_inches="tight")
                _emit_image_bytes(buf.getvalue(), "image/png")
            except Exception:
                pass
    finally:
        try:
            plt.close("all")
        except Exception:
            pass


globals_ns = {
    "__name__": "__main__",
    "__builtins__": builtins,
    "display": _cp_display,
    "_cp_bang": lambda cmd: _cp_run_shell(cmd, check=False),
    "_cp_run_shell": _cp_run_shell,
}


def _execute_cell(conn, msg):
    global _active_conn, _active_save_dir, _active_include_preview, _active_image_prefix, _active_fig_counter
    code = str(msg.get("code") or "")
    cwd = str(msg.get("cwd") or "").strip()
    env_map = msg.get("env") or {}
    _active_save_dir = str(msg.get("save_images_dir") or "").strip()
    _active_include_preview = bool(msg.get("include_image_preview", True))
    _active_image_prefix = str(msg.get("image_prefix") or "local_fig").strip() or "local_fig"
    _active_fig_counter = 0

    with _active_emit_lock:
        _active_conn = conn

    _win_reset_sigint()
    _busy_event.set()
    errors = []
    ok = True
    exit_code = 0

    out_stream = _StreamForwarder("stdout")
    err_stream = _StreamForwarder("stderr")

    try:
        if cwd:
            try:
                os.chdir(cwd)
            except OSError as exc:
                err_stream.write(f"Failed to chdir to {cwd}: {exc}\n")
        if isinstance(env_map, dict):
            for k, v in env_map.items():
                os.environ[str(k)] = str(v)

        globals_ns.setdefault("display", _cp_display)
        globals_ns["_cp_bang"] = lambda cmd: _cp_run_shell(cmd, check=False)
        globals_ns["_cp_run_shell"] = _cp_run_shell

        translated, used_magic, last_is_bang = _translate_code(code)
        suppress_expr = _is_semicolon_suppressed(code) or last_is_bang

        with contextlib.redirect_stdout(out_stream), contextlib.redirect_stderr(err_stream):
            try:
                tree = ast.parse(translated, filename="<local_kernel>", mode="exec")
            except SyntaxError as exc:
                ok = False
                exit_code = 1
                tb = traceback.format_exc()
                err_stream.write(tb)
                errors.append(
                    {
                        "ename": type(exc).__name__,
                        "evalue": str(exc),
                        "traceback": tb.strip(),
                    }
                )
            else:
                try:
                    last_expr = None
                    if tree.body and isinstance(tree.body[-1], ast.Expr) and not suppress_expr:
                        last_expr = tree.body.pop()
                    if tree.body:
                        exec(compile(tree, "<local_kernel>", "exec"), globals_ns)
                    if last_expr is not None:
                        expr_mod = ast.Expression(body=last_expr.value)
                        ast.fix_missing_locations(expr_mod)
                        val = eval(compile(expr_mod, "<local_kernel>", "eval"), globals_ns)
                        if val is not None:
                            _emit({"type": "display", "text": repr(val)})
                except KeyboardInterrupt as exc:
                    ok = False
                    exit_code = 130
                    _win_reset_sigint()
                    tb = traceback.format_exc()
                    err_stream.write(tb)
                    errors.append(
                        {
                            "ename": "KeyboardInterrupt",
                            "evalue": str(exc) or "Interrupted",
                            "traceback": tb.strip(),
                        }
                    )
                except SystemExit as exc:
                    rc = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
                    if rc != 0:
                        ok = False
                        exit_code = rc
                        tb = traceback.format_exc()
                        err_stream.write(tb)
                        errors.append(
                            {
                                "ename": "SystemExit",
                                "evalue": str(exc.code),
                                "traceback": tb.strip(),
                            }
                        )
                except Exception as exc:
                    ok = False
                    exit_code = 1
                    tb = traceback.format_exc()
                    err_stream.write(tb)
                    errors.append(
                        {
                            "ename": type(exc).__name__,
                            "evalue": str(exc),
                            "traceback": tb.strip(),
                        }
                    )

            try:
                _flush_matplotlib_figures()
            except Exception:
                pass
    finally:
        _busy_event.clear()
        _win_reset_sigint()
        _emit({"type": "done", "ok": ok, "errors": errors, "exit_code": exit_code})
        with _active_emit_lock:
            _active_conn = None
        try:
            conn.close()
        except Exception:
            pass


def _handle_client(conn):
    try:
        conn.settimeout(10.0)
        buf = b""
        while b"\n" not in buf:
            chunk = conn.recv(65536)
            if not chunk:
                break
            buf += chunk
            if len(buf) > 16 * 1024 * 1024:
                break
        line = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
        if not line:
            conn.close()
            return
        msg = json.loads(line)
        if not isinstance(msg, dict) or msg.get("token") != AUTH_TOKEN:
            conn.close()
            return
        cmd = msg.get("cmd")
        if cmd == "ping":
            _send_json(conn, {"type": "pong", "pid": os.getpid()})
            conn.close()
            return
        if cmd == "interrupt":
            was_busy = _busy_event.is_set()
            _kill_active_subproc()
            if was_busy:
                try:
                    _thread.interrupt_main()
                except Exception:
                    pass
                _win_pulse_sigint()
            _send_json(conn, {"type": "interrupted", "ok": True, "was_busy": was_busy})
            conn.close()
            return
        if cmd == "shutdown":
            _shutdown_event.set()
            _kill_active_subproc()
            if _busy_event.is_set():
                try:
                    _thread.interrupt_main()
                except Exception:
                    pass
                _win_pulse_sigint()
            _exec_queue.put(None)
            _send_json(conn, {"type": "bye"})
            conn.close()
            return
        if cmd == "exec":
            conn.settimeout(None)
            _exec_queue.put((conn, msg))
            return
        conn.close()
    except Exception:
        try:
            conn.close()
        except Exception:
            pass


def _server_loop(srv):
    while not _shutdown_event.is_set():
        try:
            conn, _ = srv.accept()
        except OSError:
            if _shutdown_event.is_set():
                break
            continue
        threading.Thread(target=_handle_client, args=(conn,), daemon=True).start()


def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.listen(16)

    t = threading.Thread(target=_server_loop, args=(srv,), daemon=True)
    t.start()

    sys.stdout.write(f"__CPILOT_READY__ {port}\n")
    sys.stdout.flush()

    while not _shutdown_event.is_set():
        try:
            item = _exec_queue.get(timeout=0.5)
        except queue.Empty:
            continue
        except KeyboardInterrupt:
            _win_reset_sigint()
            continue
        if item is None:
            break
        conn, msg = item
        try:
            _execute_cell(conn, msg)
        except KeyboardInterrupt:
            _win_reset_sigint()
            try:
                conn.close()
            except Exception:
                pass

    try:
        srv.close()
    except Exception:
        pass


if __name__ == "__main__":
    main()
"""


def _safe_float(raw: str) -> Optional[float]:
    val = (raw or "").strip()
    if not val or val.upper() in {"N/A", "[N/A]", "[NOT SUPPORTED]", "NOT SUPPORTED"}:
        return None
    try:
        return float(val)
    except ValueError:
        return None


def _safe_int(raw: str) -> Optional[int]:
    f = _safe_float(raw)
    return int(round(f)) if f is not None else None


def _norm_path(p: Path | str) -> str:
    try:
        resolved = str(Path(p).expanduser().resolve())
    except OSError:
        resolved = str(Path(p).expanduser())
    return os.path.normcase(resolved)


def _is_inside_server_venv(path: Path) -> bool:
    try:
        target = _norm_path(path)
        srv_venv = _norm_path(_SERVER_VENV_DIR)
        return target == srv_venv or target.startswith(srv_venv + os.sep)
    except Exception:
        return False


def _is_windows_store_stub(path: Path) -> bool:
    if platform.system() != "Windows":
        return False
    low = str(path).lower().replace("/", "\\")
    try:
        lstat = os.lstat(path)
        if lstat.st_size == 0:
            return True
    except OSError:
        return True
    if "\\microsoft\\windowsapps\\" in low:
        try:
            st = os.stat(path)
            if st.st_size == 0:
                return True
        except OSError:
            return True
        # WindowsApps aliases are reparse points without a real standalone runtime
        reparse = getattr(os.lstat(path), "st_reparse_tag", 0)
        if reparse:
            return True
    return False


def _is_valid_python_exe(path: Path) -> bool:
    try:
        if not path.exists() or not path.is_file():
            return False
    except OSError:
        return False
    if _is_windows_store_stub(path):
        return False
    if platform.system() != "Windows" and not os.access(str(path), os.X_OK):
        return False
    return True


def _probe_python_executable(path: Path) -> dict[str, Any]:
    """Probe Python version and PyTorch/CUDA availability with a 60s in-memory cache."""
    resolved_str = str(path.expanduser().resolve()) if path.exists() else str(path)
    cache_key = os.path.normcase(resolved_str)
    now = time.monotonic()

    with _PYTHON_PROBE_LOCK:
        cached = _PYTHON_PROBE_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < _PYTHON_PROBE_TTL:
            return dict(cached[1])

    info: dict[str, Any] = {
        "executable": resolved_str,
        "version": None,
        "torch_available": False,
        "torch_version": None,
        "cuda_available": False,
    }

    # Fast-path for current interpreter when torch is absent
    try:
        if _norm_path(resolved_str) == _norm_path(sys.executable):
            import importlib.util

            info["version"] = platform.python_version()
            if importlib.util.find_spec("torch") is None:
                with _PYTHON_PROBE_LOCK:
                    _PYTHON_PROBE_CACHE[cache_key] = (now, dict(info))
                return info
    except Exception:
        pass

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            [resolved_str, "-c", _PROBE_SNIPPET],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5.0,
            creationflags=creation_flags,
        )
        if res.returncode == 0 and res.stdout.strip():
            lines = [ln.strip() for ln in res.stdout.strip().splitlines() if ln.strip()]
            parsed = json.loads(lines[-1])
            if isinstance(parsed, dict):
                info["version"] = parsed.get("version")
                info["torch_available"] = bool(parsed.get("torch_available"))
                info["torch_version"] = parsed.get("torch_version")
                info["cuda_available"] = bool(parsed.get("cuda_available"))
    except Exception:
        pass

    with _PYTHON_PROBE_LOCK:
        _PYTHON_PROBE_CACHE[cache_key] = (now, dict(info))
    return info


def _venv_python_candidates(base_dir: Path) -> list[Path]:
    if platform.system() == "Windows":
        return [
            base_dir / ".venv" / "Scripts" / "python.exe",
            base_dir / "venv" / "Scripts" / "python.exe",
            base_dir / ".venv" / "bin" / "python",
            base_dir / "venv" / "bin" / "python",
        ]
    return [
        base_dir / ".venv" / "bin" / "python",
        base_dir / "venv" / "bin" / "python",
        base_dir / ".venv" / "Scripts" / "python.exe",
        base_dir / "venv" / "Scripts" / "python.exe",
    ]


def resolve_local_python(cwd: str = "", python_bin: str = "") -> dict[str, Any]:
    """Discover the best local Python environment with 60s cached PyTorch/CUDA probing."""
    # a) Explicit python_bin
    explicit = (python_bin or "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        if _is_valid_python_exe(p):
            probed = _probe_python_executable(p)
            return {**probed, "source": "explicit"}

    # b) User preference local_python_path
    try:
        pref_py = str(collect_preferences().get("local_python_path") or "").strip()
    except Exception:
        pref_py = ""
    if pref_py:
        p = Path(pref_py).expanduser()
        if _is_valid_python_exe(p):
            probed = _probe_python_executable(p)
            return {**probed, "source": "preference"}

    # c) Walk up from cwd (or os.getcwd()) up to 4 parent dirs looking for .venv / venv
    try:
        start_dir = Path(cwd).expanduser().resolve() if (cwd or "").strip() else Path.cwd().resolve()
        if start_dir.is_file():
            start_dir = start_dir.parent
    except OSError:
        start_dir = Path.cwd()

    search_dirs = [start_dir] + list(start_dir.parents)[:4]
    for d in search_dirs:
        for cand in _venv_python_candidates(d):
            if _is_inside_server_venv(cand):
                continue
            if _is_valid_python_exe(cand):
                probed = _probe_python_executable(cand)
                return {**probed, "source": "project_venv"}

    # d) VIRTUAL_ENV / CONDA_PREFIX if different from colab-pilot/server/.venv
    for env_var, src_name in (("VIRTUAL_ENV", "virtual_env"), ("CONDA_PREFIX", "conda_env")):
        raw_dir = (os.environ.get(env_var) or "").strip()
        if not raw_dir:
            continue
        base = Path(raw_dir).expanduser()
        if env_var == "CONDA_PREFIX":
            cands = (
                [base / "python.exe", base / "Scripts" / "python.exe", base / "bin" / "python"]
                if platform.system() == "Windows"
                else [base / "bin" / "python", base / "python"]
            )
        else:
            cands = (
                [base / "Scripts" / "python.exe", base / "bin" / "python"]
                if platform.system() == "Windows"
                else [base / "bin" / "python", base / "Scripts" / "python.exe"]
            )
        for cand in cands:
            if _is_inside_server_venv(cand):
                continue
            if _is_valid_python_exe(cand):
                probed = _probe_python_executable(cand)
                return {**probed, "source": src_name}

    # e) Candidate user/system Pythons, skipping Windows Store 0-byte stubs and preferring torch
    raw_candidates: list[Path] = []
    for name in ("python", "python3"):
        found = shutil.which(name)
        if found:
            raw_candidates.append(Path(found))

    home = Path.home()
    if platform.system() == "Windows":
        raw_candidates.append(home / "AppData" / "Local" / "Python" / "bin" / "python.exe")
        uv_dir = home / "AppData" / "Roaming" / "uv" / "python"
        if uv_dir.is_dir():
            try:
                raw_candidates.extend(sorted(uv_dir.glob("*/python.exe"), reverse=True)[:6])
            except OSError:
                pass
    else:
        for sys_py in ("/usr/local/bin/python3", "/usr/bin/python3"):
            raw_candidates.append(Path(sys_py))

    seen: set[str] = set()
    probed_system: list[dict[str, Any]] = []
    for cand in raw_candidates:
        if not _is_valid_python_exe(cand):
            continue
        if _is_inside_server_venv(cand):
            continue
        key = _norm_path(cand)
        if key in seen:
            continue
        seen.add(key)
        probed = _probe_python_executable(cand)
        if probed.get("version"):
            probed_system.append(probed)
            if probed.get("cuda_available"):
                return {**probed, "source": "system"}

    for probed in probed_system:
        if probed.get("torch_available"):
            return {**probed, "source": "system"}

    # Check fallback sys.executable; prefer it if it has torch when no system candidate does
    fallback_probed = _probe_python_executable(Path(sys.executable))
    if fallback_probed.get("torch_available"):
        return {**fallback_probed, "source": "fallback"}

    if probed_system:
        return {**probed_system[0], "source": "system"}

    # f) Fallback to sys.executable
    return {**fallback_probed, "source": "fallback"}


def _kill_process_tree(pid: int) -> None:
    """Safely terminate and kill a process and all its recursive descendants."""
    if not pid or pid <= 0:
        return
    try:
        parent = psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return
    try:
        children = parent.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        children = []

    procs = children + [parent]
    for p in procs:
        try:
            p.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    try:
        _, alive = psutil.wait_procs(procs, timeout=1.5)
    except Exception:
        alive = procs

    for p in alive:
        try:
            p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass


def parse_nvidia_smi_csv(stdout: str) -> list[dict[str, Any]]:
    gpus: list[dict[str, Any]] = []
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 8:
            continue
        total_mib = _safe_float(parts[2]) or 0.0
        used_mib = _safe_float(parts[3]) or 0.0
        free_mib = _safe_float(parts[4])
        if free_mib is None:
            free_mib = max(0.0, total_mib - used_mib)
        gpus.append(
            {
                "index": _safe_int(parts[0]) or 0,
                "name": parts[1],
                "vram_total_mib": round(total_mib, 1),
                "vram_used_mib": round(used_mib, 1),
                "vram_free_mib": round(free_mib, 1),
                "vram_total_gb": round(total_mib / 1024.0, 2),
                "vram_used_gb": round(used_mib / 1024.0, 2),
                "vram_free_gb": round(free_mib / 1024.0, 2),
                "utilization_pct": _safe_int(parts[5]),
                "temperature_c": _safe_int(parts[6]),
                "driver_version": parts[7],
                "power_draw_w": _safe_float(parts[8]) if len(parts) > 8 else None,
                "power_limit_w": _safe_float(parts[9]) if len(parts) > 9 else None,
            }
        )
    return gpus


def parse_nvidia_processes_csv(stdout: str) -> list[dict[str, Any]]:
    procs: list[dict[str, Any]] = []
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        procs.append(
            {
                "pid": _safe_int(parts[0]),
                "process_name": Path(parts[1]).name if parts[1] else "unknown",
                "used_memory_mib": _safe_float(parts[2]),
            }
        )
    return procs


def translate_ipython_magics_for_local(code: str) -> str:
    """Support !shell and %%bash / %%sh / %%powershell magics when running in standard local Python."""
    lines = (code or "").splitlines()
    if not lines:
        return code
    first = lines[0].strip()
    if first in {"%%bash", "%%sh", "%%powershell"}:
        body = "\n".join(lines[1:])
        return (
            "import subprocess as _cp_sub, sys as _cp_sys\n"
            f"_cp_r = _cp_sub.run({body!r}, shell=True)\n"
            "if _cp_r.returncode != 0: _cp_sys.exit(_cp_r.returncode)\n"
        )
    out: list[str] = []
    used_bang = False
    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith("!") and not stripped.startswith("!="):
            indent = line[: len(line) - len(stripped)]
            cmd = stripped[1:].strip()
            used_bang = True
            out.append(f"{indent}_cp_bang({cmd!r})")
        else:
            out.append(line)
    if not used_bang:
        return code
    helper = (
        "import subprocess as _cp_sub\n"
        "def _cp_bang(cmd):\n"
        "    _cp_sub.run(cmd, shell=True, check=False)\n"
    )
    return helper + "\n" + "\n".join(out)


class LocalKernelSession:
    """Persistent zero-dependency stateful local Python kernel over localhost TCP."""

    def __init__(self, session_name: str = "local") -> None:
        self.name = session_name or "local"
        self._state_lock = threading.Lock()
        self._exec_lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._python_exe: str = ""
        self._port: int = 0
        self._token: str = ""
        self._script_path: Optional[Path] = None

    def is_alive(self) -> bool:
        with self._state_lock:
            return self._proc is not None and self._proc.poll() is None and self._port > 0

    def _cleanup_script(self) -> None:
        p = self._script_path
        self._script_path = None
        if p and p.exists():
            try:
                p.unlink()
            except OSError:
                pass

    def _start_locked(self, python_exe: str, cwd: str = "") -> None:
        self._shutdown_locked()
        token = secrets.token_hex(24)
        fd, script_name = tempfile.mkstemp(prefix="cpilot_kernel_", suffix=".py")
        script_path = Path(script_name)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(_KERNEL_WORKER_SCRIPT)

        run_env = os.environ.copy()
        run_env["_CPILOT_KERNEL_TOKEN"] = token
        run_env.setdefault("PYTHONIOENCODING", "utf-8")
        run_env.setdefault("MPLBACKEND", "Agg")

        work_dir = (cwd or "").strip() or os.getcwd()
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # stdin belongs to the desktop shutdown pipe or the MCP transport.
        # Inheriting its blocking read can deadlock interpreter startup on Windows.
        proc = subprocess.Popen(
            [python_exe, "-u", str(script_path)],
            cwd=work_dir,
            env=run_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creation_flags,
        )

        ready_port: list[int] = []
        ready_err: list[str] = []
        ready_ev = threading.Event()

        def _read_stdout() -> None:
            if proc.stdout is None:
                ready_ev.set()
                return
            try:
                for line in iter(proc.stdout.readline, ""):
                    if not ready_ev.is_set() and line.startswith("__CPILOT_READY__ "):
                        try:
                            ready_port.append(int(line.strip().split()[1]))
                        except Exception as exc:
                            ready_err.append(str(exc))
                        ready_ev.set()
            except Exception:
                pass
            finally:
                ready_ev.set()
                try:
                    proc.stdout.close()
                except Exception:
                    pass

        def _drain_stderr() -> None:
            if proc.stderr is None:
                return
            try:
                for line in iter(proc.stderr.readline, ""):
                    if not ready_ev.is_set():
                        ready_err.append(line.strip())
            except Exception:
                pass
            finally:
                try:
                    proc.stderr.close()
                except Exception:
                    pass

        threading.Thread(target=_read_stdout, daemon=True).start()
        threading.Thread(target=_drain_stderr, daemon=True).start()

        if not ready_ev.wait(timeout=10.0) or not ready_port:
            _kill_process_tree(proc.pid)
            try:
                script_path.unlink()
            except OSError:
                pass
            detail = "; ".join(e for e in ready_err if e)[:300]
            raise RuntimeError(f"本地持久化内核启动失败：{detail or 'timeout'}")

        self._proc = proc
        self._python_exe = python_exe
        self._port = ready_port[0]
        self._token = token
        self._script_path = script_path

    def ensure_started(self, python_exe: str, cwd: str = "") -> tuple[int, str]:
        with self._state_lock:
            alive = self._proc is not None and self._proc.poll() is None and self._port > 0
            same_py = alive and _norm_path(self._python_exe) == _norm_path(python_exe)
            if not same_py:
                self._start_locked(python_exe, cwd=cwd)
            return self._port, self._token

    def _send_control(self, cmd: str, timeout: float = 3.0) -> Optional[dict[str, Any]]:
        with self._state_lock:
            port = self._port
            token = self._token
            alive = self._proc is not None and self._proc.poll() is None and port > 0
        if not alive:
            return None
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
                sock.settimeout(timeout)
                payload = (json.dumps({"token": token, "cmd": cmd}) + "\n").encode("utf-8")
                sock.sendall(payload)
                data = b""
                while b"\n" not in data:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                if data:
                    return json.loads(data.split(b"\n", 1)[0].decode("utf-8", errors="replace"))
        except Exception:
            return None
        return None

    def interrupt(self) -> dict[str, Any]:
        resp = self._send_control("interrupt", timeout=3.0)
        if resp is None:
            return {
                "ok": False,
                "session": self.name,
                "interrupt_requested": False,
                "message": "本地持久化内核未运行",
            }
        return {
            "ok": True,
            "session": self.name,
            "interrupt_requested": True,
            "was_busy": bool(resp.get("was_busy")),
        }

    def _shutdown_locked(self) -> None:
        proc = self._proc
        port = self._port
        token = self._token
        self._proc = None
        self._port = 0
        self._token = ""
        if proc is not None and proc.poll() is None and port > 0:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1.0) as sock:
                    sock.settimeout(1.0)
                    sock.sendall((json.dumps({"token": token, "cmd": "shutdown"}) + "\n").encode("utf-8"))
                    sock.recv(1024)
            except Exception:
                pass
        if proc is not None:
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
            if proc.poll() is None:
                _kill_process_tree(proc.pid)
        self._cleanup_script()

    def restart(self) -> dict[str, Any]:
        with self._state_lock:
            had_proc = self._proc is not None and self._proc.poll() is None
            self._shutdown_locked()
        return {
            "ok": True,
            "session": self.name,
            "restarted": True,
            "was_active": had_proc,
        }

    def execute(
        self,
        *,
        code: str,
        python_exe: str,
        cwd: str = "",
        timeout: float = 180.0,
        env: Optional[dict[str, str]] = None,
        save_images_dir: str = "",
        include_image_preview: bool = True,
        output_hook: Optional[Callable[[dict[str, Any]], None]] = None,
        image_prefix: str = "local_fig",
        kernel_guard: Optional[Callable[[Any], None]] = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        with self._exec_lock:
            port, token = self.ensure_started(python_exe, cwd=cwd)
            if kernel_guard:
                kernel_guard(self._proc)
            stdout_chunks: list[str] = []
            stderr_chunks: list[str] = []
            display_parts: list[str] = []
            saved_images: list[str] = []
            image_previews: list[dict[str, str]] = []
            errors: list[dict[str, Any]] = []
            ok = False
            exit_code = -1
            timed_out = False
            got_done = False

            req = {
                "token": token,
                "cmd": "exec",
                "code": code,
                "cwd": (cwd or "").strip(),
                "env": {str(k): str(v) for k, v in (env or {}).items()},
                "save_images_dir": str(Path(save_images_dir).expanduser().resolve()) if save_images_dir else "",
                "include_image_preview": bool(include_image_preview),
                "image_prefix": image_prefix,
            }

            sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
            try:
                sock.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
                deadline = time.monotonic() + max(0.1, float(timeout))
                buf = b""

                def _process_line(raw_line: bytes) -> bool:
                    nonlocal ok, exit_code, got_done
                    text_line = raw_line.decode("utf-8", errors="replace").strip()
                    if not text_line:
                        return False
                    try:
                        ev = json.loads(text_line)
                    except json.JSONDecodeError:
                        return False
                    etype = ev.get("type")
                    if etype == "stream":
                        sname = ev.get("name") or "stdout"
                        txt = str(ev.get("text") or "")
                        if sname == "stderr":
                            stderr_chunks.append(txt)
                        else:
                            stdout_chunks.append(txt)
                        if output_hook is not None:
                            try:
                                output_hook({"output_type": "stream", "name": sname, "text": txt})
                            except Exception:
                                pass
                    elif etype == "display":
                        txt = str(ev.get("text") or "")
                        display_parts.append(txt)
                        if output_hook is not None:
                            try:
                                output_hook({"output_type": "display_data", "data": {"text/plain": txt}})
                            except Exception:
                                pass
                    elif etype == "image":
                        spath = str(ev.get("path") or "")
                        if spath:
                            saved_images.append(spath)
                        b64 = str(ev.get("data_b64") or "")
                        mime = str(ev.get("mime") or "image/png")
                        if include_image_preview and b64:
                            image_previews.append({"mime": mime, "data_b64": b64})
                    elif etype == "done":
                        ok = bool(ev.get("ok"))
                        exit_code = int(ev.get("exit_code", 0 if ok else 1))
                        errors.extend(ev.get("errors") or [])
                        got_done = True
                        return True
                    return False

                while not got_done:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    sock.settimeout(min(0.5, remaining))
                    try:
                        chunk = sock.recv(65536)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        if _process_line(line):
                            break

                if timed_out and not got_done:
                    self.interrupt()
                    grace_deadline = time.monotonic() + 2.0
                    while not got_done and time.monotonic() < grace_deadline:
                        sock.settimeout(min(0.25, max(0.05, grace_deadline - time.monotonic())))
                        try:
                            chunk = sock.recv(65536)
                        except socket.timeout:
                            continue
                        except OSError:
                            break
                        if not chunk:
                            break
                        buf += chunk
                        while b"\n" in buf:
                            line, buf = buf.split(b"\n", 1)
                            if _process_line(line):
                                break
                    if not got_done:
                        self.restart()
            finally:
                try:
                    sock.close()
                except Exception:
                    pass

            stdout_str = "".join(stdout_chunks)
            stderr_str = "".join(stderr_chunks)
            if timed_out:
                ok = False
                exit_code = -1
                msg = f"本地执行超时（>{timeout}s）"
                stderr_str = (stderr_str + "\n" + msg).strip() + "\n"
                if not any(e.get("ename") == "TimeoutError" for e in errors):
                    errors.append(
                        {
                            "ename": "TimeoutError",
                            "evalue": msg,
                            "traceback": stderr_str.strip(),
                        }
                    )
            elif not got_done:
                ok = False
                exit_code = -1
                if not errors:
                    errors.append(
                        {
                            "ename": "RuntimeError",
                            "evalue": "本地持久化内核意外断开",
                            "traceback": stderr_str.strip(),
                        }
                    )

            return {
                "ok": ok,
                "target": "local",
                "session": self.name,
                "endpoint": "local",
                "hardware": "LOCAL_GPU",
                "shape": "Local",
                "auto_created": False,
                "auto_stopped": False,
                "exit_code": exit_code,
                "elapsed_seconds": round(time.perf_counter() - started, 2),
                "stdout": stdout_str,
                "stderr": stderr_str,
                "display": "\n".join(display_parts),
                "images": saved_images,
                "image_previews": image_previews,
                "errors": errors,
                "cost_cu": 0.0,
                "python_executable": python_exe,
            }


class LocalKernelManager:
    """Manages named persistent local Python kernel sessions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, LocalKernelSession] = {}

    def get_session(self, session: str = "local", create: bool = True) -> Optional[LocalKernelSession]:
        key = (session or "local").strip() or "local"
        with self._lock:
            sess = self._sessions.get(key)
            if sess is None and create:
                sess = LocalKernelSession(session_name=key)
                self._sessions[key] = sess
            return sess

    def is_active(self, session: str = "") -> bool:
        key = (session or "").strip()
        with self._lock:
            if key:
                sess = self._sessions.get(key)
                return bool(sess and sess.is_alive())
            return any(s.is_alive() for s in self._sessions.values())

    def interrupt(self, session: str = "local") -> dict[str, Any]:
        sess = self.get_session(session, create=False)
        if sess is None or not sess.is_alive():
            return {
                "ok": False,
                "session": (session or "local").strip() or "local",
                "interrupt_requested": False,
                "message": "本地持久化内核未运行",
            }
        return sess.interrupt()

    def restart(self, session: str = "local") -> dict[str, Any]:
        key = (session or "local").strip() or "local"
        sess = self.get_session(key, create=False)
        if sess is None:
            return {"ok": True, "session": key, "restarted": True, "was_active": False}
        return sess.restart()

    def shutdown_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
        for sess in sessions:
            try:
                sess.restart()
            except Exception:
                pass


_local_kernel_manager = LocalKernelManager()
atexit.register(_local_kernel_manager.shutdown_all)


def is_local_kernel_active(session: str = "") -> bool:
    return _local_kernel_manager.is_active(session=session)


def interrupt_local_kernel(session: str = "local") -> dict[str, Any]:
    return _local_kernel_manager.interrupt(session=session)


def restart_local_kernel(session: str = "local") -> dict[str, Any]:
    return _local_kernel_manager.restart(session=session)


def probe_local_gpu(timeout: float = 5.0, cwd: str = "", python_bin: str = "") -> dict[str, Any]:
    """Query local NVIDIA GPU, host RAM/CPU telemetry, Python environment, and local kernel status."""
    vm = psutil.virtual_memory()
    python_env = resolve_local_python(cwd=cwd, python_bin=python_bin)
    base: dict[str, Any] = {
        "available": False,
        "host_os": platform.system(),
        "python_version": platform.python_version(),
        "cpu_count": os.cpu_count() or 1,
        "ram_total_gb": round(vm.total / (1024 ** 3), 1),
        "ram_used_gb": round((vm.total - vm.available) / (1024 ** 3), 1),
        "gpus": [],
        "primary": None,
        "processes": [],
        "error": None,
        "python_env": python_env,
        "kernel_active": is_local_kernel_active(),
    }
    smi = shutil.which("nvidia-smi")
    if not smi:
        base["error"] = "未检测到 nvidia-smi"
        return base

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            [
                smi,
                "--query-gpu=index,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,driver_version,power.draw,power.limit",
                "--format=csv,noheader,nounits",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=creation_flags,
        )
        if res.returncode != 0:
            base["error"] = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
            return base
        gpus = parse_nvidia_smi_csv(res.stdout)
        if not gpus:
            base["error"] = "nvidia-smi 未返回显卡信息"
            return base
        base["available"] = True
        base["gpus"] = gpus
        base["primary"] = max(gpus, key=lambda g: g.get("vram_free_mib", 0.0))
    except Exception as exc:
        base["error"] = str(exc)
        return base

    try:
        pres = subprocess.run(
            [
                smi,
                "--query-compute-apps=pid,process_name,used_memory",
                "--format=csv,noheader,nounits",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=creation_flags,
        )
        if pres.returncode == 0:
            base["processes"] = parse_nvidia_processes_csv(pres.stdout)
    except Exception:
        pass

    return base


def _execute_local_python_stateless(
    *,
    py: str,
    code: str = "",
    file_path: str = "",
    cwd: str = "",
    timeout: float = 180.0,
    env: Optional[dict[str, str]] = None,
    save_images_dir: str = "",
    include_image_preview: bool = True,
    output_hook: Optional[Callable[[dict[str, Any]], None]] = None,
    on_proc_started: Optional[Callable[[subprocess.Popen[str]], None]] = None,
    session: str = "local",
) -> dict[str, Any]:
    started = time.perf_counter()
    work_dir = (cwd or "").strip() or (str(Path(file_path).resolve().parent) if file_path else os.getcwd())
    run_env = os.environ.copy()
    if env:
        for k, v in env.items():
            run_env[str(k)] = str(v)
    run_env.setdefault("PYTHONIOENCODING", "utf-8")
    run_env.setdefault("MPLBACKEND", "Agg")

    tmp_img_dir: Optional[Path] = None
    images_dir: Optional[Path] = None
    tmp_script: Optional[Path] = None
    try:
        if save_images_dir:
            images_dir = Path(save_images_dir).expanduser().resolve()
            images_dir.mkdir(parents=True, exist_ok=True)
        elif include_image_preview:
            tmp_img_dir = Path(tempfile.mkdtemp(prefix="colab_pilot_figs_"))
            images_dir = tmp_img_dir

        if file_path:
            target_file = Path(file_path).expanduser().resolve()
            if not target_file.exists():
                raise FileNotFoundError(f"未找到本地脚本：{target_file}")
            cmd = [py, "-u", str(target_file)]
        else:
            translated = translate_ipython_magics_for_local(code)
            wrapper = translated
            if images_dir is not None:
                hook = (
                    "import atexit as _cp_atexit, pathlib as _cp_pathlib, sys as _cp_sys\n"
                    f"_cp_img_dir = _cp_pathlib.Path({str(images_dir)!r})\n"
                    "def _cp_dump_figs():\n"
                    "    try:\n"
                    "        _plt = _cp_sys.modules.get('matplotlib.pyplot')\n"
                    "        if _plt is None:\n"
                    "            return\n"
                    "        for i, num in enumerate(_plt.get_fignums(), 1):\n"
                    "            _plt.figure(num).savefig(_cp_img_dir / f'local_fig_{i}.png', dpi=150, bbox_inches='tight')\n"
                    "        _plt.close('all')\n"
                    "    except Exception:\n"
                    "        pass\n"
                    "_cp_atexit.register(_cp_dump_figs)\n"
                )
                wrapper = hook + "\n" + translated
            fd, tmp_name = tempfile.mkstemp(prefix="colab_pilot_", suffix=".py")
            tmp_script = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(wrapper)
            cmd = [py, "-u", str(tmp_script)]

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            cwd=work_dir,
            env=run_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creation_flags,
        )
        if on_proc_started is not None:
            on_proc_started(proc)

        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []

        def _reader(pipe: Any, stream_name: str, sink: list[str]) -> None:
            if pipe is None:
                return
            for line in iter(pipe.readline, ""):
                sink.append(line)
                if output_hook is not None:
                    try:
                        output_hook({"output_type": "stream", "name": stream_name, "text": line})
                    except Exception:
                        pass
            pipe.close()

        t_out = threading.Thread(target=_reader, args=(proc.stdout, "stdout", stdout_chunks), daemon=True)
        t_err = threading.Thread(target=_reader, args=(proc.stderr, "stderr", stderr_chunks), daemon=True)
        t_out.start()
        t_err.start()

        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_tree(proc.pid)
            try:
                proc.wait(timeout=5)
            except Exception:
                pass

        t_out.join(timeout=2)
        t_err.join(timeout=2)

        stdout_str = "".join(stdout_chunks)
        stderr_str = "".join(stderr_chunks)
        if timed_out:
            stderr_str += f"\n本地执行超时（>{timeout}s）"

        saved_images: list[str] = []
        image_previews: list[dict[str, str]] = []
        if images_dir is not None and images_dir.exists():
            for p in sorted(images_dir.glob("local_fig_*.png")):
                if tmp_img_dir is None:
                    saved_images.append(str(p))
                if include_image_preview:
                    try:
                        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
                        image_previews.append({"mime": "image/png", "data_b64": b64})
                    except OSError:
                        pass

        ok = (not timed_out) and (proc.returncode == 0)
        errors = []
        if not ok:
            errors.append(
                {
                    "ename": "TimeoutError" if timed_out else "CalledProcessError",
                    "evalue": f"Exit code {proc.returncode}",
                    "traceback": stderr_str.strip(),
                }
            )
        return {
            "ok": ok,
            "target": "local",
            "session": (session or "local").strip() or "local",
            "endpoint": "local",
            "hardware": "LOCAL_GPU",
            "shape": "Local",
            "auto_created": False,
            "auto_stopped": False,
            "exit_code": proc.returncode,
            "elapsed_seconds": round(time.perf_counter() - started, 2),
            "stdout": stdout_str,
            "stderr": stderr_str,
            "display": "",
            "images": saved_images,
            "image_previews": image_previews,
            "errors": errors,
            "cost_cu": 0.0,
            "python_executable": py,
        }
    finally:
        if tmp_script and tmp_script.exists():
            try:
                tmp_script.unlink()
            except OSError:
                pass
        if tmp_img_dir and tmp_img_dir.exists():
            shutil.rmtree(tmp_img_dir, ignore_errors=True)


def execute_local_python(
    code: str = "",
    file_path: str = "",
    cwd: str = "",
    timeout: float = 180.0,
    env: Optional[dict[str, str]] = None,
    python_bin: str = "",
    save_images_dir: str = "",
    include_image_preview: bool = True,
    output_hook: Optional[Callable[[dict[str, Any]], None]] = None,
    on_proc_started: Optional[Callable[[subprocess.Popen[str]], None]] = None,
    stateful: bool = True,
    session: str = "local",
    kernel_guard: Optional[Callable[[Any], None]] = None,
) -> dict[str, Any]:
    """Run Python code/script locally using the smart-discovered Python and optional stateful kernel."""
    if not code and not file_path:
        raise ValueError("请提供 code 或 file_path")

    eff_cwd = (cwd or "").strip() or (str(Path(file_path).resolve().parent) if file_path else "")
    py_info = resolve_local_python(cwd=eff_cwd, python_bin=python_bin)
    py = py_info["executable"]
    sess_name = (session or "local").strip() or "local"

    if code and not file_path and stateful:
        try:
            sess = _local_kernel_manager.get_session(sess_name, create=True)
            assert sess is not None
            return sess.execute(
                code=code,
                python_exe=py,
                cwd=(cwd or "").strip(),
                timeout=timeout,
                env=env,
                save_images_dir=save_images_dir,
                include_image_preview=include_image_preview,
                output_hook=output_hook,
                kernel_guard=kernel_guard,
            )
        except Exception as exc:
            if kernel_guard:
                raise  # Never replay an ambiguous interactive submission.
            logger.warning("Stateful local kernel unavailable, falling back to subprocess: %s", exc)

    return _execute_local_python_stateless(
        py=py,
        code=code,
        file_path=file_path,
        cwd=cwd,
        timeout=timeout,
        env=env,
        save_images_dir=save_images_dir,
        include_image_preview=include_image_preview,
        output_hook=output_hook,
        on_proc_started=on_proc_started,
        session=sess_name,
    )


def execute_local_notebook(
    notebook_path: str,
    output_path: str = "",
    in_place: bool = True,
    cell_indices: Optional[list[int]] = None,
    stop_on_error: bool = True,
    timeout: float = 300.0,
    save_images_dir: str = "",
    cwd: str = "",
    python_bin: str = "",
    session: str = "local",
) -> dict[str, Any]:
    """Run .ipynb code cells sequentially on the persistent stateful local kernel."""
    started = time.perf_counter()
    nb_file = Path(notebook_path).expanduser().resolve()
    if not nb_file.exists():
        raise FileNotFoundError(f"未找到 Notebook 文件：{nb_file}")
    nb = nbformat.read(str(nb_file), as_version=4)

    eff_cwd = (cwd or "").strip() or str(nb_file.parent)
    py_info = resolve_local_python(cwd=eff_cwd, python_bin=python_bin)
    py = py_info["executable"]
    sess_name = (session or "local").strip() or "local"

    wanted = set(cell_indices) if cell_indices is not None else None
    executed = 0
    failed_cell: Optional[int] = None
    cell_results: list[dict[str, Any]] = []
    saved_images: list[str] = []
    dest: Optional[Path] = None

    sess = _local_kernel_manager.get_session(sess_name, create=True)
    assert sess is not None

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

        res = sess.execute(
            code=src,
            python_exe=py,
            cwd=eff_cwd if executed == 0 else "",
            timeout=timeout,
            save_images_dir=save_images_dir,
            include_image_preview=True,
            image_prefix=f"nb_c{idx}",
        )
        saved_images.extend(res.get("images") or [])

        executed += 1
        nb_outs = []
        if res.get("stdout"):
            nb_outs.append(nbformat.v4.new_output("stream", name="stdout", text=res["stdout"]))
        if res.get("stderr"):
            nb_outs.append(nbformat.v4.new_output("stream", name="stderr", text=res["stderr"]))
        if res.get("display"):
            nb_outs.append(
                nbformat.v4.new_output(
                    "execute_result",
                    execution_count=executed,
                    data={"text/plain": res["display"]},
                    metadata={},
                )
            )
        for img in res.get("image_previews") or []:
            mime = img.get("mime") or "image/png"
            b64 = img.get("data_b64") or ""
            if b64:
                nb_outs.append(
                    nbformat.v4.new_output("display_data", data={mime: b64}, metadata={})
                )
        errs = res.get("errors") or []
        for err in errs:
            tb_raw = err.get("traceback") or ""
            tb_lines = tb_raw.splitlines() if isinstance(tb_raw, str) else list(tb_raw)
            nb_outs.append(
                nbformat.v4.new_output(
                    "error",
                    ename=str(err.get("ename") or "Error"),
                    evalue=str(err.get("evalue") or ""),
                    traceback=tb_lines,
                )
            )

        cell.outputs = nb_outs
        cell.execution_count = executed
        err_obj = errs[0] if errs else None
        cell_results.append(
            {
                "cell_index": idx,
                "title": title,
                "ok": err_obj is None and bool(res.get("ok")),
                "stdout_preview": str(res.get("stdout") or "")[:300],
                "error": err_obj.get("evalue") if err_obj else None,
                "truncated": False,
            }
        )
        if err_obj is not None or not res.get("ok"):
            failed_cell = idx
            if stop_on_error:
                break

    dest = Path(output_path).expanduser().resolve() if output_path else (nb_file if in_place else None)
    if dest is not None:
        nbformat.write(nb, str(dest))

    return {
        "ok": failed_cell is None,
        "target": "local",
        "account_id": "local",
        "session": sess_name,
        "endpoint": "local",
        "hardware": "LOCAL_GPU",
        "auto_created": False,
        "auto_stopped": False,
        "executed_cells": executed,
        "failed_cell": failed_cell,
        "output_notebook": str(dest) if dest else None,
        "images": saved_images,
        "cells": cell_results,
        "elapsed_seconds": round(time.perf_counter() - started, 2),
        "cost_cu": 0.0,
        "python_executable": py,
    }


def execute_local_shell(
    command: str,
    cwd: str = "",
    timeout: float = 180.0,
    env: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    work_dir = (cwd or "").strip() or os.getcwd()
    run_env = os.environ.copy()
    if env:
        for k, v in env.items():
            run_env[str(k)] = str(v)

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    shell_cmd = (
        ["powershell", "-NoProfile", "-Command", command]
        if platform.system() == "Windows"
        else ["bash", "-lc", command]
    )
    proc = subprocess.Popen(
        shell_cmd,
        cwd=work_dir,
        env=run_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creation_flags,
    )
    try:
        stdout_str, stderr_str = proc.communicate(timeout=timeout)
        return {
            "ok": proc.returncode == 0,
            "target": "local",
            "hardware": "LOCAL_GPU",
            "exit_code": proc.returncode,
            "stdout": stdout_str or "",
            "stderr": stderr_str or "",
            "elapsed_seconds": round(time.perf_counter() - started, 2),
            "cost_cu": 0.0,
        }
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc.pid)
        try:
            proc.communicate(timeout=3)
        except Exception:
            pass
        return {
            "ok": False,
            "target": "local",
            "hardware": "LOCAL_GPU",
            "exit_code": -1,
            "stdout": "",
            "stderr": f"本地命令超时（>{timeout}s）",
            "elapsed_seconds": round(time.perf_counter() - started, 2),
            "cost_cu": 0.0,
        }
