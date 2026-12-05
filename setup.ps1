# 一键部署 WorkBuddy -> OpenAI 兼容网关
#
# 用法（默认走 10808 代理）：
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1
#
# 代理说明：下载用 curl.exe，会自动依次尝试
#   http://127.0.0.1:10808  ->  socks5h://127.0.0.1:10808  ->  直连
# 代理端口/协议不同就直接指定：
#   -Proxy socks5h://127.0.0.1:10808
#   -Proxy http://127.0.0.1:7890
#
# 可选参数：
#   -Proxy <地址>                   指定代理（http 或 socks5h）
#   -NoProxy                        直连（不需要梯子时）
#   -Version v1.5.4                 指定版本
#   -LocalPackage <路径>             用已经手动下好的 tar.gz，跳过下载
#   -SkipStart                      只装不启动
#
# 做的事：下发行包 -> 解压 -> 写配置 -> 建虚拟环境 -> 装依赖 -> 启动 -> 等待就绪

param(
    [string]$Proxy = "http://127.0.0.1:10808",
    [switch]$NoProxy,
    [string]$Version = "v1.5.4",
    [string]$RepoPath = (Join-Path $PSScriptRoot "codebuddy2api"),
    [string]$LocalPackage = "",
    [switch]$SkipStart
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Repo = "maiphucgiang/codebuddy2api"

function Step($n, $t) { Write-Host ""; Write-Host "[$n] $t" -ForegroundColor Cyan }
function Ok($t)       { Write-Host "    OK  $t" -ForegroundColor Green }
function Warn($t)     { Write-Host "    !   $t" -ForegroundColor Yellow }
function Die($t)      { Write-Host ""; Write-Host "[X] $t" -ForegroundColor Red; exit 1 }

# Windows 上 `python` 经常是应用商店的空壳，必须逐个试真实路径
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
        if ($v -match '^3\.(1[2-9]|[2-9]\d)$') { return @{ Path = $c; Ver = $v.Trim() } }
    }
    return $null
}

function Invoke-GH {
    param([string]$Uri)
    $p = @{ Uri = $Uri; UseBasicParsing = $true; Headers = @{ "User-Agent" = "ps-setup" } }
    if (-not $NoProxy) { $p["Proxy"] = $Proxy }
    Invoke-RestMethod @p
}

