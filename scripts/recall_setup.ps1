# Install Recall's local tools on Windows without admin rights.
# Safe to re-run: every step is skipped when already done.
#
#   powershell -ExecutionPolicy Bypass -File scripts/recall_setup.ps1
#   powershell -ExecutionPolicy Bypass -File scripts/recall_setup.ps1 -WhisperBackend cuda
#
# Installs into ~\RecallData (override with RECALL_DATA_ROOT):
#   bin\ffmpeg.exe        PyPI imageio-ffmpeg prebuilt binary
#   bin\whisper-cli.exe   whisper.cpp official Windows release (+ required DLLs)
#   opt\ollama\ollama.exe official GitHub release (skipped if system Ollama is already installed)
#   models\               ggml-large-v3-turbo-q5_0.bin (~574 MB), bge-m3 via Ollama (~1.2 GB)
# and into the project .venv: requirements.txt + requirements-brain.txt + Playwright Chromium.
[CmdletBinding()]
param(
    [ValidateSet("cpu", "cuda")]
    [string]$WhisperBackend = "cpu"
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

function Resolve-RecallDataRoot([string]$RepoRoot) {
    $raw = $env:RECALL_DATA_ROOT
    if (-not $raw) {
        $envFile = Join-Path $RepoRoot ".env"
        if (Test-Path -LiteralPath $envFile) {
            foreach ($line in (Get-Content -LiteralPath $envFile -Encoding UTF8)) {
                if ($line -match '^\s*RECALL_DATA_ROOT\s*=\s*(.+?)\s*$') {
                    $val = $Matches[1].Trim()
                    if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
                        $val = $val.Substring(1, $val.Length - 2)
                    }
                    if ($val) { $raw = $val; break }
                }
            }
        }
    }
    if (-not $raw) { return (Join-Path $HOME "RecallData") }
    $raw = [Environment]::ExpandEnvironmentVariables($raw)
    if ($raw -eq "~") { return $HOME }
    if ($raw.StartsWith("~/") -or $raw.StartsWith("~\")) {
        return (Join-Path $HOME $raw.Substring(2))
    }
    return $raw
}

$Data = Resolve-RecallDataRoot -RepoRoot $Root
$Bin = Join-Path $Data "bin"
$Opt = Join-Path $Data "opt"
$Models = Join-Path $Data "models"
$Tmp = Join-Path $Data "tmp"

New-Item -ItemType Directory -Force -Path $Bin, $Opt, $Models, $Tmp | Out-Null

function Write-Step([string]$Message) {
    Write-Host "`n== $Message"
}

function Invoke-Download([string]$Url, [string]$OutFile) {
    $part = "$OutFile.part"
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            Invoke-WebRequest -Uri $Url -OutFile $part -UseBasicParsing
            Move-Item -Force -LiteralPath $part -Destination $OutFile
            return
        } catch {
            Remove-Item -Force -ErrorAction SilentlyContinue -LiteralPath $part
            if ($attempt -eq 3) { throw }
            Start-Sleep -Seconds 3
        }
    }
}

$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
$Uv = if ($uvCmd) { $uvCmd.Source } else { Join-Path $HOME ".local\bin\uv.exe" }
if (-not (Test-Path -LiteralPath $Uv)) {
    throw "未找到 uv。请先安装 uv：powershell -ExecutionPolicy ByPass -c `"irm https://astral.sh/uv/install.ps1 | iex`""
}

$IsArm64 = ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") -or ($env:PROCESSOR_ARCHITEW6432 -eq "ARM64")

