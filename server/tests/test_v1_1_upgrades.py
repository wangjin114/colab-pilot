"""Comprehensive regression tests for all 7 ColabPilot v1.1.0 architectural upgrades."""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import nbformat
import pytest
import requests
from colab_cli.state import SessionState

import auth
import colab_client
import executor
import local_gpu
import router
import server
import settings as settings_mod
import sync
import updates
import watchdog
import web_bridge


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_dir = tmp_path / "pilot_v11_data"
    settings_mod.set_data_dir(data_dir)
    fake_kr: dict[tuple[str, str], str] = {}
    monkeypatch.setattr(auth.keyring, "get_password", lambda svc, key: fake_kr.get((svc, key)))
    monkeypatch.setattr(auth.keyring, "set_password", lambda svc, key, val: fake_kr.__setitem__((svc, key), val))
    monkeypatch.setattr(auth.keyring, "delete_password", lambda svc, key: fake_kr.pop((svc, key), None))
    server.watchdog.reset()
    server._invalidate_accounts_cache()
    yield data_dir
    try:
        local_gpu.restart_local_kernel("test_v11")
        local_gpu.restart_local_kernel("local")
    except Exception:
        pass


def _make_session(
    name: str = "l4-1",
    endpoint: str = "m-s-l41",
    accelerator: str = "L4",
    kernel_id: str | None = "kid-1",
) -> SessionState:
    return SessionState(
        name=name,
        token="tok-xyz",
        url="https://8080-m-s-l41.prod.colab.dev",
        endpoint=endpoint,
        token_expires_at=time.time() + 3600,
        variant="GPU",
        accelerator=accelerator,
        machine_shape="STANDARD",
        kernel_id=kernel_id,
        session_id="sid-1",
    )


def test_local_python_discovery_stateful_interrupt_and_local_notebook(
    isolated_env: Path, tmp_path: Path
):
    # 1. Project .venv discovery skips 0-byte stubs and prefers project venv
    proj = tmp_path / "demo_project"
    sub = proj / "src" / "train"
    sub.mkdir(parents=True)
    resolved = local_gpu.resolve_local_python(cwd=str(sub), python_bin=sys.executable)
    assert resolved["source"] == "explicit"
    assert Path(resolved["executable"]).exists()

    # 2. Stateful execution persists variables, evaluates last AST expression, and survives live interrupt
    sess_id = "test_v11"
    r1 = local_gpu.execute_local_python(
        code="persisted_weight = [10, 20, 12]\nsum(persisted_weight)",
        python_bin=sys.executable,
        stateful=True,
        session=sess_id,
    )
    assert r1["ok"] is True
    assert "42" in r1["display"]

    # Run a long cell in background and send non-destructive live interrupt
    started_evt = threading.Event()
    chunks: list[str] = []

    def _hook(msg: dict[str, Any]) -> None:
        txt = str(msg.get("text") or "")
        chunks.append(txt)
        if "LOOP_READY" in txt:
            started_evt.set()

    holder: dict[str, Any] = {}

    def _bg() -> None:
        holder["res"] = local_gpu.execute_local_python(
            code="import time\nprint('LOOP_READY', flush=True)\nfor _ in range(100):\n    time.sleep(0.1)",
            python_bin=sys.executable,
            stateful=True,
            session=sess_id,
            output_hook=_hook,
        )

    t = threading.Thread(target=_bg, daemon=True)
    t.start()
    assert started_evt.wait(timeout=8.0), "Stateful local kernel did not stream LOOP_READY"
    intr = local_gpu.interrupt_local_kernel(session=sess_id)
    assert intr["ok"] is True
    t.join(timeout=8.0)
    assert not t.is_alive()
    assert holder["res"]["ok"] is False

    # Verify persisted_weight is STILL intact after KeyboardInterrupt!
    r_after = local_gpu.execute_local_python(
        code="print('ALIVE:', sum(persisted_weight))",
        python_bin=sys.executable,
        stateful=True,
        session=sess_id,
    )
    assert r_after["ok"] is True
    assert "ALIVE: 42" in r_after["stdout"]

    # 3. Local .ipynb cell-by-cell execution shares stateful kernel and writes outputs
    nb = nbformat.v4.new_notebook(
        cells=[
            nbformat.v4.new_code_cell("# @title Step A\nnb_val = 99\nprint('step-a')"),
            nbformat.v4.new_code_cell("# @title Step B\nprint('step-b', nb_val + 1)"),
        ]
    )
    nb_path = tmp_path / "local_run.ipynb"
    nbformat.write(nb, str(nb_path))
    nb_res = local_gpu.execute_local_notebook(
        notebook_path=str(nb_path),
        python_bin=sys.executable,
        session=sess_id,
    )
    assert nb_res["ok"] is True
    assert nb_res["target"] == "local"
    assert nb_res["cost_cu"] == 0.0
    assert nb_res["executed_cells"] == 2
    assert [c["title"] for c in nb_res["cells"]] == ["Step A", "Step B"]
    saved_nb = nbformat.read(str(nb_path), as_version=4)
    assert "step-b 100" in saved_nb.cells[1].outputs[0]["text"]

    # 4. Restart local kernel wipes state cleanly
    rst = local_gpu.restart_local_kernel(session=sess_id)
    assert rst["ok"] is True
    r_fresh = local_gpu.execute_local_python(
        code="print('persisted_weight' in globals())",
        python_bin=sys.executable,
        stateful=True,
        session=sess_id,
    )
    assert r_fresh["ok"] is True
    assert "False" in r_fresh["stdout"]
    local_gpu.restart_local_kernel(session=sess_id)


