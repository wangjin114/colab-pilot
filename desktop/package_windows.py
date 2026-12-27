"""Build a self-contained per-user Windows desktop installer from locked wheels."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
VERSION = json.loads((ROOT / "plugin.json").read_text("utf-8"))["version"]
BASE = Path(sys.base_prefix)
CSC = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"


def run(*cmd, cwd=ROOT):
    subprocess.run(cmd, cwd=cwd, check=True)


def add_tree(archive, src, dest, skip=()):
    for folder, dirs, files in os.walk(src):
        base = Path(folder)
        dirs[:] = sorted(d for d in dirs if d != "__pycache__" and not (base == src and d in skip))
        for name in sorted(files):
            path = base / name
            if name == ".lock" or path.is_symlink() or path.suffix in (".pyc", ".pyo", ".log"):
                continue
            archive.write(path, dest / path.relative_to(src))


def build(output, work):
    output.mkdir(exist_ok=True, parents=True)
    native = output / "native"
    for check in ([], ["-Check"]):
        run("pwsh", "-NoProfile", "-File", "desktop/build.ps1", "-OutputDir", native, *check)
    run("node", "build.mjs", cwd=ROOT / "ui")
    requirements = work / "requirements.txt"
    wheels = work / "wheels"
    run("uv", "export", "--locked", "--no-dev", "--no-emit-project", "--no-header", "--quiet",
        "--output-file", requirements, cwd=ROOT / "server")
    run("uv", "pip", "install", "--quiet", "--no-deps", "--only-binary", ":all:",
        "--python", sys.executable, "--target", wheels, "--link-mode", "copy",
        "--require-hashes", "-r", requirements, cwd=ROOT / "server")
    payload = work / "payload.zip"
    runtime = Path("desktop/runtime")
    with ZipFile(payload, "w", compression=ZIP_DEFLATED, compresslevel=5) as z:
        for rel in ("plugin.json", "LICENSE", "assets/pricing_catalog.json", "ui/dist/dashboard.html"):
            z.write(ROOT / rel, rel)
        for module in ("auth", "colab_client", "connect", "console_jobs", "executor", "local_gpu", "pricing",
                       "renewal", "router", "server", "settings", "sync", "updates", "watchdog", "web_bridge"):
            rel = f"server/{module}.py"
            z.write(ROOT / rel, rel)
        for name in ("ColabPilot.exe", "host.py", "Microsoft.Web.WebView2.Core.dll",
                     "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll", "LICENSE.txt", "NOTICE.txt"):
            z.write(native / name, "desktop/" + name)
        for name in ("python.exe", "python3.dll", "python313.dll", "vcruntime140.dll",
                     "vcruntime140_1.dll", "LICENSE.txt"):
            z.write(BASE / name, runtime / name)
        add_tree(z, BASE / "Lib", runtime / "Lib", ("site-packages", "test", "ensurepip", "idlelib"))
        add_tree(z, BASE / "DLLs", runtime / "DLLs")
        add_tree(z, BASE / "tcl", runtime / "tcl")
        # Skip console entry points with absolute builder paths. Preserve wheel licenses and .pth files.
        add_tree(z, wheels, runtime / "Lib/site-packages", ("bin", "Scripts"))
        z.write(requirements, "desktop/requirements.txt")
    digest = hashlib.sha256(payload.read_bytes()).hexdigest()
    constants = work / "BuildInfo.cs"
    constants.write_text('static class BuildInfo { public const string Version = "' + VERSION +
                         '", Digest = "' + digest + '"; }', encoding="utf-8")
    target = output / f"ColabPilot-{VERSION}-win-x64-Setup.exe"
    run(CSC, "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001", "/optimize+",
        "/r:System.IO.Compression.dll", "/r:System.Windows.Forms.dll", "/r:Microsoft.CSharp.dll",
        f"/win32icon:{ROOT / 'assets/ColabPilot.ico'}", f"/resource:{payload},payload", f"/out:{target}",
        ROOT / "desktop/Setup.cs", constants)
    checksum = hashlib.sha256(target.read_bytes()).hexdigest()
    target.with_suffix(".exe.sha256").write_text(f"{checksum}  {target.name}\n", encoding="ascii")
    print(target, checksum)


if __name__ == "__main__":
    if sys.version_info[:2] != (3, 13) or sys.maxsize <= 2**32:
        raise SystemExit("Use uv-managed Windows x64 Python 3.13.")
    with TemporaryDirectory(prefix="cp-build-") as temp:
        build(Path(sys.argv[1]).resolve(), Path(temp))
