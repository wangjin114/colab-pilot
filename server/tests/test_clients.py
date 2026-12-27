"""CLI compatibility tests with no live accounts or model requests."""
import json
from pathlib import Path
import os
import subprocess
import sys

import pytest
import connect
import server


@pytest.mark.asyncio
async def test_cli_status_excludes_private_dashboard_state(monkeypatch):
    monkeypatch.setattr(server, "CLI_CLIENT", "codex")
    monkeypatch.setattr(server, "collect_snapshot", lambda *a: {
        "version": "test", "ok": True, "cloud": {"account_id": "selected"},
        "console_history": [{"code": "private"}], "active_console_job": {"stdout": "private"},
        "preferences": {"pricing_url": "private"}, "client_setup": {"codex": "private"},
    })
    result = await server.get_pilot_status()
    assert result.structured_content["cloud"]["account_id"] == "selected"
    assert "private" not in str(result)


@pytest.mark.asyncio
async def test_cli_dashboard_keeps_handoff_local(monkeypatch):
    monkeypatch.setattr(server, "CLI_CLIENT", "claude")
    monkeypatch.setattr(server.web_bridge, "open_in_browser",
                        lambda enabled: {"url": "http://127.0.0.1/?token=secret", "opened": enabled})
    assert "secret" not in str(await server.open_web_dashboard())
    assert "secret" not in str(await server.open_web_dashboard(False))


@pytest.mark.asyncio
async def test_cli_enforces_stop_guard(monkeypatch):
    monkeypatch.setattr(server, "CLI_CLIENT", "codex")
    checks = []
    def stop(name, account, **kwargs):
        checks.append(kwargs["guarded"])
        return {}
    monkeypatch.setattr(server.colab_manager, "stop_runtime", stop)
    monkeypatch.setattr(server, "collect_cloud_and_accounts", lambda *a: ({}, {}, None))
    await server.stop_colab_runtime("endpoint", "account")
    assert checks == [True]


@pytest.mark.parametrize("client", connect.CLIENTS)
def test_actual_stdio_discovery_and_local_run(client, tmp_path):
    data = tmp_path / "隔离 配置"
    data.mkdir()
    (data / "settings.json").write_text(json.dumps({
        "legacy_account_migrated": True, "preferences": {"auto_check_updates": False}
    }), encoding="utf8")
    env = dict(os.environ, COLAB_PILOT_DATA_DIR=str(data), COLAB_PILOT_NO_OS_NOTIFY="1",
               COLAB_PILOT_PRICING_URL="off")
    proc = subprocess.Popen(
        [sys.executable, "-I", "-X", "utf8", str(connect.HERE / "server.py"), "--client", client],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        cwd=tmp_path, env=env, text=True, encoding="utf8",
    )
    import threading
    timer = threading.Timer(45, proc.kill)
    timer.start()

    def request(method, params, seq=None):
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if seq is not None:
            msg["id"] = seq
        print(json.dumps(msg), file=proc.stdin, flush=True)
        if seq is not None:
            for line in proc.stdout:
                reply = json.loads(line)
                if reply.get("id") == seq:
                    return reply["result"]
            pytest.fail("MCP connection lost")

    try:
        request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                               "clientInfo": {"name": "offline-check", "version": "1"}}, 1)
        request("notifications/initialized", {})
        tools = request("tools/list", {}, 2)["tools"]
        assert len(tools) == 20
        assert not any(t["name"].startswith("app_") for t in tools)
        result = request("tools/call", {"name": "run_pilot_code", "arguments": {
            "target": "local", "auto_create": False, "code": "print(6 * 7)",
            "python_bin": sys.executable, "requires_cuda": False,
        }}, 3)
        assert result["structuredContent"]["stdout"].strip() == "42"
        assert result["structuredContent"]["target"] == "local"
    finally:
        proc.stdin.close()
        proc.stdout.close()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        finally:
            timer.cancel()


@pytest.mark.parametrize("client", connect.CLIENTS)
def test_register_scoped_once_and_preserve_different_entry(client, monkeypatch):
    monkeypatch.setattr(connect.shutil, "which", lambda *a, **kw: "test-cli")
    calls = []
    record = {}
    def run(exe, *args):
        calls.append(args)
        i = args.index("--")
        record.update(command=args[i+1], args=list(args[i+2:]))
    monkeypatch.setattr(connect, "_run", run)
    monkeypatch.setattr(connect, "_existing", lambda *a: record or None)
    connect.install(client)
    assert "无需修改" in connect.install(client)
    assert len(calls) == 1
    assert ("user" in calls[0]) == (client == "claude")
    assert record["args"][-2:] == ["--client", client]
    assert Path(record["args"][-3]).is_absolute()
    record["command"] = "other"
    with pytest.raises(RuntimeError, match="已保留"):
        connect.install(client)
    assert len(calls) == 1


def test_disabled_codex_is_not_replaced(monkeypatch):
    monkeypatch.setattr(connect, "_run", lambda *a: '[{"name":"colab-pilot","enabled":false}]')
    assert connect._existing("codex", "codex") == {}


def test_setup_quotes_paths_and_blocks_multiline(monkeypatch):
    monkeypatch.setattr(connect, "HERE", Path("two words") / "O'Brien & Co")
    cmd = connect.setup_commands()["claude"]
    if os.name == "nt":
        assert "O''Brien & Co" in cmd
    else:
        import shlex
        assert shlex.split(cmd)[4] == str(connect.HERE / "connect.py")
    monkeypatch.setattr(connect, "HERE", Path("a\nb"))
    assert not connect.setup_commands()
