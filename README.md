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
  <img src="https://img.shields.io/badge/python-3.10%2B-38bdf8?style=flat-square" alt="Python" />
  <img src="https://img.shields.io/badge/MCP-Antigravity%20%7C%20T3%20Code-fb923c?style=flat-square" alt="MCP" />
</p>

</div>

<p align="center">
  <img src="docs/preview-dark.png" alt="ColabPilot Dark Workbench" width="96%" />
</p>

---

## 核心特性

| 模块 | 能力亮点 |
| :--- | :--- |
| **本机 + 云端混合选卡** | 同屏实时监控本机 NVIDIA 显卡负载、显存、温度、功耗及本地 `.venv` / PyTorch 环境，结合多账号云端可用机型与余额联合求解，按显存或模型参数量与精度在 `LOCAL_GPU (0 CU)` 与云端 `T4 / L4 / A100 / G4 / TPU` 间智能路由，支持 429 容量满时跨账号或同档次优卡自动容错 |
| **多账号并发租卡与隔离** | 在系统凭据管理器中独立保存多个 Google 账号（无缝迁移已有 `google-colab-cli` 登录态），支持自定义备注、跨账号并发建机与一键切换；优先消耗 30 天内快过期额度；非当前账号有实例计费时顶部自动弹出防烧钱红条并支持一键停机 |
| **自然月发放与 90 天 FIFO 过期** | 自动检测算力到账（`+≥50 CU`）或手动设定发放日与月额度，按 Google Colab 官方 90 天 FIFO 滚动过期规则展示最近到期批次明细 |
| **跨进程防烧钱看门狗与预算闸门** | 跨多会话共享实例活跃锁与进程存活校验，自动停机前复查远端 Jupyter 内核状态，杜绝误杀正在运行的任务；高费率机型与超限时长走统一预算确认闸门 |
| **双端常驻流式控制台与无损中断** | 本机维持常驻有状态 Python 内核（保留变量与已加载模型），云端支持死内核自动重连自愈；双端支持流式输出、`!shell` / `%%bash` 魔法、Matplotlib 图表内联预览、运行中无损中断以及逐 Cell 运行 `.ipynb` |
| **大文件分块与哈希增量同步** | 大文件按 4 MB 分块流式上传与拉取，项目目录按 SHA-256 清单增量同步并默认遵循 `.gitignore`；支持一次性任务自动关机前通过 `pull_artifacts` 先把远程权重或通配符产物拉回本机 |
| **桌面软件 + MCP 双形态运行** | 支持编译为带独立图标的 Windows WebView2 桌面软件，也支持以 MCP 插件方式接入 Antigravity 侧边栏与 T3 Code 本地浏览器桥接（HttpOnly Cookie + Origin 防护） |

> **计费与安全提示**：关闭浏览器或桌面窗口不会自动释放云端实例，结束任务前请在工作台点击「停机」并确认消耗速率归零；若指定 `pull_artifacts` 但未匹配到文件或下载失败，系统会取消自动关机以防产物丢失，请及时重试并手动停机。

---

## 快速安装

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
├── server/          # Python MCP 后端、多账号鉴权、看门狗、流式内核与 39 项单元测试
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
npm install
npm run build

# 运行完整后端测试套件 (39 项回归测试)
cd ../server
uv sync --extra dev
uv run pytest -v -W error
```

---

## 免责声明与开源协议

本项目基于 Google 官方 `google-colab-cli` OAuth 客户端协议与开源生态构建，与 Google LLC 无隶属或官方背书关系。请遵守 Google Colab 服务条款与各账号合理配额规范。

本项目采用 [MIT License](LICENSE) 开源。