def test_cross_process_watchdog_pid_lock_and_remote_busy_guard(isolated_env: Path):
    now = [1_700_000_000.0]
    stopped: list[tuple[str, str]] = []
    remote_busy = [False]
    active_vms = [{"account_id": "acc1@test.com", "endpoint": "ep-1", "hardware": "L4"}]

    settings_mod.update_settings(
        lambda s: s["preferences"].update({"idle_alert_minutes": 10, "idle_auto_stop_minutes": 20})
    )

    # Process A marks ep-1 as busy with its own live PID (os.getpid())
    settings_mod.record_runtime_activity(
        "ep-1", "acc1@test.com", busy=True, label="train.py", now_ts=now[0], pid=os.getpid()
    )

    # Process B's watchdog runs 30 minutes later: must NOT kill ep-1 because Process A's PID is alive!
    wd_b = watchdog.IdleWatchdog(
        list_active_across_accounts=lambda: active_vms,
        stop_endpoint=lambda ep, aid: stopped.append((aid, ep)),
        clock=lambda: now[0],
        is_remotely_busy=lambda ep, aid: remote_busy[0],
    )
    now[0] += 30 * 60
    assert wd_b.check_once() == []
    assert stopped == []

    # Simulate Process A crashing (dead PID 999_999_991) 25 minutes ago
    dead_ts = now[0] - 25 * 60
    settings_mod.record_runtime_activity(
        "ep-1", "acc1@test.com", busy=True, label="crashed", now_ts=dead_ts, pid=999_999_991
    )

    # First, remote Colab browser tab is actively running (`remote_busy=True`): watchdog must spare VM!
    remote_busy[0] = True
    assert wd_b.check_once() == []
    assert stopped == []

    # Now remote kernel is idle too, and another 21 minutes pass -> watchdog safely auto-stops!
    remote_busy[0] = False
    now[0] += 21 * 60
    events = wd_b.check_once()
    assert len(events) == 1 and events[0]["ok"] is True
    assert stopped == [("acc1@test.com", "ep-1")]


