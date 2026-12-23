"""Comprehensive unit tests for colab_client, executor, updates, and server MCP tools."""

from __future__ import annotations

import base64
import inspect
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import nbformat
import pytest

import colab_client
import executor
import server
import settings as settings_mod
import updates
from colab_cli.client import (
    Accelerator,
    ColabRequestError,
    Shape,
    TooManyAssignmentsError,
    Variant,
)
from colab_cli.state import SessionState


@pytest.fixture
def isolated_data_dir(tmp_path: Path):
    prev = settings_mod.get_data_dir()
    settings_mod.set_data_dir(tmp_path)
    server._invalidate_accounts_cache()
    yield tmp_path
    server._invalidate_accounts_cache()
    settings_mod.set_data_dir(prev)


def _fake_session(
    name: str = "t4-demo",
    endpoint: str = "m-s-demo123",
    accelerator: str = "T4",
    shape: str = "STANDARD",
    kernel_id: str | None = "kern-1",
) -> SessionState:
    return SessionState(
        name=name,
        token="tok-xyz",
        url="https://runtime.colab.test",
        endpoint=endpoint,
        token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        variant="GPU" if accelerator != "NONE" else "DEFAULT",
        accelerator=accelerator,
        machine_shape=shape,
        kernel_id=kernel_id,
    )


# ---------------------------------------------------------------------------
# 1. resolve_hardware, build_colab_web_url, format_assignment_error
# ---------------------------------------------------------------------------


def test_resolve_hardware_single_shape_clamping_and_high_mem():
    v, a, s = colab_client.resolve_hardware("cpu", high_mem=True)
    assert (v, a, s) == (Variant.DEFAULT, Accelerator.NONE, Shape.HIGH_RAM)

    v, a, s = colab_client.resolve_hardware("t4", high_mem=True)
    assert (v, a, s) == (Variant.GPU, Accelerator.T4, Shape.HIGH_RAM)

    v, a, s = colab_client.resolve_hardware("a100", high_mem=True)
    assert (v, a, s) == (Variant.GPU, Accelerator.A100, Shape.HIGH_RAM)

    v, a, s = colab_client.resolve_hardware("t4", high_mem=False)
    assert (v, a, s) == (Variant.GPU, Accelerator.T4, Shape.STANDARD)

    # Single-shape accelerators must never request Shape.HIGH_RAM
    for hw in ("l4", "g4", "h100", "v5e1", "v6e1"):
        variant, accel, shape = colab_client.resolve_hardware(hw, high_mem=True)
        assert shape == Shape.STANDARD, f"{hw} must clamp to Shape.STANDARD"
        if hw in ("v5e1", "v6e1"):
            assert variant == Variant.TPU
        else:
            assert variant == Variant.GPU
        assert accel not in colab_client.HIGH_MEM_SUPPORTED_ACCELERATORS

    with pytest.raises(ValueError, match="不支持的机型"):
        colab_client.resolve_hardware("RTX9999")


def test_build_colab_web_url_exact_dbu_and_fragment():
    url = colab_client.build_colab_web_url("m-s-abc987")
    assert url == (
        "https://colab.research.google.com/notebooks/empty.ipynb"
        "?dbu=%2Ftun%2Fm%2Fm-s-abc987"
        "#datalabBackendUrl=https://colab.research.google.com/tun/m/m-s-abc987"
    )

    custom = colab_client.build_colab_web_url("m-s-1", host="https://colab.example.test/")
    assert "?dbu=%2Ftun%2Fm%2Fm-s-1#" in custom
    assert "#datalabBackendUrl=https://colab.example.test/tun/m/m-s-1" in custom


