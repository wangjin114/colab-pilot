<div align="center">

<img src="assets/logo.svg" alt="ColabPilot Logo" width="88" height="88" />

<h1>ColabPilot · 云算领航</h1>

<p>
  <strong>本机 NVIDIA GPU + Google Colab 多账号混合算力领航台与桌面客户端</strong><br />
  <sub>免 VS Code · 多账号并发租卡 · 90 天 FIFO 过期追踪 · 跨进程防烧钱看门狗 · 双端常驻流式控制台 · Windows 独立软件</sub>
</p>

<p>
  <a href="https://github.com/wangjin114/colab-pilot/releases"><img src="https://img.shields.io/github/v/release/wangjin114/colab-pilot?color=ffab27&style=flat-square" alt="Release" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e?style=flat-square" alt="License" /></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-38bdf8?style=flat-square" alt="Python" />
  <img src="https://img.shields.io/badge/MCP-Claude%20Code%20%7C%20Codex%20%7C%20Antigravity%20%7C%20T3%20Code-fb923c?style=flat-square" alt="MCP" />
</p>

</div>

<p align="center">
  <img src="docs/preview-dark.png" alt="ColabPilot Dark Workbench" width="96%" />
</p>

---

## 核心特性

| 模块 | 能力亮点 |
| :--- | :--- |
| **本机 + 云端混合选卡** | 同屏实时监控本机 NVIDIA 显卡负载、显存、温度、功耗及本地 `.venv` / PyTorch 环境，结合多账号云端可用机型与余额联合求解，按显存或模型参数量与精度在 `LOCAL_GPU (0 CU)` 与云端 `T4 / L4 / A100 / G4 / TPU` 间智能路由，遇到 429 容量不足时只在选定账号内重试 |
| **多账号算力中心** | 同屏查看账号余额、消耗速率、预计可用时长与实例。按「活跃」或「需关注」筛选，按账号和实例逐台确认停机。凭据保存在本机系统凭据管理器中 |
| **自然月发放与 90 天 FIFO 过期** | 自动检测算力到账（`+≥50 CU`）或手动设定发放日与月额度，按 Google Colab 官方 90 天 FIFO 滚动过期规则展示最近到期批次明细 |
| **跨进程防烧钱看门狗与预算闸门** | 跨多会话共享实例活跃锁与进程存活校验，闲置守卫只处理托管实例，无法确认内核空闲时暂缓停机。高费率机型和超限时长需确认 |
| **双端常驻流式控制台与无损中断** | 本机维持常驻有状态 Python 内核（保留变量与已加载模型），云端支持死内核自动重连自愈；双端支持流式输出、`!shell` / `%%bash` 魔法、Matplotlib 图表内联预览、运行中无损中断以及逐 Cell 运行 `.ipynb` |
| **大文件分块与哈希增量同步** | 大文件按 4 MB 分块流式上传与拉取，项目目录按 SHA-256 清单增量同步并默认遵循 `.gitignore`；支持一次性任务自动关机前通过 `pull_artifacts` 先把远程权重或通配符产物拉回本机 |
| **桌面软件 + MCP 双形态运行** | 支持编译为带独立图标的 Windows WebView2 桌面软件，支持 Claude Code 和 Codex 的用户级 MCP 服务，也支持以 MCP 插件方式接入 Antigravity 侧边栏与 T3 Code 本地浏览器桥接（HttpOnly Cookie + Origin 防护） |

> **计费与安全提示**：关闭浏览器或桌面窗口不会自动释放云端实例，结束任务前请在工作台点击「停机」并确认消耗速率归零；若指定 `pull_artifacts` 但未匹配到文件或下载失败，系统会取消自动关机以防产物丢失，请及时重试并手动停机。

---

## 使用算力中心

打开「算力中心」，点「管理账号」添加或切换 Google 账号。其他账号的查询结果最多缓存 45 秒，点「扫描全部」可以立即重新查询。各账号额度独立，预计可用时长按该账号余额除以当前消耗速率计算，未计入未来调价、额度到期或补发。

「需关注」列出余额触及预警线、7 天内有额度到期或数据不完整的账号。用量和实例列表分别查询。标有「部分」的合计仅包含已确认的数值，账号断连时仍可能计费。停机前请核对账号和实例，只有确认可以中断任务时才选择强制释放。

## 控制台队列与训练进度

在「控制台」选择执行目标，按 Ctrl+Enter 运行第一段代码。运行期间编辑下一段，点击「追加到当前会话」。每个服务的控制台一次执行一个任务，最多 12 步，每步单独计时和超时。可移除尚未开始的步骤，展开已完成步骤查看文本输出尾部（最多 4096 字符）。控制台按步骤写入执行历史。

