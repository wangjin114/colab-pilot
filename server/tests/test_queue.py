"""Exercise the console queue without cloud connections or GPU workloads."""
import json
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

import console_jobs
import local_gpu
import server
from console_jobs import ConsoleJobManager


def wait_view(jm, jid, check=lambda v: v["finished"]):
    deadline = monotonic() + 8
    while monotonic() < deadline:
        view = jm.get_job_view(jid)
        if check(view):
            return view
        sleep(.02)
    pytest.fail("console job did not reach expected state")


@pytest.fixture
def held(monkeypatch, tmp_path):
    entered, release = Event(), Event()
    calls = []
    def run(**args):
        calls.append(args)
        args["kernel_guard"]("test-kernel")
        args["on_session_ready"](SimpleNamespace(name="vm", endpoint="original", accelerator="T4"),
                                 False, "a")
        entered.set()
        assert release.wait(5)
        if args["code"] == "raise":
            raise RuntimeError("connection lost")
        return {"ok": args["code"] != "fail", "stdout": args["code"]}

    monkeypatch.setattr(console_jobs, "get_data_dir", lambda: tmp_path)
    jm = ConsoleJobManager(SimpleNamespace(interrupt_kernel=lambda **kw: {"ok": True}),
                           SimpleNamespace(run_code=run), persist=True)
    monkeypatch.setattr(server, "job_manager", jm)
    jid = jm.start_job(code="first")["job_id"]
    assert entered.wait(3)
    try:
        yield jm, jid, calls, release
    finally:
        release.set()
        wait_view(jm, jid)


def test_single_flight(held):
    jm, jid, calls, _ = held
    with pytest.raises(ValueError):
        jm.start_job(code="duplicate")
    assert len(calls) == 1


def test_fifo_cancel_pin_and_recovery(held, tmp_path):
    jm, jid, calls, release = held
    def send(action, **kw):
        return server._do_console_job(dict(action=action, job_id=jid, **kw))
    send("enqueue", code="second", account="wrong", auto_create=True)
    view = send("enqueue", code="private pending")
    remove = view["queue"][-1]["id"]
    assert "private pending" not in (tmp_path / "console_job_checkpoint.json").read_text("utf8")
    assert len(jm.get_recoverable_job_view()["queue"]) == 2
    send("dequeue", item_id=remove)
    with pytest.raises(ValueError):
        send("dequeue", item_id=remove)
    send("enqueue", code="third")
    release.set()
    final = wait_view(jm, jid)
    assert [c["code"] for c in calls] == ["first", "second", "third"]
    assert all(c["session"] == "original" and c["account"] == "a" and
               not c["auto_create"] and not c["auto_stop"] for c in calls[1:])
    assert final["status"] == "done" and final["step"] == 3
    assert [s["output"] for s in final["completed_steps"]] == ["first", "second"]
    assert final["execution"]["stdout"] == "third"
    with pytest.raises(ValueError):
        jm.enqueue(jid, "too late")


@pytest.mark.parametrize("bad", ["fail", "raise"])
def test_failure_skips_tail(held, bad):
    jm, jid, calls, release = held
    jm.enqueue(jid, bad)
    jm.enqueue(jid, "must not run")
    release.set()
    v = wait_view(jm, jid)
    assert v["status"] == "error" and v["skipped"] == 1
    assert not v["queue"] and len(calls) == 2


def test_interrupt_cancels_pending_even_if_current_succeeds(held):
    jm, jid, calls, release = held
    jm.enqueue(jid, "never")
    jm.interrupt_job(jid)
    with pytest.raises(ValueError):
        jm.enqueue(jid, "too late")
    release.set()
    assert wait_view(jm, jid)["skipped"] == 1
    assert len(calls) == 1


def test_queue_limit_and_stop_policy(held):
    jm, jid, _, _ = held
    with pytest.raises(ValueError):
        jm.enqueue(jid, " ")
    jm._jobs[jid].auto_stop = True
    with pytest.raises(ValueError):
        jm.enqueue(jid, "after stop")
    jm._jobs[jid].auto_stop = False
    for i in range(console_jobs.MAX_STEPS - 1):
        jm.enqueue(jid, str(i))
    with pytest.raises(ValueError):
        jm.enqueue(jid, "too many")


