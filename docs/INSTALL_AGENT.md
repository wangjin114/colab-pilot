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