- 云端追加只复用原账号和实例，不另开机器。开启「跑完自动关机」的云端任务不能追加。未开启时请留意持续计费，结束后核对实例状态并按需停机。
- 失败、中断或检测到内核变更时终止后续步骤。短暂断线会重试查询，不会重发代码。待执行代码仅保存在当前服务的内存中。重启服务后只能恢复已记录的代码与输出，不能恢复训练权重或自动继续训练。
- 输出如 `Epoch 2/10 loss=0.35 acc=91% lr=1e-4` 时，面板会显示进度和最近 100 个指标值的走势。支持 `val_loss`、`val_accuracy` 等字段，百分数转为小数。曲线按当前步骤可见日志的记录顺序独立缩放，不代表实际时间间隔。

## 快速安装

### Windows x64 独立安装包

已有 `ColabPilot-1.4.0-win-x64-Setup.exe` 时，可校验随附的 SHA-256 文件后双击安装，再从开始菜单打开 **ColabPilot 1.4.0**。内置后端 Python 运行环境，使用系统 WebView2。本地训练所需的 PyTorch、CUDA 和项目依赖需在自己的 Python 环境中配置。构建、卸载和回退见 [桌面版说明](desktop/README.md)。

### 接入 Claude Code 和 Codex

打开工作台 **设置 → AI 客户端接入**，复制对应命令并在本机终端运行。新会话中输入「用 ColabPilot 查看显卡，不创建实例」。也可以从源码仓库根目录运行以下命令，每个客户端只需执行对应的一行。

```sh
uv --directory server run --locked python -I -X utf8 connect.py claude
uv --directory server run --locked python -I -X utf8 connect.py codex
```

请先安装对应 CLI，并保留注册时的安装目录。两个客户端通过本机标准输入输出使用 20 个工具，包括选卡、执行、文件同步和实例管理。授权和设置请在工作台操作。注册对当前用户的各项目生效，请仅在可信项目中按需批准工具操作。[验证、更新和移除](docs/INSTALL_AGENT.md)

### 1. 作为 Antigravity / T3 Code MCP 插件安装

**Windows (PowerShell)**

```powershell
git clone https://github.com/wangjin114/colab-pilot.git "$HOME\.gemini\config\plugins\colab-pilot"
uv --directory "$HOME\.gemini\config\plugins\colab-pilot\server" sync
```

**macOS / Linux**

```bash
git clone https://github.com/wangjin114/colab-pilot.git ~/.gemini/config/plugins/colab-pilot
uv --directory ~/.gemini/config/plugins/colab-pilot/server sync
```

安装完成后重启客户端即可使用全部 24 个 MCP 工具，或在对话框中直接调用：
- Antigravity 侧边栏面板：`open_colab_pilot`
- T3 Code / 浏览器工作台：`open_web_dashboard`

### 2. 直接启动独立网页工作台

```bash
uv --directory server run python server.py --dashboard
```

### 3. 编译 Windows 独立桌面软件（ColabPilot.exe）

无需安装 Visual Studio，在 Windows x64 下使用系统自带 `.NET Framework 4.x` 编译器与 WebView2 即可打包为带多尺寸应用图标的原生窗口程序：

```powershell
.\desktop\build.ps1 -OutputDir "$HOME\.gemini\config\plugins\colab-pilot\desktop"
```

更多说明见 [desktop/README.md](desktop/README.md) 与 [docs/INSTALL_AGENT.md](docs/INSTALL_AGENT.md)。

---

## 目录结构

```text
colab-pilot/
├── assets/          # 品牌矢量图标、Windows 多尺寸 ICO 与内置费率表
├── desktop/         # Windows WebView2 独立桌面壳源码与构建脚本
├── docs/            # 预览图与 Agent 自动安装说明
├── rules/           # Agent 算力调度与成本守卫规则
├── server/          # Python MCP 后端、多账号鉴权、看门狗、流式内核与回归测试
├── skills/          # Agent 路由技能定义
├── ui/              # TypeScript + esbuild 单文件前端工作台（深浅双主题）
├── mcp_config.json  # MCP 服务启动配置
└── plugin.json      # 插件清单与自动更新元信息
```

---

## 二次开发与测试

```powershell
# 构建单文件前端工作台 (ui/dist/dashboard.html)
cd ui
npm ci
npm run build
node test-fleet.mjs

# 运行完整后端测试套件
cd ../server
uv sync --locked --extra dev
uv run --locked --extra dev pytest -v -W error
```

---

## 免责声明与开源协议

本项目基于 Google 官方 `google-colab-cli` OAuth 客户端协议与开源生态构建，与 Google LLC 无隶属或官方背书关系。请遵守 Google Colab 服务条款与各账号合理配额规范。

本项目采用 [MIT License](LICENSE) 开源。
