# ColabPilot Agent 自动安装指南

## 目标路径

- Windows (PowerShell): `"$HOME\.gemini\config\plugins\colab-pilot"`
- macOS / Linux: `~/.gemini/config/plugins/colab-pilot`

## 安装与校验步骤

1. 同步文件到上述 `colab-pilot` 目录（排除 `.git`、`.venv`、`node_modules`、`__pycache__`、`.pytest_cache`）。
2. 预热 Python 环境：
   ```powershell
   uv --directory "$HOME\.gemini\config\plugins\colab-pilot\server" sync
   ```
3. 离线冒烟校验：
   ```powershell
   uv --directory "$HOME\.gemini\config\plugins\colab-pilot\server" run python -c "import json, pathlib, server; r=pathlib.Path(server.PLUGIN_ROOT); m=json.loads((r/'plugin.json').read_text(encoding='utf-8')); assert m['name']=='colab-pilot' and (r/'ui/dist/dashboard.html').exists(); print('OK', m['version'])"
   ```

## Claude Code 和 Codex

在目标 CLI 使用的系统和配置环境中执行安装。Windows 原生 CLI 使用 PowerShell，WSL 内的 CLI 使用 WSL 中的源码和终端。请先安装所选客户端，Windows 需要 PATH 中的 `claude.exe` 或 `codex.exe`。独立桌面版请用「设置 → AI 客户端接入」生成命令。源码版从仓库根目录按需选择一行。

```sh
uv --directory server run --locked python -I -X utf8 connect.py claude
uv --directory server run --locked python -I -X utf8 connect.py codex
```

安装助手通过客户端自带的 `mcp add` 注册 `colab-pilot`，不更改模型供应商、不复制 Google 密钥、不修改项目的信任设置。注册为用户级服务，使用绝对路径和原有 ColabPilot 数据目录。不同客户端共享已登录账号和云端计费状态，本机 Python 内核按服务进程独立。客户端工具审批仍然生效。

### 验证与用法

- 在可信项目里运行 `claude mcp get colab-pilot`。如果显示 `Not checked`，先核对目录是否可信。可在 Claude Code 新会话中用 `/mcp` 检查连接。
- 运行 `codex mcp get colab-pilot` 核对命令和路径。新开 Codex 会话，在 `/mcp` 中查看工具。
- 试用「用 ColabPilot 在本机运行 print(6*7)，禁止创建云端实例」。应返回 42。需要登录 Google 账号时，请让客户端调用 `open_web_dashboard` 并在本机浏览器完成授权。
- 两端各提供 20 个 MCP 工具。面板专用的 4 个操作仅在工作台使用。CLI 状态查询不附带控制台历史、当前代码和设置。停机请提供 `account` 和具体的 `endpoint_or_name`（使用 endpoint），不支持批量停机。客户端等待超时时先核对任务状态，不要重复提交。

### 迁移或移除

相同启动配置可重复注册。同名配置指向其他位置时，请用上述 `mcp get` 核对路径。保留旧目录直到确认没有进行中的任务。确认要断开时仅移除选定客户端的服务，迁移时再从新版本重新注册。移除注册不会停止云端实例。

```sh
claude mcp remove --scope user colab-pilot
codex mcp remove colab-pilot
```

客户端文档见 [Claude Code MCP](https://code.claude.com/docs/en/mcp) 和 [Codex MCP](https://developers.openai.com/codex/mcp/)。