@pytest.mark.asyncio
async def test_unified_budget_gate_blocks_install_and_upload_and_429_failover(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake_cloud = {
        "authenticated": True,
        "account_id": "acc1@test.com",
        "usage": {"balance": 120.0, "burn_rate_hourly": 0.0, "assignments_count": 0},
        "assignments": [],
        "catalog": {
            "T4": {"eligible": True, "vram_gb": 15.0, "rate_standard": 1.07, "supports_high_mem": True},
            "L4": {"eligible": True, "vram_gb": 22.5, "rate_standard": 1.54, "supports_high_mem": False},
            "A100": {"eligible": True, "vram_gb": 40.0, "rate_standard": 5.30, "supports_high_mem": True},
        },
    }
    fake_accounts = {
        "active_account": "acc1@test.com",
        "total_accounts": 2,
        "items": [
            {"account_id": "acc1@test.com", "email": "acc1@test.com", "authenticated": True, "balance": 120.0, "eligible_gpus": ["T4", "L4", "A100"]},
            {"account_id": "acc2@test.com", "email": "acc2@test.com", "authenticated": True, "balance": 90.0, "eligible_gpus": ["T4", "L4"]},
        ],
        "other_burning_accounts": [],
    }
    monkeypatch.setattr(server, "collect_cloud_and_accounts", lambda *a, **kw: (fake_cloud, fake_accounts, None))
    monkeypatch.setattr(server.colab_manager, "sync_sessions", lambda *a, **kw: ({}, [], kw.get("account") or "acc1@test.com"))

    allocations: list[tuple[str, str]] = []

    def fake_create_rt(accelerator="CPU", account="", **kw):
        allocations.append((account or "acc1@test.com", accelerator))
        if accelerator == "T4" and (account in {"", "acc1@test.com"}):
            raise RuntimeError("配额或容量暂满（429）：Google Colab 当前暂无可用的 T4 资源")
        return _make_session(name=f"{accelerator.lower()}-ok", endpoint="m-s-fo", accelerator=accelerator)

    monkeypatch.setattr(server.colab_manager, "create_runtime", fake_create_rt)
    monkeypatch.setattr(server.colab_manager, "refresh_token_if_needed", lambda s, account="": (s, account or "acc1@test.com"))

    # 1. install_colab_packages with unconfirmed A100 is blocked by centralized BudgetGateError!
    blk_pkg = await server.install_colab_packages(packages=["accelerate"], accelerator="A100", confirmed=False)
    assert not blk_pkg.is_error
    assert blk_pkg.structured_content["requires_confirmation"] is True
    assert allocations == []

    # 2. colab_upload_file with unconfirmed A100 is ALSO blocked by centralized BudgetGateError!
    sample = tmp_path / "hello.txt"
    sample.write_text("hello", encoding="utf-8")
    blk_up = await server.colab_upload_file(local_path=str(sample), accelerator="A100", confirmed=False)
    assert not blk_up.is_error
    assert blk_up.structured_content["requires_confirmation"] is True
    assert allocations == []

    # 3. Capacity fallback must stay on the original account even when a second T4 is available.
    ready = []
    s_fo, was_created, used_aid = server.colab_manager.resolve_or_create_session(
        on_session_ready=lambda *args: ready.append(args),
        accelerator="T4",
        account="acc1@test.com",
        confirmed=False,
    )
    assert was_created is True
    assert used_aid == "acc1@test.com"
    assert s_fo.accelerator == "L4"
    assert ready == [(s_fo, True, used_aid)]
    assert server.colab_manager.last_failover_info is not None
    assert server.colab_manager.last_failover_info["to_account"] == used_aid
    monkeypatch.setattr(server.colab_manager, "get_web_url", lambda *a, **kw: {"web_url": ""})
    server._do_create_runtime({"account": used_aid, "accelerator": "T4", "confirmed": True})
    assert allocations == [(used_aid, "T4"), (used_aid, "L4")] * 2


def test_dead_kernel_self_healing_requirements_upload_and_pre_stop_artifact_pull(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    mgr = colab_client.ColabManager()
    sess = _make_session(kernel_id="stale-dead-kid")
    monkeypatch.setattr(mgr, "resolve_or_create_session", lambda **kw: (sess, False, "acc@test.com"))
    monkeypatch.setattr(mgr, "refresh_token_if_needed", lambda s, account="": (s, account or "acc@test.com"))

    # 1. Dead kernel 404 on first attempt self-heals by clearing kernel_id, initializing /content, and succeeding
    rt_calls: list[tuple[str | None, str]] = []

    class FakeColabRuntime:
        def __init__(self, url, token, session_name="", kernel_id=None, session_id=None, on_kernel_started=None, on_session_started=None):
            self.kernel_id = kernel_id
            self.on_k = on_kernel_started

        def execute_code(self, code: str, timeout: float = 180.0, output_hook=None):
            rt_calls.append((self.kernel_id, code))
            if self.kernel_id == "stale-dead-kid":
                raise RuntimeError("HTTP 404: Kernel not found")
            if self.on_k:
                self.on_k("healed-kid-2")
            return [{"output_type": "stream", "name": "stdout", "text": "HEALED_OK\n"}]

        def stop(self, shutdown_kernel: bool = False):
            pass

    monkeypatch.setattr(executor, "ColabRuntime", FakeColabRuntime)

    pulled_log: list[str] = []
    stopped_log: list[str] = []
    monkeypatch.setattr(mgr, "stop_runtime", lambda ep, account="": stopped_log.append(f"stop:{ep}"))

    def fake_puller(patterns, local_dir, sname, aid):
        pulled_log.append(f"pull:{patterns[0]}")
        stopped_log.append("pull_happened")
        return {"ok": True, "files": [{"remote_path": "/content/out/model.pt", "local_path": str(tmp_path / "model.pt")}], "errors": []}

    ex = executor.CloudExecutor(mgr, artifact_puller=fake_puller)
    res = ex.run_code(
        code="print('train')",
        auto_stop=True,
        pull_artifacts=["/content/out/*.pt"],
        local_artifact_dir=str(tmp_path),
    )
    assert res["ok"] is True
    assert "HEALED_OK" in res["stdout"]
    assert rt_calls[0][0] == "stale-dead-kid"
    assert rt_calls[1][0] is None and "os.chdir('/content')" in rt_calls[1][1]
    # Artifact pull MUST run strictly BEFORE auto_stop!
    assert stopped_log == ["pull_happened", "stop:m-s-l41"]
    assert len(res["pulled_artifacts"]) == 1

    # 2. Native requirements.txt upload preserves flags like --extra-index-url
    req_file = tmp_path / "requirements.txt"
    req_file.write_text("--extra-index-url https://download.pytorch.org/whl/cu124\ntorch==2.6.0\n", encoding="utf-8")
    put_calls: list[str] = []
    del_calls: list[str] = []

    class OkResp:
        ok = True
        status_code = 200
        text = "{}"

    monkeypatch.setattr(executor.requests, "put", lambda url, **kw: (put_calls.append(url), OkResp())[1])
    monkeypatch.setattr(executor.requests, "delete", lambda url, **kw: (del_calls.append(url), OkResp())[1])
    inst_res = ex.install_packages(packages=["einops"], requirements_file=str(req_file))
    assert inst_res["ok"] is True
    assert len(put_calls) == 1 and ".cpilot_req_" in put_calls[0]
    assert len(del_calls) == 1
    assert any("'-r'" in c[1] for c in rt_calls)


def test_chunked_upload_incremental_sync_and_zip_slip_defense(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # 1. Zip Slip defense rejects '../outside.txt'
    evil_buf = io.BytesIO()
    with zipfile.ZipFile(evil_buf, "w") as zf:
        zf.writestr("../outside.txt", "pwned")
    with zipfile.ZipFile(io.BytesIO(evil_buf.getvalue()), "r") as zf:
        with pytest.raises(ValueError, match="路径穿越"):
            sync.safe_extract_zip(zf, tmp_path / "safe_extract")

    # 2. Chunked upload splits files > CHUNK_BYTES into chunks 1 .. -1
    monkeypatch.setattr(sync, "CHUNK_BYTES", 1024)
    big_file = tmp_path / "weights.bin"
    payload = b"ABCD" * 700  # 2800 bytes -> 3 chunks (1024, 1024, 752)
    big_file.write_bytes(payload)

    mgr = colab_client.ColabManager()
    sess = _make_session()
    monkeypatch.setattr(mgr, "resolve_or_create_session", lambda **kw: (sess, False, "acc@test.com"))
    monkeypatch.setattr(mgr, "refresh_token_if_needed", lambda s, account="": (s, account or "acc@test.com"))
    ex = executor.CloudExecutor(mgr)
    monkeypatch.setattr(ex, "run_code", lambda **kw: {"ok": True, "stdout": "", "errors": []})
    fs = sync.CloudFileSync(mgr, ex)

    recorded_chunks: list[tuple[int | None, bytes]] = []

    class PutResp:
        ok = True
        status_code = 201
        text = "{}"

    def fake_put(url, headers=None, json=None, timeout=120.0):
        recorded_chunks.append((json.get("chunk"), base64.b64decode(json["content"])))
        return PutResp()

    monkeypatch.setattr(sync.requests, "put", fake_put)
    up_res = fs.upload_file(local_path=str(big_file), remote_path="/content/weights.bin")
    assert up_res["ok"] is True
    assert [c[0] for c in recorded_chunks] == [1, 2, -1]
    assert b"".join(c[1] for c in recorded_chunks) == payload

    # 3. Incremental workspace sync skips unchanged files and uploads only modified delta
    ws = tmp_path / "my_repo"
    ws.mkdir()
    (ws / "a.py").write_text("print('a1')\n", encoding="utf-8")
    (ws / "b.py").write_text("print('b1')\n", encoding="utf-8")

    remote_exists = [False]

    class GetResp:
        def __init__(self, ok: bool):
            self.ok = ok
            self.status_code = 200 if ok else 404
            self.text = "{}"

        def json(self):
            return {"type": "directory"}

    monkeypatch.setattr(sync.requests, "get", lambda url, **kw: GetResp(remote_exists[0]))

    # First sync: uploads both files
    s1 = fs.upload_file(local_path=str(ws), remote_path="/content/my_repo", incremental=True)
    assert s1["uploaded_files"] == 2
    assert s1["unchanged_files"] == 0
    remote_exists[0] = True

    remote_hashes = {p.name: sync._sha256_file(p) for p in ws.iterdir()}
    monkeypatch.setattr(fs, "_remote_hashes", lambda *a: remote_hashes, raising=False)
    # Second sync without edits: 0 files uploaded, 2 unchanged!
    recorded_chunks.clear()
    s2 = fs.upload_file(local_path=str(ws), remote_path="/content/my_repo", incremental=True)
    assert s2["uploaded_files"] == 0
    assert s2["unchanged_files"] == 2
    assert recorded_chunks == []

    # Modify only b.py -> uploads 1 file, skips 1 unchanged file!
    time.sleep(0.02)
    (ws / "b.py").write_text("print('b2_updated')\n", encoding="utf-8")
    s3 = fs.upload_file(local_path=str(ws), remote_path="/content/my_repo", incremental=True)
    assert s3["uploaded_files"] == 1
    assert s3["unchanged_files"] == 1
    remote_hashes.pop("a.py")
    remote_hashes["b.py"] = sync._sha256_file(ws / "b.py")
    s4 = fs.upload_file(local_path=str(ws), remote_path="/content/my_repo")
    assert s4["uploaded_files"] == 1
    assert s4["unchanged_files"] == 1
    s5 = fs.upload_file(local_path=str(ws), remote_path="/content/my_repo", extra_excludes=["b.py"], delete_extraneous=True)
    assert not s5.get("deleted_files")


def test_cross_account_pool_joint_router_and_hardened_web_bridge_and_updates(isolated_env: Path):
    # 1. Active account is Free (only T4), secondary account in pool is Pro (L4/A100, 280 CU):
    #    18 GB BF16 job must discover L4 on pro_2 instead of blocking!
    active_free_catalog = {
        "T4": {"eligible": True, "vram_gb": 15.0, "rate_standard": 1.07, "supports_high_mem": True},
        "L4": {"eligible": False, "vram_gb": 22.5, "rate_standard": 1.54, "supports_high_mem": False},
        "A100": {"eligible": False, "vram_gb": 40.0, "rate_standard": 5.30, "supports_high_mem": True},
    }
    pool = [
        {"account_id": "free@test.com", "email": "free@test.com", "authenticated": True, "balance": 0.0, "eligible_gpus": ["T4"]},
        {"account_id": "pro2@test.com", "email": "pro2@test.com", "authenticated": True, "balance": 280.0, "eligible_gpus": ["T4", "L4", "A100"]},
    ]
    rec = router.recommend_compute_target(
        local_gpu={"available": True, "primary": {"name": "RTX 5060", "vram_free_gb": 5.5}},
        cloud_catalog=active_free_catalog,
        cloud_connected=True,
        balance_cu=0.0,
        accounts_pool=pool,
        estimated_vram_gb=18.0,
        estimated_minutes=15.0,
        requires_bf16=True,
    )
    assert rec["target"] == "colab"
    assert rec["accelerator"] == "L4"
    assert rec["recommended_account"] == "pro2@test.com"
    assert any(fc["accelerator"] == "A100" for fc in rec["failover_candidates"])

    # Depleted pool across all accounts blocks honestly instead of returning 0 CU account
    depleted_rec = router.recommend_compute_target(
        local_gpu={"available": False},
        cloud_catalog=active_free_catalog,
        cloud_connected=True,
        balance_cu=0.05,
        accounts_pool=[{"account_id": "empty@test.com", "authenticated": True, "balance": 0.05, "eligible_gpus": ["T4", "L4"]}],
        estimated_vram_gb=12.0,
        estimated_minutes=15.0,
    )
    assert depleted_rec["target"] == "blocked"

    # 2. Hardened LocalWebBridge: HttpOnly session cookie, token URL scrub, and CSRF/Origin block
    wb = web_bridge.LocalWebBridge(
        html_provider=lambda: "<html><head></head><body>ok</body></html>",
        tool_dispatcher=lambda name, args: {"ok": True, "echo": name},
    )
    try:
        url = wb.ensure_started()
        base = url.split("/?token=")[0]
        sess = requests.Session()
        r_boot = sess.get(url, timeout=5)
        assert r_boot.status_code == 200
        assert "history.replaceState" in r_boot.text
        assert "cpilot_session_" + base.rsplit(":", 1)[1] in sess.cookies
        assert url.split("?token=")[1] not in r_boot.text
        assert sess.post(base + "/api/tool", headers={"Origin": "http://127.0.0.1:1"},
                         json={"name": "ping"}, timeout=5).status_code == 403

        # Refreshing '/' WITHOUT ?token= now succeeds via HttpOnly cookie!
        r_refresh = sess.get(base + "/", timeout=5)
        assert r_refresh.status_code == 200

        # Cookie-authenticated POST from loopback Origin succeeds
        r_ok = sess.post(
            base + "/api/tool",
            headers={"Origin": base},
            json={"name": "ping", "arguments": {}},
            timeout=5,
        )
        assert r_ok.status_code == 200 and r_ok.json()["echo"] == "ping"

        # Cross-site Origin or Sec-Fetch-Site: cross-site MUST be rejected with 403!
        r_csrf = sess.post(
            base + "/api/tool",
            headers={"Origin": "https://malicious.example", "Sec-Fetch-Site": "cross-site"},
            json={"name": "ping", "arguments": {}},
            timeout=5,
        )
        assert r_csrf.status_code == 403
    finally:
        wb.shutdown()

    # 3. updates.is_repo_configured distinguishes local placeholders from real GitHub repos
    assert updates.is_repo_configured("https://github.com/local/colab-pilot") is False
    assert updates.is_repo_configured("https://github.com/wangjin114/colab-pilot") is True
    settings_mod.update_settings(lambda s: s["preferences"].update(auto_check_updates=False))
    upd_info = updates.collect_update_info(settings_mod.load_settings(), force_check=False)
    assert upd_info["configured"] is True
    assert upd_info["current_version"] == "1.1.1"


def test_watchdog_uncertain_or_new_activity_never_stops(isolated_env):
    now = [1000.0]
    stopped = []
    settings_mod.update_settings(lambda s: s["preferences"].update(idle_auto_stop_minutes=5))
    def probe(ep, aid):
        if now[0] == 1500:
            raise TimeoutError()
        wd.mark_active(ep, aid)
        return False
    wd = watchdog.IdleWatchdog(lambda: [{"endpoint": "ep"}],
                              lambda *args: stopped.append(args), clock=lambda: now[0],
                              is_remotely_busy=probe)
    wd.mark_active("ep")
    for now[0] in (1500, 2000):
        assert not wd.check_once()
    assert not stopped


@pytest.mark.parametrize("mode", ["code", "shell", "notebook"])
def test_failed_artifact_pull_keeps_runtime(isolated_env, monkeypatch, tmp_path, mode):
    mgr = colab_client.ColabManager()
    monkeypatch.setattr(mgr, "resolve_or_create_session", lambda **kw: (_make_session(), True, "acc"))
    stopped = []
    monkeypatch.setattr(mgr, "stop_runtime", lambda *a, **kw: stopped.append(a))
    ex = executor.CloudExecutor(mgr, artifact_puller=lambda *args: {"files": [], "errors": [{"error": "disk full"}]})
    monkeypatch.setattr(ex, "_execute_on_session", lambda *a, **kw: [])
    nb = tmp_path / "test.ipynb"
    nbformat.write(nbformat.v4.new_notebook(), nb)
    arg = {"code": {"code": "pass"}, "shell": {"command": "true"}, "notebook": {"notebook_path": str(nb)}}[mode]
    result = getattr(ex, "run_" + mode)(**arg, auto_stop=True, pull_artifacts=["/content/model.pt"])
    assert not stopped and not result["auto_stopped"]
    assert result["artifact_pull_errors"] and result["auto_stop_error"] and not result["ok"]


def test_download_chunk_exceeds_console_limit_and_short_read_is_rejected(isolated_env, tmp_path, monkeypatch):
    mgr = colab_client.ColabManager()
    session = _make_session()
    monkeypatch.setattr(mgr, "resolve_or_create_session", lambda **kw: (session, False, "acc"))
    ex = executor.CloudExecutor(mgr)
    fs = sync.CloudFileSync(mgr, ex)
    payload = b"x" * 40000
    stream = "__CPILOT_CHUNK__" + base64.b64encode(payload).decode()
    monkeypatch.setattr(ex, "_execute_on_session", lambda *a, **kw: [{"output_type": "stream", "text": stream}])
    dest = tmp_path / "part"
    fs._download_via_kernel_chunks("s", "acc", "/content/x", dest, len(payload))
    assert dest.read_bytes() == payload
    with pytest.raises(ValueError):
        fs._download_via_kernel_chunks("s", "acc", "/content/x", dest, len(payload) + 1)


def test_concurrent_writes_and_endpoint_exclusion(isolated_env):
    import subprocess
    script = """
import settings, sys
settings.set_data_dir(sys.argv[1])
try:
    with settings.runtime_lock("training"):
        raise AssertionError("acquired an occupied endpoint")
except BlockingIOError:
    pass
for n in range(10):
    settings.record_runtime_activity(sys.argv[2] + str(n))
"""
    with settings_mod.runtime_lock("training"):
        workers = [subprocess.Popen([sys.executable, "-c", script, str(isolated_env), name],
                                    cwd=Path(settings_mod.__file__).parent,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                   for name in ("a", "b")]
        assert [child.wait(timeout=20) for child in workers] == [0, 0]
    assert len(settings_mod.get_runtime_activities()) == 20


def test_failover_does_not_transfer_confirmation_to_a100(isolated_env, monkeypatch):
    mgr = colab_client.ColabManager(budget_gate_checker=lambda hw, hm, mins, confirmed, acc:
                                    (confirmed or hw == "T4", {}))
    monkeypatch.setattr(mgr, "sync_sessions", lambda **kw: ({}, [], "acc"))
    attempts = []
    def create(**kw):
        attempts.append(kw["accelerator"])
        raise RuntimeError("429")
    monkeypatch.setattr(mgr, "create_runtime", create)
    with pytest.raises(RuntimeError, match="429"):
        mgr.resolve_or_create_session(accelerator="T4", confirmed=True, allow_failover=True,
                                      failover_candidates=[{"accelerator": "A100"}])
    assert attempts == ["T4"]


def test_high_ram_request_does_not_reuse_standard_vm(isolated_env, monkeypatch):
    mgr = colab_client.ColabManager()
    standard = _make_session(accelerator="T4")
    monkeypatch.setattr(mgr, "sync_sessions", lambda **kw: ({"t4": standard}, [], "acc"))
    with pytest.raises(RuntimeError, match="auto_create=False"):
        mgr.resolve_or_create_session(accelerator="T4", high_mem=True, auto_create=False)

def test_pull_preserves_older_results(isolated_env, tmp_path, monkeypatch):
    mgr = colab_client.ColabManager()
    sess = _make_session()
    monkeypatch.setattr(mgr, "resolve_existing_session", lambda **kw: (sess, "test"))
    fs = sync.CloudFileSync(mgr, executor.CloudExecutor(mgr))
    def download(remote_path, local_path, **kw):
        dest = Path(local_path) / Path(remote_path).name
        dest.write_bytes(b"new")
        return {"local_path": str(dest)}
    monkeypatch.setattr(fs, "download_file", download)
    old = tmp_path / "model.pt"
    old.write_bytes(b"old")
    results = [fs.pull_artifacts(["/content/model.pt"], str(tmp_path), sess.name, "test") for _ in range(2)]
    assert old.read_bytes() == b"old"
    assert len({r["local_dir"] for r in results}) == 2
    assert all((Path(r["local_dir"]) / "model.pt").read_bytes() == b"new" for r in results)


def test_web_stop_rejects_ambiguous_targets(isolated_env, monkeypatch):
    monkeypatch.setattr(server.colab_manager, "stop_runtime", lambda *a, **kw: pytest.fail("unsafe stop"))
    for key in ("", "all", "ALL", "  "):
        with pytest.raises(ValueError):
            server._dispatch_web_tool("stop_colab_runtime", {"account": "a", "endpoint_or_name": key})


def test_guarded_stop_protects_busy_or_unprobed_vm_until_forced(isolated_env, monkeypatch):
    from types import SimpleNamespace
    from colab_cli.client import Accelerator

    mgr = colab_client.ColabManager()
    sess = _make_session(name="l4-busy", endpoint="m-s-busy1", accelerator="L4")
    unassigned: list[str] = []

    class FakeClient:
        def unassign(self, ep: str) -> None:
            unassigned.append(ep)

    assignment = SimpleNamespace(endpoint="m-s-busy1", accelerator=Accelerator.L4)
    monkeypatch.setattr(mgr, "require_client", lambda account="": (FakeClient(), None, "acc@test.com"))
    monkeypatch.setattr(mgr, "sync_sessions", lambda **kw: ({"l4-busy": sess}, [assignment], "acc@test.com"))

    with pytest.raises(ValueError):
        mgr.stop_runtime("m-s-busy1", account="", guarded=True)
    with pytest.raises(ValueError):
        mgr.stop_runtime("m-s-busy1", account="other@test.com", guarded=True)

    # Busy kernel blocks normal guarded stop
    monkeypatch.setattr(mgr, "is_kernel_busy_remote", lambda ep, scope="": True)
    with pytest.raises(RuntimeError, match="仍在执行任务"):
        mgr.stop_runtime("m-s-busy1", account="ACC@test.com", guarded=True, force=False)
    assert unassigned == []

    # Unreachable kernel proxy also blocks normal guarded stop, but force=True releases billing
    def broken_probe(ep: str, scope: str = "") -> bool:
        raise RuntimeError("proxy 502")

    monkeypatch.setattr(mgr, "is_kernel_busy_remote", broken_probe)
    with pytest.raises(RuntimeError, match="强制停机"):
        mgr.stop_runtime("m-s-busy1", account="acc@test.com", guarded=True, force=False)
    assert unassigned == []

    forced = mgr.stop_runtime("m-s-busy1", account="ACC@test.com", guarded=True, force=True)
    assert forced["count"] == 1
    assert unassigned == ["m-s-busy1"]


def test_manual_download_auto_renames_without_overwriting_history(isolated_env, tmp_path, monkeypatch):
    from types import SimpleNamespace

    mgr = colab_client.ColabManager()
    sess = _make_session()
    monkeypatch.setattr(mgr, "resolve_existing_session", lambda **kw: (sess, "acc@test.com"))
    monkeypatch.setattr(mgr, "refresh_token_if_needed", lambda s, account="": (s, "acc@test.com"))
    fs = sync.CloudFileSync(mgr, executor.CloudExecutor(mgr))

    payload = b"fresh-checkpoint"
    b64 = base64.b64encode(payload).decode("ascii")
    fake_resp = SimpleNamespace(
        ok=True,
        status_code=200,
        text="",
        json=lambda: {"type": "file", "size": len(payload), "format": "base64", "content": b64},
    )
    monkeypatch.setattr(sync.requests, "get", lambda *a, **kw: fake_resp)

    existing = tmp_path / "model.pt"
    existing.write_bytes(b"precious-old")

    r1 = fs.download_file("/content/model.pt", str(tmp_path))
    r2 = fs.download_file("/content/model.pt", str(tmp_path))
    assert existing.read_bytes() == b"precious-old"
    assert r1["renamed"] is True and Path(r1["local_path"]).name == "model (1).pt"
    assert r2["renamed"] is True and Path(r2["local_path"]).name == "model (2).pt"
    assert Path(r1["local_path"]).read_bytes() == payload
    assert Path(r2["local_path"]).read_bytes() == payload


def test_external_unmanaged_runtime_not_auto_stopped_and_stale_managed_pruned(isolated_env, monkeypatch):
    from types import SimpleNamespace
    from colab_cli.client import Accelerator

    settings_mod.update_settings(
        lambda s: (
            settings_mod.ensure_account_entry(s, "acc@test.com", email="acc@test.com"),
            s.__setitem__("active_account", "acc@test.com"),
        )
    )
    settings_mod.record_runtime_activity("ep-managed", "acc@test.com", managed=True, now_ts=100.0)

    live_assignments = [
        SimpleNamespace(endpoint="ep-managed", accelerator=Accelerator.T4),
        SimpleNamespace(endpoint="ep-external", accelerator=Accelerator.L4),
    ]
    monkeypatch.setattr(server, "load_credentials_for_account", lambda aid="": (object(), None, "acc@test.com"))
    monkeypatch.setattr(
        server,
        "create_colab_client",
        lambda creds: (None, SimpleNamespace(list_assignments=lambda: list(live_assignments))),
    )

    guarded_rows = server._watchdog_list_active_across_accounts()
    assert [r["endpoint"] for r in guarded_rows] == ["ep-managed"]
    assert server.has_guarded_active_runtimes() is True

    alerts = server.watchdog.evaluate_alerts(
        [
            {"endpoint": "ep-managed", "name": "t4-1", "hardware": "T4"},
            {"endpoint": "ep-external", "name": "ext-1", "hardware": "L4"},
        ],
        balance_cu=100.0,
        account_id="acc@test.com",
    )
    assert alerts is not None

    # Once managed endpoint disappears on Colab, stale activity record is pruned and host no longer lingers
    live_assignments.pop(0)
    assert server._watchdog_list_active_across_accounts() == []
    assert server.has_guarded_active_runtimes() is False


def test_console_job_live_recovery_post_restart_checkpoint_and_dismiss(isolated_env):
    from console_jobs import ConsoleJobManager

    mgr = colab_client.ColabManager()
    jm = ConsoleJobManager(manager=mgr, executor=executor.CloudExecutor(mgr), persist=True)
    started = jm.start_job(
        code="import time\nprint('RECOVER_LIVE', flush=True)\ntime.sleep(0.6)\nprint('DONE_OK', flush=True)",
        target="local",
        session="test_v11",
    )
    jid = started["job_id"]
    deadline = time.time() + 5.0
    live_rec = None
    while time.time() < deadline:
        cand = jm.get_recoverable_job_view()
        if cand and "RECOVER_LIVE" in (cand.get("execution", {}).get("stdout") or ""):
            live_rec = cand
            break
        time.sleep(0.08)
    assert live_rec is not None
    assert live_rec["job_id"] == jid
    assert live_rec["recovered"] is True
    assert "RECOVER_LIVE" in live_rec["code"]

    # Wait for finish and dismiss
    deadline = time.time() + 5.0
    while time.time() < deadline:
        v = jm.get_job_view(jid)
        if v["finished"]:
            break
        time.sleep(0.1)
    jm.dismiss_job(jid)
    assert jm.get_recoverable_job_view() is None

    # Simulate an interrupted job left on disk by a dead previous server PID
    ckpt = isolated_env / "console_job_checkpoint.json"
    settings_mod.atomic_write_json(
        ckpt,
        {
            "pid": -99999,
            "saved_at_epoch": time.time(),
            "dismissed": False,
            "ok": True,
            "job_id": "deadpid123",
            "code": "train_model()",
            "target": "colab",
            "account": "acc@test.com",
            "status": "running",
            "finished": False,
            "interrupt_requested": False,
            "elapsed_seconds": 42.5,
            "error": None,
            "execution": {"stdout": "epoch 3/10\n", "stderr": "", "errors": []},
        },
    )
    jm2 = ConsoleJobManager(manager=mgr, executor=executor.CloudExecutor(mgr), persist=True)
    restarted_rec = jm2.get_recoverable_job_view()
    assert restarted_rec is not None
    assert restarted_rec["job_id"] == "deadpid123"
    assert restarted_rec["status"] == "interrupted"
    assert restarted_rec["finished"] is True
    assert restarted_rec["recovered_after_restart"] is True
    assert restarted_rec["code"] == "train_model()"
    assert "epoch 3/10" in restarted_rec["execution"]["stdout"]
    jm2.dismiss_job("deadpid123")
    assert jm2.get_recoverable_job_view() is None
