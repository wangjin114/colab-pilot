"""Register this installation with a local CLI. No client config file is rewritten here."""
import argparse
from importlib.util import find_spec
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

NAME = "colab-pilot"
CLIENTS = ("claude", "codex")
HERE = Path(__file__).resolve().parent


def setup_commands() -> dict[str, str]:
    """Return pasteable commands, without invoking the clients from the dashboard."""
    prefix = [sys.executable, "-I", "-X", "utf8", str(HERE / "connect.py")]
    if any(any(c in arg for c in "\r\n") for arg in prefix):
        return {}
    if os.name == "nt":
        # PowerShell also recognizes typographic quotes as delimiters.
        if any(any(c in arg for c in "‘’‚‛") for arg in prefix):
            return {}
        command = "& " + " ".join("'" + arg.replace("'", "''") + "'" for arg in prefix)
    else:
        command = shlex.join(prefix)
    return {client: f"{command} {client}" for client in CLIENTS}


def _run(exe: str, *args: str) -> str:
    proc = subprocess.run(
        [exe, "mcp", *args], cwd=HERE, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=30, shell=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode:
        # CLI diagnostics and list results can include other servers' credentials.
        raise RuntimeError("客户端未确认注册。请检查 CLI 版本、同名配置和配置文件权限。")
    return proc.stdout


def _existing(client: str, exe: str) -> dict | None:
    if client == "codex":
        rows = json.loads(_run(exe, "list", "--json"))
        if not isinstance(rows, list):
            raise ValueError("无法识别 Codex 配置")
        for row in rows:
            if row["name"] == NAME:
                if not row.get("enabled", True):
                    return {}
                return row.get("transport") or {}
        return None
    # Claude's CLI refuses duplicates. Read only the user entry to recognize a repeat.
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    path = Path(override).expanduser() / ".claude.json" if override else Path.home() / ".claude.json"
    if not path.exists():
        return None
    return json.loads(path.read_text("utf-8-sig")).get("mcpServers", {}).get(NAME)


def install(client: str) -> str:
    if client not in CLIENTS:
        raise ValueError("Unsupported client")
    # Never select a command from the current project or invoke a cmd.exe shim.
    search = os.pathsep.join(p for p in os.get_exec_path()
                             if os.path.isabs(p) and Path(p).resolve() != Path.cwd())
    binary = client + (".exe" if os.name == "nt" else "")
    exe = shutil.which(binary, path=search) if search else None
    if not exe:
        raise RuntimeError(f"未找到 {client} CLI，请安装并加入 PATH。")
    script = HERE / "server.py"
    if not script.is_file() or not (HERE.parent / "ui/dist/dashboard.html").is_file():
        raise RuntimeError("ColabPilot 安装不完整。")
    if not all(find_spec(module) for module in ("mcp", "colab_cli", "psutil", "nbformat")):
        raise RuntimeError("请使用本安装包的 Python 或先在 server 目录运行 uv sync --locked。")
    args = ["-I", "-X", "utf8", str(script), "--client", client]
    current = _existing(client, exe)
    if current is not None:
        if (current.get("command") == sys.executable and current.get("args") == args
                and current.get("type", "stdio") == "stdio"):
            return "已注册，无需修改"
        raise RuntimeError("同名服务配置不同或已禁用，已保留。请先用 mcp get colab-pilot 核对。")
    options = ["--scope", "user", "--transport", "stdio"] if client == "claude" else []
    _run(exe, "add", *options, NAME, "--", sys.executable, *args)
    saved = _existing(client, exe) or {}
    if saved.get("command") != sys.executable or saved.get("args") != args:
        raise RuntimeError("注册结果未能核实。请先用 mcp get colab-pilot 检查，勿重复添加。")
    return "已注册，请在新会话中使用"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="按用户注册 ColabPilot MCP 服务")
    parser.add_argument("client", choices=CLIENTS)
    client = parser.parse_args().client
    try:
        print(f"{client} · {NAME} · {install(client)}")
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")
    except (OSError, ValueError, AttributeError, KeyError, TypeError, subprocess.TimeoutExpired):
        parser.exit(1, "配置读取失败或客户端超时。请用 mcp get colab-pilot 核对现状。\n")
