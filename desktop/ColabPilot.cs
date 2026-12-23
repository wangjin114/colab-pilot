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
[assembly: AssemblyVersion("1.1.0.0")]

sealed partial class Pilot : Form
{
    readonly WebView2 web = new WebView2();
    readonly Process host = new Process();
    readonly Label status = new Label {
        Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter,
        Text = "ColabPilot   正在连接本机工作台…", ForeColor = Color.WhiteSmoke
    };
    bool started;
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool ShowWindowAsync(IntPtr hwnd, int cmd);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();

    [STAThread]
    static int Main()
    {
        bool first;
        using (var mutex = new Mutex(true, @"Local\ColabPilot." + Path.GetFileName(Application.ExecutablePath), out first))
        {
            if (!first)
            {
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
            using (var window = new Pilot()) Application.Run(window);
            return Environment.ExitCode;
        }
    }

    Pilot()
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
        Shown += LoadPanel;
        FormClosed += delegate {
            if (started) host.StandardInput.Close();
            host.Dispose();
        };
#if CHECK
        Opacity = 0;
        ShowInTaskbar = false;
        Environment.ExitCode = 9;
#endif
    }

    async void LoadPanel(object sender, EventArgs ev)
    {
        try
        {
            var dir = Application.StartupPath;
            var server = Path.GetFullPath(Path.Combine(dir, @"..\server"));
            host.StartInfo = new ProcessStartInfo {
                FileName = Path.Combine(server, @".venv\Scripts\python.exe"),
                Arguments = "-I -X utf8 -u \"" + Path.Combine(dir, "host.py") + "\"",
                WorkingDirectory = server, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true
            };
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
