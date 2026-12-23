import time
from pathlib import Path

import local_gpu
from console_jobs import ConsoleJobManager
from colab_client import ColabManager
from executor import CloudExecutor
from router import check_budget_gate, recommend_compute_target
from settings import DEFAULT_PREFERENCES, load_settings, set_data_dir, update_settings
from sync import collect_workspace_files
from watchdog import IdleWatchdog
from web_bridge import LocalWebBridge
import requests


def test_local_gpu_magic_and_streaming_interrupt():
    chunks = []
    res = local_gpu.execute_local_python(
        code="!echo MAGIC_OK\nprint(6 * 7)",
        output_hook=lambda m: chunks.append(m.get("text", "")),
    )
    assert res["ok"] is True
    assert "42" in res["stdout"]
    assert any("42" in c for c in chunks)

    # Test ConsoleJobManager local streaming + live interrupt
    mgr = ColabManager()
    jm = ConsoleJobManager(manager=mgr, executor=CloudExecutor(mgr))
    started = jm.start_job(
        code="import time\nprint('JOB_READY', flush=True)\ntime.sleep(30)",
        target="local",
    )
    jid = started["job_id"]
    deadline = time.time() + 5.0
    while time.time() < deadline:
        v = jm.get_job_view(jid)
        if "JOB_READY" in (v["execution"].get("stdout") or ""):
            break
        time.sleep(0.1)
    intr = jm.interrupt_job(jid)
    assert intr["interrupt_requested"] is True
    time.sleep(0.4)
    final_v = jm.get_job_view(jid)
    assert final_v["status"] in {"interrupted", "error"}


def test_hybrid_and_multi_account_pool_router():
    local_snap = {
        "available": True,
        "primary": {"name": "RTX 5060", "vram_free_gb": 6.5, "vram_total_gb": 8.0},
    }
    catalog = {
        "T4": {"eligible": True, "vram_gb": 15.0, "rate_standard": 1.07, "supports_high_mem": True},
        "L4": {"eligible": True, "vram_gb": 22.5, "rate_standard": 1.54, "supports_high_mem": False},
        "A100": {"eligible": True, "vram_gb": 40.0, "rate_standard": 5.30, "supports_high_mem": True},
    }
    pool = [
        {"account_id": "main@g.com", "email": "main@g.com", "label": "主号", "balance": 350.0, "assignments_count": 0, "eligible_gpus": ["T4", "L4", "A100"], "expiring_units": 100.0, "expiring_days": 65},
        {"account_id": "exp@g.com", "email": "exp@g.com", "label": "临期号", "balance": 80.0, "assignments_count": 0, "eligible_gpus": ["T4", "L4"], "expiring_units": 45.0, "expiring_days": 6},
    ]

    # 1. Fits local RTX
    r_loc = recommend_compute_target(
        local_gpu=local_snap,
        cloud_catalog=catalog,
        cloud_connected=True,
        balance_cu=350.0,
        preferences=DEFAULT_PREFERENCES,
        accounts_pool=pool,
        estimated_vram_gb=4.0,
        estimated_minutes=10,
    )
    assert r_loc["target"] == "local"
    assert r_loc["estimated_cost_cu"] == 0.0

    # 2. BF16 escalates to L4 AND picks expiring account from pool!
    r_cloud = recommend_compute_target(
        local_gpu=local_snap,
        cloud_catalog=catalog,
        cloud_connected=True,
        balance_cu=350.0,
        preferences=DEFAULT_PREFERENCES,
        accounts_pool=pool,
        estimated_vram_gb=12.0,
        estimated_minutes=15,
        requires_bf16=True,
    )
    assert r_cloud["target"] == "colab"
    assert r_cloud["accelerator"] == "L4"
    assert r_cloud["recommended_account"] == "exp@g.com"
    assert r_cloud["approval_required"] is False

    # 3. A100 triggers server-side budget gate
    allowed, gate = check_budget_gate(
        accelerator="A100",
        high_mem=False,
        estimated_minutes=15,
        confirmed=False,
        cloud_catalog=catalog,
        balance_cu=350.0,
        preferences=DEFAULT_PREFERENCES,
    )
    assert allowed is False
    assert gate["reasons"]


def test_two_stage_watchdog_across_accounts(tmp_path: Path):
    set_data_dir(tmp_path)

    def _cfg(s):
        s["preferences"]["idle_alert_minutes"] = 5
        s["preferences"]["idle_auto_stop_minutes"] = 15

    update_settings(_cfg)
    now = [1000.0]
    active = [
        {"account_id": "acc1", "endpoint": "ep-1", "hardware": "T4"},
        {"account_id": "acc2", "endpoint": "ep-2", "hardware": "L4"},
    ]
    stopped = []

    wd = IdleWatchdog(
        list_active_across_accounts=lambda: list(active),
        stop_endpoint=lambda ep, aid: stopped.append((aid, ep)),
        clock=lambda: now[0],
    )
    wd.mark_active("ep-1", "acc1")
    wd.set_busy("ep-2", True, "acc2")

    # After 7 min: Stage 1 alert fires on ep-1, Stage 2 stop does NOT fire yet
    now[0] += 7 * 60
    sample_assignments = [{"endpoint": "ep-1", "name": "t4-1", "hardware": "T4"}]
    alerts = wd.evaluate_alerts(sample_assignments, balance_cu=15.0, account_id="acc1")
    assert alerts["low_balance"]["active"] is True
    assert len(alerts["idle_runtimes"]) == 1
    assert wd.check_once() == []

    # After 16 min total: Stage 2 auto-stops ep-1, keeps busy ep-2 untouched
    now[0] += 9 * 60
    evs = wd.check_once()
    assert len(evs) == 1
    assert stopped == [("acc1", "ep-1")]
    assert len(load_settings()["watchdog_events"]) == 1


def test_gitignore_sync_and_web_bridge(tmp_path: Path):
    (tmp_path / ".gitignore").write_text("*.ckpt\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("x=1", encoding="utf-8")
    (tmp_path / "weights.ckpt").write_text("skip", encoding="utf-8")
    files, _ = collect_workspace_files(tmp_path, use_gitignore=True)
    assert [f.name for f in files] == [".gitignore", "app.py"]

    bridge = LocalWebBridge(
        html_provider=lambda: "<html><head></head><body>CP</body></html>",
        tool_dispatcher=lambda n, a: {"ok": True, "tool": n},
    )
    try:
        url = bridge.ensure_started()
        base, tok = url.split("/?token=")
        assert requests.get(base + "/", timeout=5).status_code == 403
        assert "__CPILOT_WEB__" in requests.get(url, timeout=5).text
        r = requests.post(base + "/api/tool", headers={"X-CPilot-Token": tok}, json={"name": "get_pilot_status", "arguments": {}}, timeout=5)
        assert r.status_code == 200 and r.json()["tool"] == "get_pilot_status"
    finally:
        bridge.shutdown()


def test_two_dashboard_windows_keep_independent_sessions():
    bridges = [LocalWebBridge(lambda: "<head></head>", lambda n, a: {"ok": True}) for _ in range(2)]
    try:
        with requests.Session() as session:
            urls = [b.ensure_started() for b in bridges]
            for url in urls:
                assert session.get(url, timeout=5).ok
            for url in urls:
                base = url.split("/?")[0]
                assert session.get(base, timeout=5).ok
                assert session.post(base + "/api/tool", headers={"Origin": base},
                                    json={"name": "test"}, timeout=5).ok
    finally:
        for bridge in bridges:
            bridge.shutdown()