Write-Step "Python 环境（.venv）"
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $VenvPython)) {
    & $Uv venv (Join-Path $Root ".venv") --python 3.12
    if ($LASTEXITCODE -ne 0) { throw "创建 .venv 失败" }
}
& $Uv pip install --python (Join-Path $Root ".venv") `
    -r (Join-Path $Root "requirements.txt") `
    -r (Join-Path $Root "requirements-brain.txt") `
    -c (Join-Path $Root "requirements.lock")
if ($LASTEXITCODE -ne 0) { throw "安装 Python 依赖失败" }
& $VenvPython -m playwright install chromium
if ($LASTEXITCODE -ne 0) { throw "安装 Playwright Chromium 失败" }

Write-Step "ffmpeg（独立工具环境）"
$FfmpegDst = Join-Path $Bin "ffmpeg.exe"
if (-not (Test-Path -LiteralPath $FfmpegDst)) {
    $ToolsVenv = Join-Path $Data "tools-venv"
    $ToolsPython = Join-Path $ToolsVenv "Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $ToolsPython)) {
        & $Uv venv $ToolsVenv --python 3.12
        if ($LASTEXITCODE -ne 0) { throw "创建 tools-venv 失败" }
    }
    & $Uv pip install --python $ToolsVenv imageio-ffmpeg
    if ($LASTEXITCODE -ne 0) { throw "安装 imageio-ffmpeg 失败" }
    $FfmpegSrc = (& $ToolsPython -X utf8 -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())").Trim()
    Copy-Item -Force -LiteralPath $FfmpegSrc -Destination $FfmpegDst
}
(& $FfmpegDst -version | Select-Object -First 1)

Write-Step "whisper.cpp（Windows 预编译）"
$WhisperCli = Join-Path $Bin "whisper-cli.exe"
$ExtractDir = Join-Path $Opt "whisper.cpp-bin"
$BackendMarker = Join-Path $ExtractDir "backend.txt"
$InstalledList = Join-Path $ExtractDir "installed-files.txt"
$DesiredBackend = if ($IsArm64) { "cpu-arm64" } else { "$WhisperBackend-x64" }
$CurrentBackend = if (Test-Path -LiteralPath $BackendMarker) {
    (Get-Content -LiteralPath $BackendMarker -Encoding UTF8 -Raw).Trim()
} else { "" }

if (-not (Test-Path -LiteralPath $WhisperCli) -or ($CurrentBackend -ne $DesiredBackend)) {
    if ($CurrentBackend -and ($CurrentBackend -ne $DesiredBackend)) {
        Write-Host "切换 whisper.cpp 后端：$CurrentBackend -> $DesiredBackend"
    }
    $assetPattern = if ($IsArm64) {
        "^whisper-bin-win-cpu-arm64\.zip$"
    } elseif ($WhisperBackend -eq "cuda") {
        "^whisper-bin-win-cuda-12\..*-x64\.zip$"
    } else {
        "^whisper-bin-x64\.zip$"
    }
    $headers = @{ "User-Agent" = "Recall-Setup"; "Accept" = "application/vnd.github+json" }
    $releases = Invoke-RestMethod -Uri "https://api.github.com/repos/ggml-org/whisper.cpp/releases?per_page=10" -Headers $headers
    $asset = $null
    foreach ($rel in $releases) {
        $asset = $rel.assets | Where-Object { $_.name -match $assetPattern } | Select-Object -First 1
        if ($asset) { break }
    }
    if (-not $asset) {
        throw "在 ggml-org/whisper.cpp 发布列表中未找到匹配 $assetPattern 的 Windows 预编译包"
    }
    $zipPath = Join-Path $Tmp $asset.name
    $stageDir = Join-Path $Tmp ("whisper-stage-" + [guid]::NewGuid().ToString("N"))
    try {
        Invoke-Download -Url $asset.browser_download_url -OutFile $zipPath
        Expand-Archive -LiteralPath $zipPath -DestinationPath $stageDir -Force
        $foundCli = Get-ChildItem -LiteralPath $stageDir -Recurse -File -Filter "whisper-cli.exe" | Select-Object -First 1
        if (-not $foundCli) {
            throw "解压后的预编译包里未找到 whisper-cli.exe"
        }
        # Only remove the previous backend after the new archive has been unpacked and validated.
        if (Test-Path -LiteralPath $InstalledList) {
            Get-Content -LiteralPath $InstalledList -Encoding UTF8 | ForEach-Object {
                $oldName = $_.Trim()
                if ($oldName) {
                    Remove-Item -Force -ErrorAction SilentlyContinue -LiteralPath (Join-Path $Bin $oldName)
                }
            }
        }
        $copied = @("whisper-cli.exe")
        Copy-Item -Force -LiteralPath $foundCli.FullName -Destination $WhisperCli
        Get-ChildItem -LiteralPath $foundCli.DirectoryName -File -Filter "*.dll" | ForEach-Object {
            Copy-Item -Force -LiteralPath $_.FullName -Destination (Join-Path $Bin $_.Name)
            $copied += $_.Name
        }
        if (Test-Path -LiteralPath $ExtractDir) { Remove-Item -Recurse -Force -LiteralPath $ExtractDir }
        Move-Item -Force -LiteralPath $stageDir -Destination $ExtractDir
        Set-Content -LiteralPath $InstalledList -Value $copied -Encoding UTF8
        Set-Content -LiteralPath $BackendMarker -Value $DesiredBackend -Encoding UTF8
    } finally {
        Remove-Item -Force -ErrorAction SilentlyContinue -LiteralPath $zipPath
        if (Test-Path -LiteralPath $stageDir) {
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue -LiteralPath $stageDir
        }
    }
}

$Model = Join-Path $Models "ggml-large-v3-turbo-q5_0.bin"
if (-not (Test-Path -LiteralPath $Model) -or (Get-Item -LiteralPath $Model).Length -eq 0) {
    Invoke-Download -Url "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin" -OutFile $Model
}
$modelInfo = Get-Item -LiteralPath $Model
Write-Host ("模型 {0} bytes" -f $modelInfo.Length)

Write-Step "Ollama + bge-m3"
$OllamaDir = Join-Path $Opt "ollama"
$LocalOllama = Join-Path $OllamaDir "ollama.exe"
$SysOllama = Get-Command ollama -ErrorAction SilentlyContinue
$UsePortableOllama = -not $SysOllama
$OllamaExe = if ($SysOllama) { $SysOllama.Source } elseif (Test-Path -LiteralPath $LocalOllama) { $LocalOllama } else { "" }
if (-not $OllamaExe) {
    $ollamaAsset = if ($IsArm64) { "ollama-windows-arm64.zip" } else { "ollama-windows-amd64.zip" }
    $ollamaZip = Join-Path $Tmp $ollamaAsset
    Invoke-Download -Url "https://github.com/ollama/ollama/releases/latest/download/$ollamaAsset" -OutFile $ollamaZip
    New-Item -ItemType Directory -Force -Path $OllamaDir | Out-Null
    Expand-Archive -LiteralPath $ollamaZip -DestinationPath $OllamaDir -Force
    Remove-Item -Force -ErrorAction SilentlyContinue -LiteralPath $ollamaZip
    $OllamaExe = $LocalOllama
}

$env:NO_PROXY = "localhost,127.0.0.1,::1"
$env:no_proxy = "localhost,127.0.0.1,::1"
$env:OLLAMA_HOST = "127.0.0.1:11434"
if ($UsePortableOllama) {
    # Portable Ollama shares RecallData\ollama-models with the RecallOllama scheduled task.
    # System Ollama keeps its own model store so normal launches find the pulled model.
    $env:OLLAMA_MODELS = Join-Path $Data "ollama-models"
}

$ollamaRunning = $false
try {
    Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/version" -UseBasicParsing -TimeoutSec 3 | Out-Null
    $ollamaRunning = $true
} catch {
    $ollamaRunning = $false
}
$startedPortableOllama = $null
if (-not $ollamaRunning) {
    $proc = Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $Data "ollama.log") `
        -RedirectStandardError (Join-Path $Data "ollama.err.log")
    if ($UsePortableOllama) {
        $startedPortableOllama = $proc
    }
    Start-Sleep -Seconds 3
}
try {
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        & $OllamaExe pull bge-m3
        if ($LASTEXITCODE -eq 0) { break }
        if ($attempt -eq 3) { throw "拉取 bge-m3 失败" }
        Start-Sleep -Seconds 5
    }
} finally {
    # Stop temporary portable Ollama so RecallOllama (Scheduled Task) does not collide on port 11434.
    if ($startedPortableOllama -and -not $startedPortableOllama.HasExited) {
        Stop-Process -Id $startedPortableOllama.Id -Force -ErrorAction SilentlyContinue
    }
}

Write-Step "完成"
Write-Host "下一步：python scripts/recall_pair.py --init，然后 python scripts/recall_login.py，最后 python scripts/recall_doctor.py"
