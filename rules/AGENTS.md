# ColabPilot 混合算力直连与成本守卫规则

1. **免 VS Code 混合直连**：涉及 GPU/CUDA 计算或 Google Colab 任务时，直接使用 `colab-pilot` 工具（`recommend_compute`、`get_pilot_status`、`run_pilot_code`、`run_pilot_shell`、`run_pilot_notebook`、`colab_upload_file`、`colab_download_file`、`install_colab_packages`、`create_colab_runtime`、`stop_colab_runtime`），无需 VS Code 或手动建机。
2. **先探测再选卡**：分配云端 GPU 前先调用 `recommend_compute` 或 `get_pilot_status`。本机空闲显存与时长满足要求时优先走 `target="local"`（0 CU）；上云时优先使用 T4 / L4，若绑定多账号优先消耗快过期批次。
3. **高价卡与长任务强制确认**：对于 `A100`、`G4`、`H100`、TPU 或预计超过自动放行阈值的任务，未经用户明确同意严禁自行传入 `confirmed=True`。
4. **先保存产物再停机**：一次性任务若需回传权重或图表，传入 `pull_artifacts` 与 `local_artifact_dir` 在 `auto_stop=True` 销毁前自动拉回；多步任务关机前务必先用 `colab_download_file` 拉回本地或写入 Google Drive。
5. **任务结束立即关机并核验零消耗**：一次性云端任务传 `auto_stop=True`；多步任务结束后主动调用 `stop_colab_runtime` 并确认消耗速率归零（`0.00 CU/hr`）；本机常驻内核用完需释放显存时可调用 `restart_local_kernel`。
