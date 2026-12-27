# ColabPilot Windows 客户端

从开始菜单搜索 **ColabPilot** 打开独立窗口。首次启动时，工作台会加载本机显卡和账号信息。关闭窗口不会主动释放 Colab 实例。结束计费前，请在工作台确认停机并检查消耗速率。

## Windows x64 独立版

双击 `ColabPilot-1.4.0-win-x64-Setup.exe`，确认后安装到 `%LOCALAPPDATA%\Programs\ColabPilot\1.4.0`，开始菜单新增 **ColabPilot 1.4.0**。无需管理员权限或预装 Python，请保留系统 WebView2 运行时。独立版和插件版共享用户数据、系统凭据和桌面单实例锁。切换版本前请确认没有需要保留的运行中任务，从托盘退出旧窗口。

- 安装器先校验内嵌压缩包，解压到临时目录，再移入独立版本目录。安装时遇到已有同名版本或快捷方式会停止。安装器未做代码签名，文件校验需要可信来源提供的哈希值。
- 回退时退出当前桌面版，从原有快捷方式打开旧版本。卸载时确认后台任务已结束，移除对应版本目录和同名开始菜单快捷方式即可。请保留账号数据目录和插件目录。
- 关闭窗口会收起到托盘。从托盘退出后，已启用的闲置守卫在任务结束后最多再保留 4 小时。网络或授权异常会影响停机，外部实例需手动释放。请在「算力中心」扫描全部账号，确认计费情况。

## 接入 Claude Code 或 Codex

从「设置 → AI 客户端接入」复制命令，在 PowerShell 运行后新开客户端会话。命令使用此版本内置的 Python，需预先安装对应 CLI 并加入 PATH。注册的服务路径包含版本号，切换独立版前请按[迁移步骤](../docs/INSTALL_AGENT.md)核对旧配置。

## 构建独立安装包

在仓库根目录使用 PowerShell 7、Node.js、uv 管理的 Windows x64 CPython 3.13 和系统 .NET Framework 编译器。构建会按锁文件校验 Python 依赖，打包前重新生成前端和桌面程序。

```powershell
npm ci --prefix ui
uv run --no-project --managed-python --python 3.13 desktop/package_windows.py desktop/build
Get-FileHash .\desktop\build\ColabPilot-1.4.0-win-x64-Setup.exe -Algorithm SHA256
```

安装器带 `/verify` 参数运行时只向新建的临时目录解包并创建测试快捷方式，成功返回 0。可把 `native\ColabPilot.Check.exe` 复制到解包后的 `1.4.0\desktop` 目录进行窗口自检。

## 仅构建插件桌面壳

在 Windows x64 上，使用 PowerShell 7 和 .NET Framework 4.x 编译器执行以下命令。首次构建会从 NuGet 获取指定版本的 WebView2 SDK，并核对文件哈希及 Microsoft DLL 签名。

```powershell
.\desktop\build.ps1 -OutputDir "$env:LOCALAPPDATA\ColabPilot\build"
```

将输出目录中的 ColabPilot.exe、host.py、三个 DLL、LICENSE.txt 和 NOTICE.txt 放到 ColabPilot 插件目录下的 desktop 文件夹。确保相邻的 server 目录保留已安装的 .venv，并已构建 ui/dist/dashboard.html。运行时使用系统 WebView2，无需启动默认浏览器。

使用 `-Check` 构建无界面的验证版，放在同一目录运行。自检使用独立临时数据目录，关闭旧账号迁移与自动更新，检查工作台加载、图标、四个页签、算力中心切换和地址栏参数清理。成功退出码为 0，不会创建计费实例。
