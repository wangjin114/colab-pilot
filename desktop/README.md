# ColabPilot Windows 客户端

从开始菜单搜索 **ColabPilot** 打开独立窗口。首次启动时，工作台会加载本机显卡和账号信息。关闭窗口不会主动释放 Colab 实例。结束计费前，请在工作台确认停机并检查消耗速率。

## 重新构建

在 Windows x64 上，使用 PowerShell 7 和 .NET Framework 4.x 编译器执行以下命令。首次构建会从 NuGet 获取指定版本的 WebView2 SDK，并核对文件哈希及 Microsoft DLL 签名。

```powershell
.\desktop\build.ps1 -OutputDir "$env:LOCALAPPDATA\ColabPilot\build"
```

将输出目录中的 ColabPilot.exe、host.py、三个 DLL、LICENSE.txt 和 NOTICE.txt 放到 ColabPilot 插件目录下的 desktop 文件夹。确保相邻的 server 目录保留已安装的 .venv，并已构建 ui/dist/dashboard.html。运行时使用系统 WebView2，无需启动默认浏览器。

使用 `-Check` 构建无界面的验证版，放在同一目录运行。它检查工作台加载、图标、三个功能页签和地址栏参数清理，成功退出码为 0。它不会创建计费实例。
