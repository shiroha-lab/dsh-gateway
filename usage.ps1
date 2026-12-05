# 查 WorkBuddy 网关用量，不用打开面板
#
#   powershell -ExecutionPolicy Bypass -File .\usage.ps1
#   powershell -ExecutionPolicy Bypass -File .\usage.ps1 -Days 7
#
# 指定其他实例：
#   .\usage.ps1 -BaseUrl http://127.0.0.1:8787 -ApiKey sk-xxx

param(
    [int]$Days = 1,
    [string]$BaseUrl = "",
    [string]$ApiKey = ""
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

# ---------- 从 .env 读地址与密钥 ----------
function Read-Env {
    foreach ($f in @((Join-Path $PSScriptRoot "codebuddy2api\.env"), (Join-Path $PSScriptRoot ".env"))) {
        if (Test-Path $f) {
            $map = @{}
            foreach ($line in Get-Content $f) {
                if ($line -match '^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$') {
                    $map[$Matches[1]] = $Matches[2].Trim('"').Trim("'")
                }
            }
            return $map
        }
    }
    return @{}
}

function Emit {
    param([System.Collections.ArrayList]$Rows)
    foreach ($row in $Rows) { [Console]::WriteLine($row) }
}

function N { param($v) if ($null -eq $v) { "-" } else { [string]$v } }

$cfg = Read-Env
if (-not $BaseUrl) {
    $port = "8787"
    if ($cfg["CODEBUDDY2API_PORT"]) { $port = $cfg["CODEBUDDY2API_PORT"] }
    $BaseUrl = "http://127.0.0.1:$port"
}
if (-not $ApiKey) { $ApiKey = $cfg["CODEBUDDY2API_KEY"] }
if (-not $ApiKey) { Write-Output "没有可用的密钥，请用 -ApiKey 指定"; exit 1 }
$BaseUrl = $BaseUrl.TrimEnd("/")

$out = New-Object System.Collections.ArrayList

# ---------- 服务是否活着 ----------
try {
    Invoke-RestMethod "$BaseUrl/health" -TimeoutSec 6 -Proxy $null | Out-Null
} catch {
    [void]$out.Add("")
    [void]$out.Add("  网关没在运行。")
    [void]$out.Add("  启动： powershell -ExecutionPolicy Bypass -File .\start.ps1")
    [void]$out.Add("")
    Emit $out
    exit 1
}

# ---------- 登录拿统计 ----------
$mgr = @{ "Origin" = $BaseUrl; "Referer" = "$BaseUrl/dashboard" }
try {
    $s = Invoke-WebRequest "$BaseUrl/admin/session" -Method Post `
            -Body (@{ username = "admin"; password = $ApiKey } | ConvertTo-Json) `
            -ContentType "application/json" -Headers $mgr `
            -SessionVariable sess -UseBasicParsing -TimeoutSec 12 -Proxy $null
    $ah = @{ "Origin" = $BaseUrl; "Referer" = "$BaseUrl/dashboard"
             "X-CSRF-Token" = ($s.Content | ConvertFrom-Json).csrf_token }
    $dash = Invoke-RestMethod "$BaseUrl/admin/dashboard?days=$Days&granularity=auto" `
              -Headers $ah -WebSession $sess -TimeoutSec 40 -Proxy $null
} catch {
    [void]$out.Add("")
    [void]$out.Add("  统计接口失败：" + $_.Exception.Message)
    [void]$out.Add("  提示：-ApiKey 要用管理员密钥，普通密钥读不了管理接口")
    Emit $out
    exit 1
}

$bill = $null
try {
    $bill = Invoke-RestMethod "$BaseUrl/v1/dashboard/billing/subscription" `
              -Headers @{ "Authorization" = "Bearer $ApiKey" } -TimeoutSec 20 -Proxy $null
} catch { }

$label = "今天"
if ($Days -eq 7) { $label = "近 7 天" }
elseif ($Days -eq 30) { $label = "近 30 天" }
elseif ($Days -ne 1) { $label = "近 $Days 天" }

[void]$out.Add("")
[void]$out.Add("  WorkBuddy 网关用量 · " + $label)
[void]$out.Add("  " + ("-" * 40))

if ($bill) {
    [void]$out.Add(("  剩余积分  {0,9:N2}   约 ¥{1:N2}" -f [double]$bill.codebuddy_credits_remaining, [double]$bill.codebuddy_balance_cny))
    [void]$out.Add(("  本期已用  {0,9:N2}   积分" -f [double]$bill.codebuddy_credits_used))
}

$sm = $dash.summary
$total = [int]$sm.requests
$rate = "-"
if ($total -gt 0) { $rate = "{0:N0}%" -f ([double]$sm.success / $total * 100) }

[void]$out.Add("")
[void]$out.Add(("  请求      {0,9}   ({1} 成功 / {2} 失败)" -f $total, [int]$sm.success, [int]$sm.error))
[void]$out.Add(("  成功率    {0,9}" -f $rate))
[void]$out.Add(("  合计 Tok  {0,9}" -f (N $sm.total_tokens)))
[void]$out.Add(("  输入 Tok  {0,9}" -f (N $sm.input_tokens)))
[void]$out.Add(("  输出 Tok  {0,9}" -f (N $sm.output_tokens)))
if ($sm.p95_duration_ms) {
    [void]$out.Add(("  P95 耗时  {0,7:N1}s" -f ([double]$sm.p95_duration_ms / 1000)))
}
if ($null -ne $sm.credit) {
    [void]$out.Add(("  积分消耗  {0,9:N4}" -f [double]$sm.credit))
}

$models = @($dash.models) | Where-Object { $_ -and $_.model }
if ($models.Count -gt 0) {
    [void]$out.Add("")
    [void]$out.Add("  按模型")
    foreach ($m in ($models | Sort-Object { -[int]$_.requests } | Select-Object -First 8)) {
        [void]$out.Add(("    {0,-24} {1,4} 次  {2,8} tok" -f $m.model, [int]$m.requests, (N $m.total_tokens)))
    }
}

$creds = $dash.official_credits
if ($creds) {
    $first = ($creds.PSObject.Properties | Select-Object -First 1).Value
    if ($first -and $first.credits -and $first.credits.segments) {
        $live = @($first.credits.segments) | Where-Object { $_.remaining -gt 0 } | Sort-Object { $_.expires_at }
        if ($live.Count -gt 0) {
            $when = [DateTimeOffset]::FromUnixTimeSeconds([long]$live[0].expires_at).ToLocalTime().ToString("yyyy-MM-dd")
            [void]$out.Add("")
            [void]$out.Add(("  最早到期  {0}   剩 {1:N0} 分" -f $when, [double]$live[0].remaining))
        }
    }
}

[void]$out.Add("")
Emit $out
