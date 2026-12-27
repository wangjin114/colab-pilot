---
name: colab-pilot
description: 本机 RTX + Google Colab 多账号混合算力领航与直连执行工作台（免 VS Code）。用于评估并自动路由本地/云端 GPU、在本地或 Colab 执行 Python/Shell/Jupyter Notebook、按 gitignore 同步项目、上传下载文件、安装依赖、管理多账号与 90 天过期额度、以及打开 ColabPilot 可视化工作台。
---

# ColabPilot · 云算领航

直接使用 `colab-pilot` MCP 工具完成所有本地与云端 GPU 计算调度与执行，无需 VS Code 或手动建机。

## 核心工作流

1. **混合感知与智能选卡**：调用 `recommend_compute` 或 `get_pilot_status(all_accounts=True)` 同时获取本机 RTX 空闲显存与所有已连接 Colab 账号的余额、90 天最快过期额度、可用机型与活跃实例。
2. **遵守成本闸门**：
   - 满足本机空闲显存与时长上限：优先 `run_pilot_code(target="local", ...)` 或 `run_pilot_notebook(target="local", ...)`（0 CU，自动探测项目 `.venv` 并维持常驻有状态内核，需要彻底释放本机显存时调用 `restart_local_kernel`）。
   - 超出本机需上云：`T4 / L4` 短时任务简述原因与预估消耗后直接执行；`A100 / G4 / H100 / TPU` 或超长任务必须先征得用户确认，再传 `confirmed=True`。
3. **增量同步、关机前拉回产物与即时关机**：
   - 传单文件、文件夹或整个代码仓库使用 `colab_upload_file(..., use_gitignore=True, incremental=True)`（大文件分块流式传输，目录按哈希增量同步）。
   - 一次性任务在 `run_pilot_code` / `run_pilot_shell` / `run_pilot_notebook` 中传 `auto_stop=True`，并通过 `pull_artifacts=["/content/outputs/*.pt"]` 与 `local_artifact_dir` 在自动销毁 VM 前先把产物拉回本机。
   - 多步任务完成后先用 `colab_download_file` 拉回产物，再指定具体账号与 endpoint 调用 `stop_colab_runtime` 并核验消耗速率归零（`0.00 CU/hr`）。
4. **打开可视化工作台**：
   - Antigravity 桌面端调用 `open_colab_pilot`。
   - Claude Code、Codex、T3 Code 或浏览器环境调用 `open_web_dashboard`。