def test_format_assignment_error_translations():
    err_412 = TooManyAssignmentsError("limit reached")
    msg_412 = colab_client.format_assignment_error(err_412, Accelerator.T4)
    assert "412" in msg_412
    assert "上限" in msg_412

    err_429 = RuntimeError("HTTP 429 quota exceeded")
    err_429.status_code = 429  # type: ignore[attr-defined]
    msg_429 = colab_client.format_assignment_error(err_429, Accelerator.L4)
    assert "429" in msg_429
    assert "L4" in msg_429

    err_cap = RuntimeError("No available capacity for requested GPU")
    msg_cap = colab_client.format_assignment_error(err_cap, Accelerator.A100)
    assert "429" in msg_cap and "A100" in msg_cap

    err_403 = RuntimeError("Forbidden")
    err_403.response = SimpleNamespace(status_code=403)  # type: ignore[attr-defined]
    msg_403 = colab_client.format_assignment_error(err_403, Accelerator.H100)
    assert "403" in msg_403
    assert "H100" in msg_403

    err_400 = ColabRequestError("bad request", None, SimpleNamespace(status_code=400))
    msg_400 = colab_client.format_assignment_error(err_400, Accelerator.G4)
    assert "400" in msg_400 and "G4" in msg_400

    msg_generic = colab_client.format_assignment_error(RuntimeError("network timeout"), Accelerator.T4)
    assert "network timeout" in msg_generic


