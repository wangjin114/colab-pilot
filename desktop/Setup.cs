using System;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyVersion(BuildInfo.Version + ".0")]
[assembly: AssemblyTitle("ColabPilot Setup")]

static class Setup
{
    const string Title = "ColabPilot " + BuildInfo.Version;

    static void Extract(string stage)
    {
        using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload"))
        using (var sha = SHA256.Create())
        {
            string hash = BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "");
            if (!hash.Equals(BuildInfo.Digest, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("安装包校验失败，请重新获取。");
            stream.Position = 0;
            string prefix = Path.GetFullPath(stage) + Path.DirectorySeparatorChar;
            using (var zip = new ZipArchive(stream, ZipArchiveMode.Read))
            foreach (var entry in zip.Entries)
            {
                if (Path.IsPathRooted(entry.FullName) || entry.FullName.Contains(":"))
                    throw new InvalidDataException();
                string path = Path.GetFullPath(Path.Combine(stage, entry.FullName));
                if (!path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException();
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                using (var file = new FileStream(path, FileMode.CreateNew, FileAccess.Write))
                using (var source = entry.Open())
                {
                    source.CopyTo(file);
                    if (file.Length != entry.Length) throw new InvalidDataException();
                }
            }
        }
    }

    // A newly extracted file can still be held open briefly on Windows.
    static void MoveVersion(string source, string target)
    {
        for (int attempt = 0; ; ++attempt)
        {
            try { Directory.Move(source, target); return; }
            catch (UnauthorizedAccessException)
            {
                if (attempt >= 25 || !Directory.Exists(source) || Directory.Exists(target)) throw;
            }
            catch (IOException ex)
            {
                int error = ex.HResult & 0xffff;
                // Framework Directory.Move may surface access denied as IOException.
                if (attempt >= 25 || (error != 5 && error != 32 && error != 33) ||
                    !Directory.Exists(source) || Directory.Exists(target) || File.Exists(target)) throw;
            }
            Thread.Sleep(Math.Min(1000, 100 * (attempt + 1)));
        }
    }

    static void Install(string root, string menu)
    {
        string dest = Path.Combine(root, BuildInfo.Version);
        string link = Path.Combine(menu, Title + ".lnk");
        if (Directory.Exists(dest) || File.Exists(link))
            throw new IOException("此版本或同名快捷方式已存在，已保留原文件。");
        Directory.CreateDirectory(root);
        Directory.CreateDirectory(menu);
        string key = Guid.NewGuid().ToString("N").Substring(0, 16);
        string stage = Path.Combine(root, ".tmp-" + key);
        string pending = Path.Combine(menu, ".cp-" + key + ".lnk");
        if (Directory.Exists(stage) || File.Exists(pending)) throw new IOException();
        Directory.CreateDirectory(stage);
        try
        {
            Extract(stage);
            MoveVersion(stage, dest);
            try
            {
                dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
                dynamic shortcut = shell.CreateShortcut(pending);
                shortcut.TargetPath = Path.Combine(dest, @"desktop\ColabPilot.exe");
                shortcut.WorkingDirectory = Path.Combine(dest, "desktop");
                shortcut.Save();
                File.Move(pending, link);
            }
            catch
            {
                MoveVersion(dest, stage);
                throw;
            }
        }
        finally
        {
            if (File.Exists(pending)) File.Delete(pending);
            if (Directory.Exists(stage)) Directory.Delete(stage, true);
        }
    }

    [STAThread]
    static int Main(string[] args)
    {
        bool verify = args.Length == 1 && args[0] == "/verify";
        string root = verify ? Path.Combine(Path.GetTempPath(), "cpv-" + Guid.NewGuid().ToString("N").Substring(0, 16))
            : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"Programs\ColabPilot");
        string menu = verify ? root : Environment.GetFolderPath(Environment.SpecialFolder.Programs);
        if (verify && Directory.Exists(root)) return 1;
        if (args.Length > 0 && !verify) return 2;
        if (!verify && MessageBox.Show("安装到当前用户目录并添加开始菜单快捷方式？\n" + root +
            "\n保留已有插件、旧版本和账号数据。需要系统 WebView2 运行时。", Title,
            MessageBoxButtons.OKCancel, MessageBoxIcon.Information) != DialogResult.OK) return 2;
        try
        {
            bool first;
            using (var guard = new Mutex(true, @"Local\ColabPilot.Setup", out first))
            {
                if (!first) throw new IOException("另一个安装程序正在运行。");
                Install(root, menu);
                if (verify) File.WriteAllText(Path.Combine(root, "verified.txt"), BuildInfo.Digest);
            }
            if (!verify) MessageBox.Show("已安装。请从开始菜单打开 " + Title +
                "。如果旧版仍在托盘中，请先确认任务状态并退出旧版。", Title);
            return 0;
        }
        catch (Exception ex)
        {
            if (!verify) MessageBox.Show(ex.Message, Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            else if (Directory.Exists(root)) File.WriteAllText(Path.Combine(root, "failure.txt"), ex.Message);
            return 1;
        }
    }
}
