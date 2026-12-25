param([switch]$BuildOnly)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$data = if ($env:AGP_HOME) { $env:AGP_HOME } else { Join-Path $env:LOCALAPPDATA 'AgentGroupPilot' }
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
& $python -c "import sys; sys.exit(sys.version_info < (3, 10))"
if ($LASTEXITCODE) { throw 'Install Python 3.10 or newer and add python.exe to PATH.' }
$src = @((Join-Path $PSScriptRoot 'Host.cs'), (Join-Path $PSScriptRoot 'FolderPicker.cs'))
$hasher = [Security.Cryptography.SHA256]::Create()
try {
    $digest = $hasher.ComputeHash([IO.File]::ReadAllBytes($src[0]) + [IO.File]::ReadAllBytes($src[1]))
    $hash = [BitConverter]::ToString($digest).Replace('-', '').Substring(0,12)
} finally { $hasher.Dispose() }
$bin = Join-Path $data "bin\$hash"
$exe = Join-Path $bin 'AgentGroupPilot.exe'
$cc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (!(Test-Path -LiteralPath $exe)) {
    New-Item -ItemType Directory -Path $bin -Force | Out-Null
    $sdk = $env:AGP_WEBVIEW2_SDK
    $installed = Get-Item "$env:ProgramFiles\Microsoft Visual Studio\*\*\Common7\IDE\CommonExtensions\Microsoft\ModelBuilder" -ErrorAction SilentlyContinue |
        Where-Object { Test-Path -LiteralPath "$_\Microsoft.Web.WebView2.WinForms.dll" } | Select-Object -First 1
    if (!$sdk -and $installed) {
        $lib = $installed.FullName
        $native = $lib
    } else {
        $version = '1.0.2903.40'
        if (!$sdk) { $sdk = Join-Path $env:USERPROFILE ".nuget\packages\microsoft.web.webview2\$version" }
        if (!(Test-Path -LiteralPath $sdk)) {
            $sdk = Join-Path $data "sdk\$version"
            if (!(Test-Path -LiteralPath "$sdk\lib\net462\Microsoft.Web.WebView2.WinForms.dll")) {
                $zip = Join-Path $data 'webview2.zip'
                $url = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg"
                Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
                Expand-Archive -LiteralPath $zip -DestinationPath $sdk -Force
            }
        }
        $lib = Join-Path $sdk 'lib\net462'
        $native = $sdk
    }
    foreach ($file in 'Microsoft.Web.WebView2.Core.dll','Microsoft.Web.WebView2.WinForms.dll') {
        Copy-Item -LiteralPath (Join-Path $lib $file) -Destination $bin -Force
    }
    Copy-Item -LiteralPath (Join-Path $native 'runtimes\win-x64\native\WebView2Loader.dll') -Destination $bin -Force
    & $cc /nologo /platform:x64 /target:winexe /codepage:65001 /r:System.Web.Extensions.dll "/r:$bin\Microsoft.Web.WebView2.Core.dll" "/r:$bin\Microsoft.Web.WebView2.WinForms.dll" "/out:$exe" $src
    if ($LASTEXITCODE) { throw 'Desktop host compilation failed.' }
}
if ($BuildOnly) { Write-Output $exe; return }
$argsLine = '"{0}" "{1}" "{2}"' -f $root,$data,$python
Start-Process -FilePath $exe -ArgumentList $argsLine -WorkingDirectory $root