# 下载用 curl.exe：Invoke-WebRequest 只认 HTTP 代理，不认 socks5
function Invoke-Download {
    param(
        [string]$Url,
        [string]$OutFile,
        [hashtable]$Headers
    )

    $curlCmd = Get-Command curl.exe -ErrorAction SilentlyContinue
    if (-not $curlCmd) {
        try {
            $p = @{ Uri = $Url; OutFile = $OutFile; UseBasicParsing = $true; Headers = @{ "User-Agent" = "ps-setup" } }
            if (-not $NoProxy) { $p["Proxy"] = $Proxy }
            Invoke-WebRequest @p
            return ((Test-Path $OutFile) -and ((Get-Item $OutFile).Length -gt 100KB))
        } catch {
            Write-Host "      $($_.Exception.Message)" -ForegroundColor DarkGray
            return $false
        }
    }

    # 代理候选：先原来的，再同端口 socks5h 兜底，最后直连
    $proxies = @()
    if (-not $NoProxy) {
        $proxies += $Proxy
        if ($Proxy -match '^https?://') {
            $proxies += ($Proxy -replace '^https?://', 'socks5h://')
        }
    }

    $attempts = @()
    foreach ($px in $proxies) { $attempts += , @("--proxy", $px) }
    $attempts += , @()

    $hdrArgs = @("-H", "User-Agent: ps-setup")
    if ($Headers) {
        foreach ($k in $Headers.Keys) { $hdrArgs += @("-H", "${k}: $($Headers[$k])") }
    }

    foreach ($a in $attempts) {
        $label = "直连"
        if ($a.Count -gt 1) { $label = $a[1] }
        Remove-Item $OutFile -Force -ErrorAction SilentlyContinue

        # 关键：native 命令的 stderr 在 ErrorActionPreference=Stop 下会变成终止错误，
        # 第一次超时就把整个脚本掀翻，必须临时降级
        $prev = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        $out = & $curlCmd.Source @hdrArgs @a "-L" "--fail" "--silent" "--show-error" `
                 "--connect-timeout" "10" "--max-time" "120" `
                 "--speed-limit" "2048" "--speed-time" "25" `
                 "-o" $OutFile $Url 2>&1
        $code = $LASTEXITCODE
        $ErrorActionPreference = $prev

        if ($code -eq 0 -and (Test-Path $OutFile) -and ((Get-Item $OutFile).Length -gt 100KB)) {
            return $true
        }
        if ($out) { Write-Host "      [$label] $($out -join ' ')" -ForegroundColor DarkGray }
    }
    return $false
}

# ---------- 1 解析发行包地址 ----------
Step 1 "查询 $Version 发行包"

$asset = $null
$dlUrl = $null
try {
    $rel = Invoke-GH "https://api.github.com/repos/$Repo/releases/tags/$Version"
    $asset = $rel.assets | Where-Object { $_.name -match '^codebuddy2api-.*\.tar\.gz$' } | Select-Object -First 1
    if ($asset) {
        # 注意：asset.url 是 API 端点（/releases/assets/<id>），直接下会 403
        $dlUrl = $asset.browser_download_url
        Ok "$($asset.name)  $([math]::Round($asset.size/1MB,1)) MB"
    }
} catch {
    Warn "GitHub API 没通（socks 代理下正常，不影响下载）：$($_.Exception.Message)"
}

if (-not $dlUrl) {
    $name = "codebuddy2api-$($Version.TrimStart('v')).tar.gz"
    $dlUrl = "https://github.com/$Repo/releases/download/$Version/$name"
    Warn "改按惯例构造下载地址：$dlUrl"
}
if (-not $asset) { $asset = [pscustomobject]@{ name = (Split-Path $dlUrl -Leaf) } }

# ---------- 2 下载 ----------
Step 2 "核对源码（缺了才下载）"

$tar = $null
# 仓库里已经带着上游源码（本项目就是上游的补丁层），不必再下发行包把它覆盖掉。
# 只有 codebuddy2api\converter.py 不存在时（想从零拉一份干净上游）才走下载。
if (-not (Test-Path (Join-Path $RepoPath "converter.py"))) {
    Ok "仓库里没有源码，开始下载 $Version"

    $tar = Join-Path $env:TEMP $asset.name
    if ($LocalPackage) {
        if (-not (Test-Path $LocalPackage)) { Die "指定的文件不存在：$LocalPackage" }
        Copy-Item $LocalPackage $tar -Force
        Ok "用本地包：$LocalPackage"
    } elseif ((Test-Path $tar) -and ((Get-Item $tar).Length -gt 100KB)) {
        Ok "已有缓存，跳过"
    } else {
        $sources = @()

        # 1) 走 API 域名取二进制：你的代理对 github.com 会 0 字节超时，但 api.github.com 是通的
        if ($asset.id) {
            $sources += [pscustomobject]@{
                Url     = "https://api.github.com/repos/$Repo/releases/assets/$($asset.id)"
                Headers = @{ "Accept" = "application/octet-stream" }
            }
        }

        # 2) 标准下载地址（会跳转到 objects.githubusercontent.com）
        $sources += [pscustomobject]@{ Url = $dlUrl; Headers = $null }

        # 3) 加速镜像
        if (-not $NoProxy) {
            foreach ($m in @("https://ghfast.top/", "https://gh-proxy.com/", "https://ghproxy.net/",
                             "https://gh.ddlc.top/", "https://github.moeyy.xyz/", "https://ghproxy.cc/")) {
                $sources += [pscustomobject]@{ Url = ($m + $dlUrl); Headers = $null }
            }
        }

        $done = $false
        $i = 0
        foreach ($s in $sources) {
            $i++
            Write-Host "    ($i/$($sources.Count)) $($s.Url)"
            if (Invoke-Download -Url $s.Url -OutFile $tar -Headers $s.Headers) {
                Ok "已下载 $([math]::Round((Get-Item $tar).Length/1KB,0)) KB"
                $done = $true
                break
            }
        }
        if (-not $done) {
            Write-Host ""
            Write-Host "自动下载全部通道都失败了。两个办法：" -ForegroundColor Yellow
            Write-Host "  A. 浏览器打开下面这个地址下载，然后把文件拖到 $PSScriptRoot" -ForegroundColor Yellow
            Write-Host "     $dlUrl"
            Write-Host "     再执行：" -ForegroundColor Yellow
            Write-Host "     powershell -ExecutionPolicy Bypass -File .\setup.ps1 -LocalPackage .\codebuddy2api-1.5.4.tar.gz"
            Write-Host "  B. 换个能通的代理：" -ForegroundColor Yellow
            Write-Host "     powershell -ExecutionPolicy Bypass -File .\setup.ps1 -Proxy http://127.0.0.1:7890"
            Die "下载失败"
        }
    }

} else {
    Ok "已有源码：$RepoPath ，跳过下载与解压"
}

# ---------- 3 解压 ----------
Step 3 "解压源码"

if (Test-Path (Join-Path $RepoPath "converter.py")) {
    Ok "已存在，跳过"
} else {
    $tmp = Join-Path $env:TEMP ("cb2api_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
    New-Item -ItemType Directory -Path $tmp -Force | Out-Null
    & tar -xzf $tar -C $tmp
    if ($LASTEXITCODE -ne 0) { Die "解压失败，系统可能缺少 tar.exe（Win10 1803+ 自带）" }

    $found = Get-ChildItem -Path $tmp -Recurse -Filter "converter.py" -File |
             Where-Object { $_.DirectoryName -notmatch '\\scripts\\' } | Select-Object -First 1
    if (-not $found) { Die "包里没找到 converter.py，可能下载到的不是发行包" }

    $src = $found.DirectoryName
    New-Item -ItemType Directory -Path $RepoPath -Force | Out-Null
    Copy-Item -Path (Join-Path $src "*") -Destination $RepoPath -Recurse -Force
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Ok "已解压（含预构建 WebUI）"
    if (-not (Test-Path (Join-Path $RepoPath "web"))) {
        Warn "包里没有 web 目录，/dashboard 可能 404；API 端点不受影响"
    }
}

# ---------- 4 配置 ----------
Step 4 "写入配置"

$envFile = Join-Path $RepoPath ".env"
if (Test-Path $envFile) {
    Ok "已有 .env，保留不动"
} else {
    $tpl = Join-Path $PSScriptRoot ".env"
    if (-not (Test-Path $tpl)) { $tpl = Join-Path $PSScriptRoot ".env.example" }   # 公开仓库里只有样例
    if (-not (Test-Path $tpl)) { Die "找不到 .env 或 .env.example 模板" }
    Copy-Item $tpl $envFile
    Ok "已写入 .env（模板：$(Split-Path $tpl -Leaf)）"
}

# KEY 留空就现场生成一把：否则网关不创建推理密钥，dsh 那边还得回来手工签发
$envText = Get-Content $envFile -Raw -Encoding UTF8   # 显式 UTF8：PS 5.1 默认按 ANSI 读，会把中文注释读成乱码再写回去
if ($envText -notmatch '(?m)^\s*CODEBUDDY2API_KEY\s*=\s*\S') {
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $buf = New-Object byte[] 32
    $rng.GetBytes($buf)
    $rng.Dispose()
    $key = "sk-wb-" + ([Convert]::ToBase64String($buf) -replace '[+/=]', '')
    $envText = $envText -replace '(?m)^\s*CODEBUDDY2API_KEY\s*=.*$', "CODEBUDDY2API_KEY=$key"
    $utf8 = New-Object System.Text.UTF8Encoding($false)   # 不带 BOM，避免第一行被当成注释吃掉
    [System.IO.File]::WriteAllText($envFile, $envText, $utf8)
    Ok "已生成管理/推理密钥并写入 .env"
} else {
    Ok "沿用 .env 里已有的 KEY"
}

$port = "8787"; $bind = "127.0.0.1"
foreach ($line in Get-Content $envFile) {
    if ($line -match '^\s*CODEBUDDY2API_PORT\s*=\s*(\d+)')  { $port = $Matches[1] }
    if ($line -match '^\s*CODEBUDDY2API_BIND\s*=\s*([\d\.]+)') { $bind = $Matches[1] }
}

# ---------- 5 Python 环境 ----------
Step 5 "准备 Python 环境"

$py = Join-Path $RepoPath ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    $base = Resolve-Python
    if (-not $base) { Die "没找到 3.12+ 的 Python。你机器上 D:\miniconda 有 3.13，检查路径是否变了" }
    Write-Host "    基础解释器：$($base.Path)  (Python $($base.Ver))"
    & $base.Path -m venv (Join-Path $RepoPath ".venv")
    if ($LASTEXITCODE -ne 0) { Die "创建虚拟环境失败" }
}

Write-Host "    安装依赖（首次 2-5 分钟）..."
& $py -m pip install --upgrade pip --quiet --disable-pip-version-check 2>$null
& $py -m pip install -r (Join-Path $RepoPath "requirements.txt") --quiet --disable-pip-version-check
if ($LASTEXITCODE -ne 0) {
    Warn "默认源失败，切清华镜像重试"
    & $py -m pip install -r (Join-Path $RepoPath "requirements.txt") `
        -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
    if ($LASTEXITCODE -ne 0) { Die "依赖安装失败，建议换 Python 3.12 再试，或用 docker-compose.yml" }
}
Ok "依赖就绪"

if ($SkipStart) {
    Write-Host ""
    Write-Host "装好了，没启动。手动起：" -ForegroundColor Green
    Write-Host "  powershell -ExecutionPolicy Bypass -File .\start.ps1"
    exit 0
}

# ---------- 6 启动 ----------
Step 6 "启动网关"

Write-Host "    监听 http://${bind}:${port}"
Write-Host "    面板 http://${bind}:${port}/dashboard   (admin / .env 里的 KEY)" -ForegroundColor Green
Write-Host "    Ctrl+C 停止" -ForegroundColor DarkGray
Write-Host ""

Push-Location $RepoPath
try {
    & $py converter.py --host $bind --port $port
} finally {
    Pop-Location
}
