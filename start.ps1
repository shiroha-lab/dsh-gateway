# 一键启动 WorkBuddy -> OpenAI 兼容网关（codebuddy2api）
# 用法：powershell -ExecutionPolicy Bypass -File .\start.ps1
#       powershell -ExecutionPolicy Bypass -File .\start.ps1 -RepoPath D:\tools\codebuddy2api

param(
    [string]$RepoPath = (Join-Path $PSScriptRoot "codebuddy2api"),
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
$here = $PSScriptRoot

function Fail($msg) {
    Write-Host ""
    Write-Host "[X] $msg" -ForegroundColor Red
    exit 1
}

# Windows 上 `python` 常是应用商店空壳，必须逐个试真实路径
function Resolve-Python {
    $cands = New-Object System.Collections.ArrayList
    [void]$cands.Add("D:\miniconda\python.exe")
    [void]$cands.Add("D:\anaconda3\python.exe")
    foreach ($d in @("$env:LOCALAPPDATA\Programs\Python", "C:\")) {
        Get-ChildItem $d -Directory -Filter "Python3*" -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending |
            ForEach-Object { [void]$cands.Add((Join-Path $_.FullName "python.exe")) }
    }
    # WorkBuddy 桌面端自带的 Python（机器上没单独装 Python 时的兜底）
    Get-ChildItem "$env:USERPROFILE\.workbuddy\binaries\python\versions" -Directory -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending |
        ForEach-Object { [void]$cands.Add((Join-Path $_.FullName "python.exe")) }

    foreach ($c in $cands) {
        if (-not $c) { continue }
        if ($c -match 'WindowsApps') { continue }
        if (-not (Test-Path $c)) { continue }
        $v = & $c -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null
        if ($v -match '^3\.(1[2-9]|[2-9]\d)$') { return $c }
    }
    return $null
}

# 1) 找仓库
if (-not (Test-Path (Join-Path $RepoPath "converter.py"))) {
    Write-Host "[!] 没找到 codebuddy2api 源码：$RepoPath" -ForegroundColor Yellow
    Write-Host ""
    Write-Host "先拉代码（需要能访问 GitHub）：" -ForegroundColor Cyan
    Write-Host "  git clone https://github.com/maiphucgiang/codebuddy2api.git `"$RepoPath`""
    Write-Host ""
    Write-Host "拉完再跑一次本脚本。"
    exit 1
}

# 2) 配置文件
$envFile = Join-Path $RepoPath ".env"
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $here ".env") $envFile
    Write-Host "[+] 已写入 .env（密钥在其中，自己保管）"
}

# 3) 读监听参数
$port = "8787"
$bind = "127.0.0.1"
foreach ($line in Get-Content $envFile) {
    if ($line -match '^\s*CODEBUDDY2API_PORT\s*=\s*(\d+)') { $port = $Matches[1] }
    if ($line -match '^\s*CODEBUDDY2API_BIND\s*=\s*([\d\.]+)') { $bind = $Matches[1] }
}

# 4) 虚拟环境 + 依赖
$venv = Join-Path $RepoPath ".venv"
$py = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $py)) {
    Write-Host "[+] 创建虚拟环境..."
    $base = Resolve-Python
    if (-not $base) { Fail "没找到 3.12+ 的 Python（D:\miniconda 里那个可以用）" }
    Write-Host "    使用 $base"
    & $base -m venv $venv
    if ($LASTEXITCODE -ne 0) { Fail "创建虚拟环境失败" }
}

if (-not $SkipInstall) {
    Write-Host "[+] 安装依赖（首次约几分钟）..."
    & $py -m pip install --upgrade pip --quiet
    & $py -m pip install --require-hashes --only-binary=:all: -r (Join-Path $RepoPath "requirements.txt")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[!] 带哈希安装失败，可能是 Python 版本没有对应 wheel，改走普通安装" -ForegroundColor Yellow
        & $py -m pip install -r (Join-Path $RepoPath "requirements.txt")
        if ($LASTEXITCODE -ne 0) { Fail "依赖安装失败，建议用 Python 3.12 重试，或改用 docker-compose.yml" }
    }
}

# 5) 启动
# 输出统一写进 app\gateway.log，不依赖继承来的 stdout。
# 原因：控制台用 Win32_Process.Create 拉起本脚本（为了脱离 dsh 的 Job），
# 那个进程没有 stdout 句柄，Python 的 sys.stdout 会是 None，
# converter.py 打印第一行启动横幅时就抛异常退出 —— 现象是「网关起不来，还没有任何日志」。
$logFile = Join-Path $here "app\gateway.log"
$logDir = Split-Path $logFile
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Force -Path $logDir | Out-Null }

Write-Host ""
Write-Host "启动网关 http://${bind}:${port}" -ForegroundColor Green
Write-Host "管理面板 http://${bind}:${port}/dashboard  (账号 admin / .env 里的 KEY)" -ForegroundColor Green
Write-Host "Ctrl+C 停止" -ForegroundColor DarkGray
Write-Host ""

Push-Location $RepoPath
try {
    & $py converter.py --host $bind --port $port 2>&1 | Out-File -FilePath $logFile -Encoding utf8 -Append
} finally {
    Pop-Location
}
