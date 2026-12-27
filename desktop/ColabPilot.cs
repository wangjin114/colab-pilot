using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.WinForms;
using Microsoft.Web.WebView2.Core;

[assembly: AssemblyTitle("ColabPilot")]
[assembly: AssemblyProduct("ColabPilot")]
[assembly: AssemblyVersion("1.4.0.0")]

sealed partial class Pilot : Form
{
    readonly WebView2 web = new WebView2();
    readonly Process host = new Process();
    readonly Label status = new Label {
        Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter,
        Text = "ColabPilot   正在连接本机工作台…", ForeColor = Color.WhiteSmoke
    };
#if !CHECK
    readonly NotifyIcon tray = new NotifyIcon();
    readonly ContextMenuStrip trayMenu = new ContextMenuStrip();
    bool trayHintShown;
    bool exiting;
#endif
    RegisteredWaitHandle wakeHandle;
    bool started;
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool ShowWindowAsync(IntPtr hwnd, int cmd);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();

    [STAThread]
    static int Main()
    {
        var exeName = Path.GetFileName(Application.ExecutablePath);
        bool first;
        using (var mutex = new Mutex(true, @"Local\ColabPilot." + exeName, out first))
        using (var wake = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\ColabPilot.Wake." + exeName))
        {
            if (!first)
            {
                wake.Set();
                var self = Process.GetCurrentProcess();
                foreach (var other in Process.GetProcessesByName(self.ProcessName))
                {
                    if (other.Id == self.Id || other.SessionId != self.SessionId) continue;
                    var hwnd = other.MainWindowHandle;
                    if (hwnd == IntPtr.Zero) continue;
                    if (IsIconic(hwnd)) ShowWindowAsync(hwnd, 9);
                    SetForegroundWindow(hwnd);
                    break;
                }
                return 0;
            }
            SetProcessDPIAware();
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (var window = new Pilot(wake)) Application.Run(window);
            return Environment.ExitCode;
        }
    }

    Pilot(EventWaitHandle wake)
    {
        Text = "ColabPilot · 云算领航";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor = Color.FromArgb(12, 13, 17);
        StartPosition = FormStartPosition.CenterScreen;
        var area = Screen.FromPoint(Cursor.Position).WorkingArea;
        Size = new Size(Math.Min(area.Width, 1210), Math.Min(area.Height, 900));
        MinimumSize = new Size(400, 460);
        web.Dock = DockStyle.Fill;
        web.DefaultBackgroundColor = BackColor;
        Controls.Add(web);
        Controls.Add(status);
        status.BringToFront();
        wakeHandle = ThreadPool.RegisterWaitForSingleObject(
            wake,
            delegate {
                if (IsHandleCreated && !IsDisposed) BeginInvoke((Action)RestoreWindow);
            },
            null,
            -1,
            false
        );
#if !CHECK
        trayMenu.Items.Add("打开 ColabPilot 工作台", null, delegate { RestoreWindow(); });
        trayMenu.Items.Add(new ToolStripSeparator());
        trayMenu.Items.Add("退出 ColabPilot", null, delegate { RequestExit(); });
        tray.Icon = Icon;
        tray.Text = "ColabPilot · 云算领航";
        tray.ContextMenuStrip = trayMenu;
        tray.Visible = true;
        tray.DoubleClick += delegate { RestoreWindow(); };
        FormClosing += OnWindowClosing;
#endif
        Shown += LoadPanel;
        FormClosed += delegate {
            if (wakeHandle != null) wakeHandle.Unregister(null);
#if !CHECK
            tray.Visible = false;
            tray.Dispose();
            trayMenu.Dispose();
#endif
            try { if (started && !host.HasExited) host.StandardInput.Close(); } catch { }
            host.Dispose();
        };
#if CHECK
        Opacity = 0;
        ShowInTaskbar = false;
        Environment.ExitCode = 9;
#endif
    }

    void RestoreWindow()
    {
        if (IsDisposed) return;
        ShowInTaskbar = true;
        Show();
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        Activate();
        SetForegroundWindow(Handle);
    }

#if !CHECK
    void OnWindowClosing(object sender, FormClosingEventArgs e)
    {
        if (!exiting && e.CloseReason == CloseReason.UserClosing && started && !host.HasExited && Environment.ExitCode == 0)
        {
            e.Cancel = true;
            Hide();
            if (!trayHintShown)
            {
                trayHintShown = true;
                tray.ShowBalloonTip(
                    3500,
                    "ColabPilot 已转入系统托盘",
                    "后台闲置看门狗与运行中任务继续保持守护。双击托盘图标或桌面快捷方式可重新打开窗口。",
                    ToolTipIcon.Info
                );
            }
        }
    }

    async void RequestExit()
    {
        if (exiting || IsDisposed) return;
        bool hasActiveWork = true;
        try
        {
            if (web.CoreWebView2 != null)
            {
                var probe = web.CoreWebView2.ExecuteScriptAsync(
                    "Boolean(!window.__CPILOT_GUARD_STATE__ || window.__CPILOT_GUARD_STATE__.uncertain || " +
                    "!(Date.now() - window.__CPILOT_GUARD_STATE__.checkedAt < 90000) || " +
                    "(window.__CPILOT_GUARD_STATE__.activeVms > 0 || " +
                    "window.__CPILOT_GUARD_STATE__.burnRate > 0 || " +
                    "window.__CPILOT_GUARD_STATE__.jobRunning))"
                );
                if (await Task.WhenAny(probe, Task.Delay(800)) == probe && (await probe) == "false")
                {
                    hasActiveWork = false;
                }
            }
        }
        catch { }

        if (hasActiveWork)
        {
            RestoreWindow();
            var choice = MessageBox.Show(
                this,
                "仍有活跃任务、云端计费，或最近未能确认全部账号的状态。\n\n" +
                "退出后，已启用的闲置守卫最多保留 4 小时。断网或授权失效时可能无法停机。外部实例请手动释放。\n\n" +
                "确定要退出 ColabPilot 窗口吗？",
                Text,
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Warning,
                MessageBoxDefaultButton.Button2
            );
            if (choice != DialogResult.Yes) return;
        }
        exiting = true;
        Close();
    }
#endif

    async void LoadPanel(object sender, EventArgs ev)
    {
        try
        {
            var dir = Application.StartupPath;
            var server = Path.GetFullPath(Path.Combine(dir, @"..\server"));
            host.StartInfo = new ProcessStartInfo {
                FileName = File.Exists(Path.Combine(dir, @"runtime\python.exe"))
                    ? Path.Combine(dir, @"runtime\python.exe")
                    : Path.Combine(server, @".venv\Scripts\python.exe"),
                Arguments = "-I -X utf8 -u \"" + Path.Combine(dir, "host.py") + "\"",
                WorkingDirectory = server, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true
            };
#if CHECK
            var testData = Path.Combine(Path.GetTempPath(), "CP-Check-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(testData);
            File.WriteAllText(Path.Combine(testData, "settings.json"),
                @"{""legacy_account_migrated"":true,""preferences"":{""auto_check_updates"":false,""poll_interval_seconds"":0}}");
            host.StartInfo.EnvironmentVariables["COLAB_PILOT_DATA_DIR"] = testData;
            host.StartInfo.EnvironmentVariables["COLAB_PILOT_PRICING_URL"] = "off";
#endif
            started = host.Start();
            var line = host.StandardOutput.ReadLineAsync();
            if (await Task.WhenAny(line, Task.Delay(30000)) != line) throw new TimeoutException();
            if (IsDisposed) return;
            Uri url;
            if (!Uri.TryCreate(await line, UriKind.Absolute, out url) ||
                url.Scheme != "http" || url.Host != "127.0.0.1" || url.AbsolutePath != "/" ||
                url.UserInfo != "" || !url.Query.StartsWith("?token=")) throw new InvalidDataException();
            var origin = url.GetLeftPart(UriPartial.Authority);
            var profile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                      "ColabPilot", "WebView");
#if CHECK
            profile = Path.Combine(testData, "WebView");
#endif
            web.CreationProperties = new CoreWebView2CreationProperties {
                UserDataFolder = profile, IsInPrivateModeEnabled = true
            };
            await web.EnsureCoreWebView2Async();
            if (IsDisposed) return;
            var core = web.CoreWebView2;
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.IsWebMessageEnabled = false;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.IsPasswordAutosaveEnabled = false;
            core.NavigationStarting += (s,e) => {
                Uri next;
                e.Cancel = !Uri.TryCreate(e.Uri, UriKind.Absolute, out next) ||
                    next.GetLeftPart(UriPartial.Authority) != origin || next.AbsolutePath != "/";
            };
            core.NewWindowRequested += (s,e) => {
                e.Handled = true;
                Uri next;
                if (Uri.TryCreate(e.Uri, UriKind.Absolute, out next) && next.Scheme == "https" &&
                    (e.IsUserInitiated || next.Host == "accounts.google.com" || next.Host == "colab.research.google.com"))
                {
                    try { Process.Start(new ProcessStartInfo(next.AbsoluteUri) {UseShellExecute = true}); }
                    catch { MessageBox.Show(this, "无法打开默认浏览器。", Text); }
                }
            };
            core.NavigationCompleted += (s,e) => {
                if (e.IsSuccess) status.Hide();
                else Fail();
            };
            host.Exited += delegate {
                if (IsHandleCreated && !IsDisposed) BeginInvoke((Action)Fail);
            };
            host.EnableRaisingEvents = true;
            core.Navigate(url.AbsoluteUri);
#if CHECK
            await VerifyWindow();
#endif
        }
        catch { if (!IsDisposed) Fail(); }
    }

    void Fail()
    {
        status.Text = "工作台连接失败。请检查 ColabPilot 本地服务和 WebView2 后重新打开。";
        status.Show();
        status.BringToFront();
        Environment.ExitCode = 1;
#if CHECK
        Close();
#endif
    }
}