def test_create_runtime_clamps_l4_shape_and_translates_assign_error(
    isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    mgr = colab_client.ColabManager()
    recorded_calls: list[dict] = []

    class FakeClient:
        def assign(self, notebook_hash, *, variant, accelerator, shape):
            recorded_calls.append({"variant": variant, "accelerator": accelerator, "shape": shape})
            raise TooManyAssignmentsError("too many")

    monkeypatch.setattr(mgr, "require_client", lambda account="": (FakeClient(), None, "u@test.com"))

    with pytest.raises(RuntimeError, match="412"):
        mgr.create_runtime(accelerator="L4", high_mem=True, init_kernel=False, probe_specs=False)

    assert len(recorded_calls) == 1
    assert recorded_calls[0]["accelerator"] == Accelerator.L4
    assert recorded_calls[0]["shape"] == Shape.STANDARD


# ---------------------------------------------------------------------------
# 2. Hardware specs probe & estimated_specs attachment
# ---------------------------------------------------------------------------


def test_specs_probe_script_hostname_cwd_and_cuda_fallback_without_torch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Run SPECS_PROBE_SCRIPT in an isolated environment with mocked nvidia-smi and no torch."""
    captured_stdout: list[str] = []

    fake_smi_csv = "NVIDIA L4, 512, 23034, 15, 42, 550.54.15\n"
    fake_smi_header = (
        "+-----------------------------------------------------------------------------------------+\n"
        "| NVIDIA-SMI 550.54.15              Driver Version: 550.54.15      CUDA Version: 12.4     |\n"
        "+-----------------------------------------------------------------------------------------+\n"
    )

    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] == "nvidia-smi":
            if "--query-gpu=" in " ".join(cmd):
                return SimpleNamespace(returncode=0, stdout=fake_smi_csv, stderr="")
            return SimpleNamespace(returncode=0, stdout=fake_smi_header, stderr="")
        return real_run(cmd, *args, **kwargs)

    # Execute the probe script inside a controlled namespace where torch import fails
    # and importlib.metadata.version("torch") raises PackageNotFoundError
    import importlib.metadata as meta_mod
    import shutil

    real_version = meta_mod.version
    real_which = shutil.which
    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) else __builtins__.__import__

    def no_torch_version(pkg: str):
        if pkg == "torch":
            raise meta_mod.PackageNotFoundError("torch")
        return real_version(pkg)

    def no_torch_import(name, *args, **kwargs):
        if name == "torch":
            raise ImportError("No module named 'torch'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(meta_mod, "version", no_torch_version)
    monkeypatch.setattr(shutil, "which", lambda exe: "/usr/bin/nvidia-smi" if exe == "nvidia-smi" else real_which(exe))

    exec_globals = {"__builtins__": {**vars(sys.modules["builtins"]), "__import__": no_torch_import, "print": captured_stdout.append}}
    exec(colab_client.SPECS_PROBE_SCRIPT, exec_globals)

    mgr = colab_client.ColabManager()
    parsed = mgr._parse_specs([{"output_type": "stream", "name": "stdout", "text": "\n".join(captured_stdout)}])
    assert parsed is not None
    assert parsed["hostname"]
    assert parsed["cwd"]
    assert parsed["python"]
    assert parsed["cpu_count"] is not None
    assert parsed["disk_total_gb"] is not None
    assert parsed["disk_used_gb"] is not None
    assert parsed["torch"] is None
    assert parsed["cuda"] == "12.4"
    assert parsed["gpu"] == {
        "name": "NVIDIA L4",
        "vram_used_gb": 0.5,
        "vram_total_gb": 22.49,
        "utilization_pct": 15,
        "temperature_c": 42,
        "driver": "550.54.15",
    }
    assert "probed_at" in parsed


def test_collect_cloud_and_accounts_attaches_estimated_specs(
    isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    settings_mod.update_settings(
        lambda s: (
            settings_mod.ensure_account_entry(s, "pro@example.com", email="pro@example.com", label="主力"),
            s.__setitem__("active_account", "pro@example.com"),
        )
    )
    fake_creds = SimpleNamespace(token="t")
    monkeypatch.setattr(server, "load_credentials_for_account", lambda account="": (fake_creds, None, "pro@example.com"))
    monkeypatch.setattr(server, "create_colab_client", lambda creds: (SimpleNamespace(), SimpleNamespace()))
    monkeypatch.setattr(server, "get_user_email", lambda creds: "pro@example.com")
    monkeypatch.setattr(
        server,
        "fetch_raw_ccu_info",
        lambda sess, timeout=10.0: {
            "currentBalance": 120.0,
            "consumptionRateHourly": 1.54,
            "eligibleGpus": ["T4", "L4", "A100"],
            "ineligibleGpus": ["H100"],
            "eligibleTpus": [],
        },
    )
    monkeypatch.setattr(
        server.colab_manager,
        "list_assignments_data",
        lambda client, aid: [
            {
                "name": "l4-abc",
                "endpoint": "m-s-abc",
                "hardware": "L4",
                "variant": "GPU",
                "shape": "Standard",
                "web_url": colab_client.build_colab_web_url("m-s-abc"),
                "specs": None,
            }
        ],
    )

    cloud, _, _ = server.collect_cloud_and_accounts()
    assert cloud["authenticated"] is True
    assert len(cloud["assignments"]) == 1
    item = cloud["assignments"][0]
    assert "estimated_specs" in item
    assert set(item["estimated_specs"].keys()) == {"vram", "ram_standard", "ram_high_mem"}
    assert item["estimated_specs"]["vram"]
    assert item["estimated_specs"]["ram_standard"]
    assert item["estimated_specs"]["ram_high_mem"] is None
    assert item["rate_hourly"] is not None


# ---------------------------------------------------------------------------
# 3. Output truncation & # @title notebook execution
# ---------------------------------------------------------------------------


def test_output_truncation_stdout_stderr_display_and_shell(monkeypatch: pytest.MonkeyPatch):
    short, flag = executor.truncate_text("abc", limit=10)
    assert (short, flag) == ("abc", False)

    big = "H" * 15000 + "T" * 15000
    capped, flag = executor.truncate_text(big, limit=24000)
    assert flag is True
    assert capped.startswith("H" * 100)
    assert capped.endswith("T" * 100)
    assert "6000" in capped

    raw_outputs = [
        {"output_type": "stream", "name": "stdout", "text": "A" * 30000},
        {"output_type": "stream", "name": "stderr", "text": "E" * 26000},
        {"output_type": "execute_result", "data": {"text/plain": "D" * 25000}},
    ]
    parsed = executor.extract_kernel_outputs(raw_outputs, include_image_preview=False)
    assert parsed["truncated"] is True
    assert len(parsed["stdout"]) < 24500
    assert len(parsed["stderr"]) < 24500
    assert len(parsed["display"]) < 24500

    # run_shell must parse JSON before capping oversized shell stdout
    mgr = colab_client.ColabManager()
    ex = executor.CloudExecutor(mgr)
    sess = _fake_session()
    monkeypatch.setattr(mgr, "resolve_or_create_session", lambda **kw: (sess, False, "u@test.com"))
    huge_payload = json.dumps({"rc": 0, "out": "X" * 30000, "err": "Y" * 25000})
    monkeypatch.setattr(
        ex,
        "_execute_on_session",
        lambda *a, **kw: [{"output_type": "stream", "name": "stdout", "text": "__CPILOT_SH__" + huge_payload + "\n"}],
    )
    sh_res = ex.run_shell(command="cat huge.log")
    assert sh_res["ok"] is True
    assert sh_res["exit_code"] == 0
    assert sh_res["truncated"] is True
    assert "omitted" in sh_res["stdout"]
    assert "omitted" in sh_res["stderr"]


def test_run_notebook_extracts_at_title_and_auto_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    nb = nbformat.v4.new_notebook(
        cells=[
            nbformat.v4.new_markdown_cell("# Header"),
            nbformat.v4.new_code_cell("# @title 1. Load Dataset\nprint('loaded')"),
            nbformat.v4.new_code_cell("  # @title 2. Train Model\nprint('trained')"),
            nbformat.v4.new_code_cell("print('untitled cell')"),
        ]
    )
    nb_in = tmp_path / "demo.ipynb"
    nb_out = tmp_path / "demo_out.ipynb"
    nbformat.write(nb, str(nb_in))

    mgr = colab_client.ColabManager()
    ex = executor.CloudExecutor(mgr)
    sess = _fake_session(endpoint="m-s-nb1", accelerator="L4")
    stopped: list[str] = []

    monkeypatch.setattr(mgr, "resolve_or_create_session", lambda **kw: (sess, True, "u@test.com"))
    monkeypatch.setattr(mgr, "stop_runtime", lambda ep, account="": stopped.append(ep))

    def fake_exec(s, aid, src, timeout=300.0):
        if "loaded" in src:
            return [{"output_type": "stream", "name": "stdout", "text": "loaded\n"}]
        if "trained" in src:
            return [{"output_type": "stream", "name": "stdout", "text": "trained\n"}]
        return [{"output_type": "stream", "name": "stdout", "text": "untitled\n"}]

    monkeypatch.setattr(ex, "_execute_on_session", fake_exec)

    res = ex.run_notebook(
        notebook_path=str(nb_in),
        output_path=str(nb_out),
        in_place=False,
        auto_stop=True,
    )
    assert res["ok"] is True
    assert res["executed_cells"] == 3
    assert res["auto_stopped"] is True
    assert stopped == ["m-s-nb1"]
    assert [c["title"] for c in res["cells"]] == ["1. Load Dataset", "2. Train Model", ""]
    assert [c["cell_index"] for c in res["cells"]] == [1, 2, 3]
    assert nb_out.exists()
    written_nb = nbformat.read(str(nb_out), as_version=4)
    assert written_nb.cells[1].execution_count == 1
    assert written_nb.cells[1].outputs[0]["text"] == "loaded\n"


def test_run_notebook_stop_on_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    nb = nbformat.v4.new_notebook(
        cells=[
            nbformat.v4.new_code_cell("# @title Step 1\n1 / 0"),
            nbformat.v4.new_code_cell("# @title Step 2\nprint('never')"),
        ]
    )
    nb_path = tmp_path / "fail.ipynb"
    nbformat.write(nb, str(nb_path))

    mgr = colab_client.ColabManager()
    ex = executor.CloudExecutor(mgr)
    sess = _fake_session()
    monkeypatch.setattr(mgr, "resolve_or_create_session", lambda **kw: (sess, False, "u@test.com"))
    monkeypatch.setattr(
        ex,
        "_execute_on_session",
        lambda *a, **kw: [
            {"output_type": "error", "ename": "ZeroDivisionError", "evalue": "division by zero", "traceback": ["ZeroDivisionError"]}
        ],
    )

    res = ex.run_notebook(notebook_path=str(nb_path), stop_on_error=True)
    assert res["ok"] is False
    assert res["executed_cells"] == 1
    assert res["failed_cell"] == 0
    assert res["cells"][0]["title"] == "Step 1"
    assert res["cells"][0]["error"] == "division by zero"


# ---------------------------------------------------------------------------
# 4. MCP tool schemas, progress reporting, settings, billing day & budget gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_tools_async_and_no_ctx_schema_leak():
    tools = await server.mcp.list_tools()
    assert len(tools) == 24
    for tool in tools:
        props = (tool.input_schema or {}).get("properties") or {}
        assert "ctx" not in props, f"Tool {tool.name} leaked ctx into schema"
        fn = getattr(server, tool.name)
        assert inspect.iscoroutinefunction(fn), f"Tool {tool.name} must be async"


@pytest.mark.asyncio
async def test_report_progress_helper_and_non_throwing():
    calls: list[tuple] = []

    class GoodCtx:
        async def report_progress(self, progress, total=None, message=None):
            calls.append((progress, total, message))

    class BrokenCtx:
        async def report_progress(self, progress, total=None, message=None):
            raise RuntimeError("transport closed")

    await server._report_progress(None, 0.5, 1.0, "ignored")
    await server._report_progress(GoodCtx(), 0.25, 1.0, "working")  # type: ignore[arg-type]
    await server._report_progress(BrokenCtx(), 0.5, 1.0, "must not raise")  # type: ignore[arg-type]
    assert calls == [(0.25, 1.0, "working")]


@pytest.mark.asyncio
async def test_app_update_settings_validation_and_persistence(
    isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        server,
        "collect_snapshot",
        lambda **kw: {
            "ok": True,
            "preferences": settings_mod.collect_preferences(),
        },
    )

    bad_poll = await server.app_update_settings(poll_interval_seconds=7)
    assert bad_poll.is_error is True

    bad_day = await server.app_update_settings(billing_day=40)
    assert bad_day.is_error is True

    bad_url = await server.app_update_settings(pricing_url="http://insecure.example/rates.json")
    assert bad_url.is_error is True

    bad_grant = await server.app_update_settings(monthly_grant_units=0)
    assert bad_grant.is_error is True

    bad_acc = await server.app_update_settings(default_accelerator="RTX4090")
    assert bad_acc.is_error is True

    ok = await server.app_update_settings(
        poll_interval_seconds=30,
        default_accelerator="l4",
        billing_day=15,
        monthly_grant_units=300,
        local_vram_margin_gb=1.5,
        max_local_minutes=20,
        auto_approve_max_minutes=25,
        auto_approve_max_cu=2.5,
        idle_alert_minutes=12,
        idle_auto_stop_minutes=30,
        low_balance_threshold=25.0,
        console_history_limit=10,
        auto_check_updates=False,
        pricing_url="https://mirror.example/pricing.json",
        dismiss_update_version="v1.2.0",
    )
    assert not ok.is_error
    saved = settings_mod.load_settings()
    prefs = settings_mod.collect_preferences(saved)
    assert prefs["poll_interval_seconds"] == 30
    assert prefs["default_accelerator"] == "L4"
    assert prefs["local_vram_margin_gb"] == 1.5
    assert prefs["max_local_minutes"] == 20
    assert prefs["auto_approve_max_minutes"] == 25
    assert prefs["auto_approve_max_cu"] == 2.5
    assert prefs["idle_alert_minutes"] == 12
    assert prefs["idle_auto_stop_minutes"] == 30
    assert prefs["low_balance_threshold"] == 25.0
    assert prefs["console_history_limit"] == 10
    assert prefs["auto_check_updates"] is False
    assert prefs["pricing_url"] == "https://mirror.example/pricing.json"
    assert saved["dismissed_update_version"] == "1.2.0"

    # Clear history and observed rates
    settings_mod.append_console_history({"code": "print(1)", "ok": True})
    settings_mod.update_settings(lambda s: s.__setitem__("observed_rates", {"T4:Standard": {"rate": 1.07}}))
    cleared = await server.app_update_settings(clear_history=True, clear_observed_rates=True)
    assert not cleared.is_error
    after = settings_mod.load_settings()
    assert after["console_history"] == []
    assert after["observed_rates"] == {}


@pytest.mark.asyncio
async def test_set_billing_day_mcp_tool(isolated_data_dir: Path):
    settings_mod.update_settings(
        lambda s: (
            settings_mod.ensure_account_entry(s, "me@example.com", email="me@example.com"),
            s.__setitem__("active_account", "me@example.com"),
        )
    )

    bad = await server.set_billing_day(day_of_month=99)
    assert bad.is_error is True

    ok = await server.set_billing_day(day_of_month=18, monthly_grant_units=200)
    assert not ok.is_error
    assert ok.structured_content["renewal"]["billing_day"] == 18
    assert ok.structured_content["renewal"]["monthly_grant_units"] == 200

    cleared = await server.set_billing_day(day_of_month=0)
    assert not cleared.is_error
    assert cleared.structured_content["renewal"]["billing_day"] is None


@pytest.mark.asyncio
async def test_create_colab_runtime_budget_gate_and_progress(
    isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    fake_cloud = {
        "authenticated": True,
        "account_id": "pro@example.com",
        "usage": {"balance": 100.0, "burn_rate_hourly": 0.0, "assignments_count": 0},
        "assignments": [],
        "catalog": {
            "T4": {"rate_standard": 1.07, "supports_high_mem": True, "rate_high_mem": 1.27},
            "A100": {"rate_standard": 5.30, "supports_high_mem": True, "rate_high_mem": 6.50},
        },
    }
    monkeypatch.setattr(server, "collect_cloud_and_accounts", lambda account="": (fake_cloud, {}, None))

    created_calls: list[str] = []

    def fake_create(**kw):
        created_calls.append(kw["accelerator"])
        return _fake_session(name="a100-1", endpoint="m-s-a100", accelerator="A100")

    monkeypatch.setattr(server.colab_manager, "create_runtime", fake_create)
    monkeypatch.setattr(
        server.colab_manager,
        "get_web_url",
        lambda name, account="": {"web_url": colab_client.build_colab_web_url("m-s-a100")},
    )
    monkeypatch.setattr(server.colab_manager, "get_cached_specs", lambda ep, aid: {"cuda": "12.4"})

    progress_events: list[float] = []

    class FakeCtx:
        async def report_progress(self, progress, total=None, message=None):
            progress_events.append(progress)

    # Unconfirmed A100 must be blocked by budget gate without allocating a VM
    blocked = await server.create_colab_runtime(accelerator="A100", confirmed=False, ctx=FakeCtx())  # type: ignore[arg-type]
    assert not blocked.is_error
    assert blocked.structured_content["requires_confirmation"] is True
    assert created_calls == []
    assert progress_events == [0.1, 1.0]

    # Confirmed A100 proceeds and creates VM
    progress_events.clear()
    allowed = await server.create_colab_runtime(accelerator="A100", confirmed=True, ctx=FakeCtx())  # type: ignore[arg-type]
    assert not allowed.is_error
    assert allowed.structured_content["ok"] is True
    assert allowed.structured_content["session"] == "a100-1"
    assert created_calls == ["A100"]
    assert progress_events == [0.1, 1.0]


@pytest.mark.asyncio
async def test_run_pilot_code_and_notebook_budget_gate_with_progress(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake_cloud = {
        "authenticated": True,
        "account_id": "pro@example.com",
        "usage": {"balance": 100.0, "burn_rate_hourly": 0.0, "assignments_count": 0},
        "assignments": [],
        "catalog": {
            "A100": {"eligible": True, "vram_gb": 40.0, "rate_standard": 5.30, "supports_high_mem": True},
        },
    }
    monkeypatch.setattr(server, "collect_cloud_and_accounts", lambda *a, **kw: (fake_cloud, {}, None))

    progress_events: list[float] = []

    class FakeCtx:
        async def report_progress(self, progress, total=None, message=None):
            progress_events.append(progress)

    # Unconfirmed A100 code execution blocked by budget gate
    blocked_code = await server.run_pilot_code(
        code="print(1)",
        target="colab",
        accelerator="A100",
        confirmed=False,
        ctx=FakeCtx(),  # type: ignore[arg-type]
    )
    assert not blocked_code.is_error
    assert blocked_code.structured_content["requires_confirmation"] is True
    assert progress_events == [0.1, 1.0]

    # Unconfirmed A100 notebook execution blocked by budget gate
    nb_path = tmp_path / "gate.ipynb"
    nbformat.write(nbformat.v4.new_notebook(cells=[nbformat.v4.new_code_cell("print(1)")]), str(nb_path))
    progress_events.clear()
    blocked_nb = await server.run_pilot_notebook(
        notebook_path=str(nb_path),
        accelerator="A100",
        confirmed=False,
        ctx=FakeCtx(),  # type: ignore[arg-type]
    )
    assert not blocked_nb.is_error
    assert blocked_nb.structured_content["requires_confirmation"] is True
    assert progress_events == [0.1, 1.0]


@pytest.mark.asyncio
async def test_install_packages_and_upload_file_progress_and_direct_calls(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        server.cloud_executor,
        "install_packages",
        lambda **kw: {"ok": True, "session": "t4-1", "elapsed_seconds": 1.2, "stdout": "ok"},
    )
    monkeypatch.setattr(
        server.cloud_sync,
        "upload_file",
        lambda **kw: {"ok": True, "uploaded_files": 2, "size_bytes": 128, "remote_path": "/content/app", "session": "t4-1"},
    )

    events: list[tuple] = []

    class FakeCtx:
        async def report_progress(self, progress, total=None, message=None):
            events.append((progress, message))

    # Direct Python call without ctx (as in tests / _dispatch_web_tool)
    r1 = await server.install_colab_packages(packages=["rich"])
    assert not r1.is_error and r1.structured_content["ok"] is True

    # Call with ctx records start & completion progress
    f_path = tmp_path / "script.py"
    f_path.write_text("print('hi')", encoding="utf-8")
    r2 = await server.colab_upload_file(local_path=str(f_path), ctx=FakeCtx())  # type: ignore[arg-type]
    assert not r2.is_error and r2.structured_content["uploaded_files"] == 2
    assert len(events) == 2 and events[0][0] == 0.1 and events[1][0] == 1.0


# ---------------------------------------------------------------------------
# 5. Native OS update notification on startup
# ---------------------------------------------------------------------------


def test_os_update_notification_skip_and_dispatch(
    isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    # Skipped cleanly when COLAB_PILOT_NO_OS_NOTIFY=1
    monkeypatch.setenv("COLAB_PILOT_NO_OS_NOTIFY", "1")
    spawned: list[list[str]] = []
    monkeypatch.setattr(updates.subprocess, "Popen", lambda cmd, **kw: spawned.append(cmd))
    assert updates.send_os_update_notification("1.0.0", "1.1.0") is False
    updates.check_and_notify_on_startup()
    assert spawned == []

    # When not suppressed, dispatches non-blocking OS notification via Popen
    monkeypatch.delenv("COLAB_PILOT_NO_OS_NOTIFY", raising=False)
    monkeypatch.setattr(updates.platform, "system", lambda: "Windows")
    assert updates.send_os_update_notification("1.0.0", "1.1.0") is True
    assert len(spawned) == 1
    assert spawned[0][0] == "powershell"
