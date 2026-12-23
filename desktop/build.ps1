param([Parameter(Mandatory)][string]$OutputDir, [switch]$Check)
$ErrorActionPreference = 'Stop'
$compiler = Join-Path $env:windir 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$sdk = '1.0.4402.50'
$hash = 'CE932A5FC2E49A050839434EEC3D31F8FF0B7CB8E2FFCC79CB541B256F4B1F2B'
$icon = Join-Path $PSScriptRoot '..\assets\ColabPilot.ico'
$OutputDir = (New-Item -ItemType Directory -Path $OutputDir -Force).FullName
$package = Join-Path $OutputDir 'sdk.zip'
if (!(Test-Path -LiteralPath $package)) {
    Invoke-WebRequest "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$sdk/microsoft.web.webview2.$sdk.nupkg" -OutFile $package
}
if ((Get-FileHash -LiteralPath $package).Hash -ne $hash) { throw 'WebView2 SDK hash mismatch' }
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::OpenRead($package)
try {
    foreach ($entry in 'lib/net462/Microsoft.Web.WebView2.Core.dll','lib/net462/Microsoft.Web.WebView2.WinForms.dll','build/native/x64/WebView2Loader.dll','LICENSE.txt','NOTICE.txt') {
        $path = Join-Path $OutputDir (Split-Path $entry -Leaf)
        [IO.Compression.ZipFileExtensions]::ExtractToFile($zip.GetEntry($entry), $path, $true)
        if ($path.EndsWith('.dll')) {
            $signature = Get-AuthenticodeSignature -LiteralPath $path
            if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notlike 'CN=Microsoft Corporation,*') {
                throw "Unexpected WebView2 signature: $entry"
            }
        }
    }
} finally { $zip.Dispose() }
$name = if ($Check) { 'ColabPilot.Check.exe' } else { 'ColabPilot.exe' }
$sources = @((Join-Path $PSScriptRoot 'ColabPilot.cs'))
if ($Check) { $sources = @('/define:CHECK',(Join-Path $PSScriptRoot 'Check.cs')) + $sources }
& $compiler /nologo /target:winexe /codepage:65001 /platform:x64 /optimize+ "/win32icon:$icon" "/out:$OutputDir\$name" /r:System.Windows.Forms.dll /r:System.Drawing.dll "/r:$OutputDir\Microsoft.Web.WebView2.Core.dll" "/r:$OutputDir\Microsoft.Web.WebView2.WinForms.dll" @sources
if ($LASTEXITCODE) { throw 'Desktop compile failed' }
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'host.py') -Destination $OutputDir
