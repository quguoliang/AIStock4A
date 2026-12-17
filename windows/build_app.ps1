param(
    [string]$RemoteUrl = "",
    [switch]$SelfContained,
    [switch]$CreateDesktopShortcut,
    [switch]$Run
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectFile = Join-Path $ScriptDir "AIStock4A\AIStock4A.csproj"
$OutDir = Join-Path $ScriptDir "build"

if (-not (Get-Command dotnet -ErrorAction SilentlyContinue)) {
    Write-Host "[ERROR] 未检测到 .NET SDK (dotnet)。请先安装 .NET 8 SDK：" -ForegroundColor Red
    Write-Host "        https://dotnet.microsoft.com/download/dotnet/8.0" -ForegroundColor Yellow
    exit 1
}

$sdkVersion = (& dotnet --version)
Write-Host "[AIStock4A] 检测到 .NET SDK: $sdkVersion" -ForegroundColor Cyan

if (Test-Path $OutDir) {
    Remove-Item -Recurse -Force $OutDir
}
New-Item -ItemType Directory -Path $OutDir | Out-Null

$scFlag = if ($SelfContained) { "true" } else { "false" }
$publishArgs = @(
    "publish", $ProjectFile,
    "-c", "Release",
    "-r", "win-x64",
    "--self-contained", $scFlag,
    "-p:PublishSingleFile=true",
    "-p:IncludeNativeLibrariesForSelfExtract=true",
    "-p:EnableCompressionInSingleFile=true",
    "-p:DebugType=None",
    "-p:DebugSymbols=false",
    "-o", $OutDir
)

if (-not [string]::IsNullOrWhiteSpace($RemoteUrl)) {
    Write-Host "[AIStock4A] 内置默认远程服务器: $RemoteUrl" -ForegroundColor Cyan
    $publishArgs += "-p:AIStockRemoteUrl=$RemoteUrl"
}

Write-Host "[AIStock4A] 开始编译 Windows 桌面应用 (SelfContained=$scFlag)..." -ForegroundColor Cyan
& dotnet @publishArgs
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERROR] 编译失败，退出码: $LASTEXITCODE" -ForegroundColor Red
    exit $LASTEXITCODE
}

$ExePath = Join-Path $OutDir "AIStock4A.exe"
if (-not (Test-Path $ExePath)) {
    Write-Host "[ERROR] 未在 $OutDir 中找到 AIStock4A.exe" -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "[OK] 构建成功: $ExePath" -ForegroundColor Green

if ($CreateDesktopShortcut) {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $lnkPath = Join-Path $desktop "AIStock4A.lnk"
    $wsh = New-Object -ComObject WScript.Shell
    $shortcut = $wsh.CreateShortcut($lnkPath)
    $shortcut.TargetPath = $ExePath
    $shortcut.WorkingDirectory = $OutDir
    $shortcut.Description = "AIStock4A 系统托盘桌面端"
    $shortcut.Save()
    Write-Host "[OK] 已创建桌面快捷方式: $lnkPath" -ForegroundColor Green
}

if ($Run) {
    Start-Process -FilePath $ExePath
}