def test_live_local_state():
    jm = ConsoleJobManager(None, None)
    name = "queue-test"
    try:
        jid = jm.start_job(code="import time\nx = 41\nprint('ready', flush=True)\ntime.sleep(.55)",
                           target="local", session=name)["job_id"]
        wait_view(jm, jid, lambda v: "ready" in v["execution"]["stdout"])
        jm.enqueue(jid, "print(x + 1)")
        v = wait_view(jm, jid)
        assert v["step"] == 2 and v["execution"]["stdout"].strip() == "42"
    finally:
        local_gpu.restart_local_kernel(name)


@pytest.mark.parametrize("change", ["account", "endpoint", "kernel"])
def test_changed_target_aborts_before_submission(held, change):
    jm, jid, _, release = held
    def changed(**args):
        args["on_session_ready"](SimpleNamespace(name="vm", accelerator="T4",
                                     endpoint="other" if change == "endpoint" else "original"),
                                 False, "b" if change == "account" else "a")
        args["kernel_guard"]("replacement" if change == "kernel" else "test-kernel")
        pytest.fail("should never reach execution")
    jm._executor.run_code = changed
    jm.enqueue(jid, "second")
    jm.enqueue(jid, "third")
    release.set()
    view = wait_view(jm, jid)
    assert view["status"] == "error" and view["skipped"] == 1
    assert "停止排队执行" in view["error"]


def test_foreign_checkpoint_read_only_then_restart_skips_pending(held, tmp_path, monkeypatch):
    jm, jid, _, _ = held
    jm.enqueue(jid, "unsubmitted")
    path = tmp_path / "console_job_checkpoint.json"
    saved = json.loads(path.read_text("utf8"))
    saved["pid"] += 1
    path.write_text(json.dumps(saved), encoding="utf8")
    other = ConsoleJobManager(None, None, persist=True)
    monkeypatch.setattr(console_jobs.psutil, "pid_exists", lambda _: True)
    view = other.get_recoverable_job_view()
    assert view["pending_count"] == 1 and view["read_only"] and not view["skipped"]
    monkeypatch.setattr(console_jobs.psutil, "pid_exists", lambda _: False)
    view = other.get_recoverable_job_view()
    assert view["skipped"] == 1 and view["status"] == "interrupted"
    assert not other.has_running_jobs()


def test_local_disconnect_does_not_replay(monkeypatch):
    def disconnect(*args, **kwargs):
        raise ConnectionError("lost reply")
    monkeypatch.setattr(local_gpu.LocalKernelSession, "execute", disconnect)
    monkeypatch.setattr(local_gpu, "_execute_local_python_stateless",
                        lambda **kw: pytest.fail("submitted twice"))
    jm = ConsoleJobManager(None, None)
    jid = jm.start_job(code="print(1)", target="local")["job_id"]
    assert wait_view(jm, jid)["error"] == "lost reply"

def test_desktop_host_stdin_not_shared_with_kernel(tmp_path):
    """The desktop host keeps a blocking read open until the window closes."""
    import subprocess
    import sys
    from pathlib import Path

    host = tmp_path / "host_repro.py"
    host.write_text("""
import sys, threading
sys.path.insert(0, sys.argv[1])
import local_gpu

def run():
    result = local_gpu.execute_local_python(
        code="print(42)", python_bin=sys.executable, kernel_guard=lambda proc: None)
    print(result["stdout"].strip(), flush=True)

threading.Timer(.15, run).start()
sys.stdin.readline()
""", encoding="utf8")
    with subprocess.Popen([sys.executable, "-I", str(host), str(Path(local_gpu.__file__).parent)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
        import threading
        line = []
        reader = threading.Thread(target=lambda: line.append(child.stdout.readline().strip()), daemon=True)
        reader.start()
        reader.join(timeout=6)
        ready = not reader.is_alive()
        child.stdin.close()
        reader.join(timeout=8)
        assert ready and line == [b"42"]
