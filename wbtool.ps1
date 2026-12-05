# ============================================================================
#  wbtool.ps1 —— WorkBuddy 网关 · 一体工具
#
#  一个脚本干三件事：
#    1) 查 WorkBuddy 订阅额度（不用打开面板）
#    2) 把网关模型的「思考强度 / 上下文窗口 / 输出上限」批量写进 dsh 配置
#    3) 管网关进程与开机自启
#
#  用法：
#    .\wbtool.ps1                     交互菜单
#    .\wbtool.ps1 usage               查今天的用量
#    .\wbtool.ps1 usage 7             查近 7 天
#    .\wbtool.ps1 show                看 dsh 里 wb 的模型配置
#    .\wbtool.ps1 sync                同步模型能力（默认档上下文）
#    .\wbtool.ps1 sync -Context max   上下文按模型上限写
#    .\wbtool.ps1 sync -DryRun        只打印，不写文件
#    .\wbtool.ps1 status              网关 + dsh + 自启 总览
#    .\wbtool.ps1 start / stop        启停网关
#    .\wbtool.ps1 autostart on / off  开机自启网关
#
#  重要：sync 会改 dsh 的配置文件，必须先完全退出 dsh。
# ============================================================================

param(
    [Parameter(Position = 0)][string]$Command = "",
    [Parameter(Position = 1)][string]$Arg = "",
    [int]$Days = 1,
    [string]$Context = "default",
    [string]$Effort = "",
    [string]$Profile = "desktop",
    [switch]$Force,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$DshHome = $env:DSH_HOME
if (-not $DshHome) { $DshHome = Join-Path $env:USERPROFILE ".dsh" }

$ValidLevels = @('off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')

# ---------------------------------------------------------------- 基础工具

function Write-Line {
    param([string]$Text = "")
    [Console]::WriteLine($Text)
}

function Write-Head {
    param([string]$Text)
    Write-Line ""
    Write-Line "  $Text"
    Write-Line ("  " + ("-" * 54))
}

function Write-Item {
    param([string]$Label, [string]$Value)
    Write-Line ("  {0,-12} {1}" -f $Label, $Value)
}

function Read-EnvFile {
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

function Resolve-PythonExe {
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

function Format-YamlScalar {
    param([string]$Value)
    if ($Value -match '^[A-Za-z0-9_\.\-/]+$') { return $Value }
    return "'" + ($Value -replace "'", "''") + "'"
}

function Get-Config {
    $cfg = Read-EnvFile
    $port = "8787"
    if ($cfg["CODEBUDDY2API_PORT"]) { $port = $cfg["CODEBUDDY2API_PORT"] }
    $script:BaseUrl = "http://127.0.0.1:$port"
    $script:ApiKey = $cfg["CODEBUDDY2API_KEY"]
    return $cfg
}

function Test-Gateway {
    try {
        Invoke-RestMethod "$BaseUrl/health" -TimeoutSec 6 -Proxy $null | Out-Null
        return $true
    } catch {
        return $false
    }
}

function Get-PatchPath {
    param([string]$Name)
    $root = Join-Path $DshHome "profiles"
    if (-not (Test-Path $root)) { return $null }
    $dir = Join-Path $root $Name
    if (-not (Test-Path $dir)) {
        $available = @(Get-ChildItem $root -Directory -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name)
        if ($available.Count -eq 1) { $dir = Join-Path $root $available[0] }
        else { return $null }
    }
    $file = Join-Path $dir "cordis.patch.yml"
    if (Test-Path $file) { return $file }
    return $null
}

function Test-DshRunning {
    $p = @(Get-Process -Name "DSH NEXT" -ErrorAction SilentlyContinue)
    return , $p
}

# ---------------------------------------------------------------- 网关状态

function Get-GatewayStatus {
    $up = Test-Gateway
    $procId = $null
    try {
        $conn = Get-NetTCPConnection -LocalPort ([int]($BaseUrl -replace '.*:', '')) -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($conn) { $procId = $conn.OwningProcess }
    } catch { }
    return [pscustomobject]@{ Up = $up; Pid = $procId }
}

# ---------------------------------------------------------------- 模型目录

function Get-Catalog {
    if (-not $ApiKey) { throw "没有可用的密钥（.env 里 CODEBUDDY2API_KEY）" }
    $r = Invoke-RestMethod "$BaseUrl/v1/models" -Headers @{ Authorization = "Bearer $ApiKey" } -TimeoutSec 40 -Proxy $null
    $map = @{}
    foreach ($d in $r.data) {
        $e = $null
        if ($d.metadata_by_profile) {
            $p = $d.metadata_by_profile.PSObject.Properties | Select-Object -First 1
            if ($p) { $e = @($p.Value)[0] }
        }
        $efforts = @()
        $defEffort = ""
        $defCw = 0
        $maxIn = 0
        $maxOut = 0
        $canDisable = $false
        if ($e) {
            if ($e.reasoning) {
                if ($e.reasoning.supportedEfforts) {
                    $efforts = @($e.reasoning.supportedEfforts | Where-Object { $ValidLevels -contains $_ })
                }
                if ($e.reasoning.defaultEffort) { $defEffort = [string]$e.reasoning.defaultEffort }
                if ($e.reasoning.canDisableThinking -eq $true) { $canDisable = $true }
            }
            if ($e.contextWindow) {
                if ($e.contextWindow.defaultLength) { $defCw = [long]$e.contextWindow.defaultLength }
            }
            if ($e.maxInputTokens) { $maxIn = [long]$e.maxInputTokens }
            if ($e.maxOutputTokens) { $maxOut = [long]$e.maxOutputTokens }
        }
        $map[[string]$d.id] = [pscustomobject]@{
            Efforts    = $efforts
            DefEffort  = $defEffort
            DefCw      = $defCw
            MaxIn      = $maxIn
            MaxOut     = $maxOut
            CanDisable = $canDisable
        }
    }
    return $map
}

# ---------------------------------------------------------------- 读写 patch

function Read-Patch {
    param([string]$Path)
    return @([System.IO.File]::ReadAllLines($Path, [System.Text.Encoding]::UTF8))
}

function Find-WbBlock {
    <# 返回 @{ ModelsIndex; ModelsIndent; EndIndex; IdIndent } #>
    param([string[]]$Lines)

    $entry = -1
    for ($i = 0; $i -lt $Lines.Count; $i++) {
        if ($Lines[$i] -match '^\s*-\s*id:\s*llm-pi-ai\s*$') { $entry = $i; break }
    }
    if ($entry -lt 0) { return $null }

    $mIdx = -1
    $mIndent = 8
    for ($i = $entry + 1; $i -lt $Lines.Count; $i++) {
        $line = $Lines[$i]
        if ($line.Trim() -eq '') { continue }
        $ind = $line.Length - $line.TrimStart().Length
        if ($ind -le ($Lines[$entry].Length - $Lines[$entry].TrimStart().Length)) {
            if ($line -match '^\s*-\s*id:') { break }
        }
        if ($line -match '^(\s*)models:\s*$') { $mIdx = $i; $mIndent = $Matches[1].Length; break }
    }
    if ($mIdx -lt 0) { return $null }

    $end = $Lines.Count
    for ($i = $mIdx + 1; $i -lt $Lines.Count; $i++) {
        $line = $Lines[$i]
        if ($line.Trim() -eq '') { continue }
        $ind = $line.Length - $line.TrimStart().Length
        if ($ind -le $mIndent) { $end = $i; break }
    }

    return [pscustomobject]@{
        EntryIndex   = $entry
        ModelsIndex  = $mIdx
        ModelsIndent = $mIndent
        EndIndex     = $end
    }
}

function Read-ExistingModels {
    <# 从 patch 里读出当前 models 顺序与 name #>
    param([string[]]$Lines, $Block)
    $list = New-Object System.Collections.ArrayList
    $idIndent = $Block.ModelsIndent + 2
    for ($i = $Block.ModelsIndex + 1; $i -lt $Block.EndIndex; $i++) {
        $line = $Lines[$i]
        if ($line -match '^(\s*)-\s+id:\s*(.+?)\s*$') {
            $ind = $Matches[1].Length
            if ($ind -eq $idIndent) {
                [void]$list.Add([pscustomobject]@{ Id = $Matches[2].Trim("'").Trim('"'); Name = $Matches[2].Trim("'").Trim('"') })
            }
        } elseif ($line -match '^(\s*)name:\s*(.+?)\s*$' -and $list.Count -gt 0) {
            $ind = $Matches[1].Length
            if ($ind -gt $idIndent) {
                $list[$list.Count - 1].Name = $Matches[2].Trim("'").Trim('"')
            }
        }
    }
    return $list
}

function Build-ModelsBlock {
    param($Existing, $Catalog, [int]$Indent, [string]$CtxMode, [string]$EffortFilter, [bool]$KeepExistingOnly = $true)

    $out = New-Object System.Collections.Generic.List[string]
    $pad = " " * $Indent
    $out.Add($pad + "models:")

    $wanted = @()
    if ($EffortFilter) {
        $wanted = @($EffortFilter -split '[,/\s]+' | Where-Object { $_ } | ForEach-Object { $_.ToLowerInvariant() })
    }

    $itemPad = " " * ($Indent + 2)
    $fieldPad = " " * ($Indent + 4)
    $subPad = " " * ($Indent + 6)

    foreach ($m in $Existing) {
        $cap = $Catalog[$m.Id]
        $cw = 0
        $maxOut = 0
        $efforts = @()

        if ($cap) {
            if ($CtxMode -eq "max") {
                if ($cap.MaxIn -gt 0) { $cw = $cap.MaxIn } elseif ($cap.DefCw -gt 0) { $cw = $cap.DefCw }
            } elseif ($CtxMode -eq "default" -or -not $CtxMode) {
                if ($cap.DefCw -gt 0) { $cw = $cap.DefCw } elseif ($cap.MaxIn -gt 0) { $cw = $cap.MaxIn }
            } else {
                $cw = [long]($CtxMode -replace '[^0-9]', '')
            }
            if ($cap.MaxOut -gt 0) { $maxOut = $cap.MaxOut }
            $efforts = @($cap.Efforts)
            if ($wanted.Count -gt 0) {
                $efforts = @($efforts | Where-Object { $wanted -contains $_.ToLowerInvariant() })
            }
            # 只有一档时不值得占 UI，跳过
            if ($efforts.Count -lt 2) { $efforts = @() }
        }

        $out.Add($itemPad + "- id: " + (Format-YamlScalar $m.Id))
        if ($m.Name -and $m.Name -ne $m.Id) {
            $out.Add($fieldPad + "name: " + (Format-YamlScalar $m.Name))
        } else {
            $out.Add($fieldPad + "name: " + (Format-YamlScalar $m.Id))
        }
        if ($cw -gt 0) { $out.Add($fieldPad + "contextWindow: " + $cw) }
        if ($maxOut -gt 0) { $out.Add($fieldPad + "maxTokens: " + $maxOut) }
        if ($efforts.Count -gt 0) {
            $out.Add($fieldPad + "reasoningEfforts:")
            foreach ($lvl in $ValidLevels) {
                if ($efforts -contains $lvl) {
                    $out.Add($subPad + $lvl + ": " + $lvl)
                }
            }
        }
    }
    return , $out.ToArray()
}

function Test-PatchSyntax {
    param([string]$Path)
    $py = Resolve-PythonExe
    if (-not $py) { return $null }
    $code = "import sys,json,yaml" +
    ";d=yaml.safe_load(open(sys.argv[1],encoding='utf-8'))" +
    ";rows=[x for x in d if isinstance(x,dict) and x.get('id')=='llm-pi-ai']" +
    ";p=rows[0]['config']['providers']['wb']" +
    ";ms=p['models']" +
    ";print(json.dumps({'n':len(ms),'efforts':sum(1 for m in ms if m.get('reasoningEfforts')),'cw':sum(1 for m in ms if m.get('contextWindow')),'mt':sum(1 for m in ms if m.get('maxTokens'))}))"
    $r = & $py -c $code $Path 2>&1
    if ($LASTEXITCODE -ne 0) { return [pscustomobject]@{ Ok = $false; Message = ($r -join " ") } }
    return [pscustomobject]@{ Ok = $true; Message = ([string]$r).Trim() }
}

# ---------------------------------------------------------------- 命令：用量

function Invoke-Usage {
    param([int]$DaysBack)
    $script = Join-Path $PSScriptRoot "usage.ps1"
    if (-not (Test-Path $script)) {
        Write-Line "  没找到 usage.ps1，它在同目录下"
        return
    }
    & $script -Days $DaysBack
}

# ---------------------------------------------------------------- 命令：show

function Invoke-Show {
    $path = Get-PatchPath $Profile
    if (-not $path) { Write-Line "  找不到 dsh 的 cordis.patch.yml（profile=$Profile）"; return }
    $lines = Read-Patch $path
    $block = Find-WbBlock $lines
    if (-not $block) { Write-Line "  patch 里没有 llm-pi-ai 条目"; return }

    $models = Read-ExistingModels $lines $block

    # 逐行扫字段
    $rows = New-Object System.Collections.ArrayList
    $cur = $null
    for ($i = $block.ModelsIndex + 1; $i -lt $block.EndIndex; $i++) {
        $line = $lines[$i]
        if ($line -match '^\s*-\s+id:\s*(.+?)\s*$') {
            if ($cur) { [void]$rows.Add($cur) }
            $cur = [pscustomobject]@{ Id = $Matches[1].Trim("'"); Cw = ""; Mt = ""; Eff = "" }
        } elseif ($cur) {
            if ($line -match '^\s*contextWindow:\s*(\d+)') { $cur.Cw = $Matches[1] }
            elseif ($line -match '^\s*maxTokens:\s*(\d+)') { $cur.Mt = $Matches[1] }
            elseif ($line -match '^\s*reasoningEfforts:\s*$') { $cur.Eff = "" }
            elseif ($line -match '^\s+(\w+):\s') {
                if ($cur.Eff -ne $null -and $line -match '^\s{14,}(\w+):') { $cur.Eff = ($cur.Eff + $Matches[1] + " ") }
            }
        }
    }
    if ($cur) { [void]$rows.Add($cur) }

    Write-Head "dsh 模型配置 · $Profile"
    $n = 0
    Write-Line ("  {0,-22} {1,10} {2,9}  {3}" -f "模型", "上下文", "输出上限", "思考强度")
    Write-Line ("  " + ("-" * 54))
    foreach ($r in $rows) {
        $cw = "-"
        if ($r.Cw) { $cw = "{0:N0}" -f [long]$r.Cw }
        $mt = "-"
        if ($r.Mt) { $mt = "{0:N0}" -f [long]$r.Mt }
        $eff = "-"
        if ($r.Eff) { $eff = $r.Eff.Trim() }
        Write-Line ("  {0,-22} {1,10} {2,9}  {3}" -f $r.Id, $cw, $mt, $eff)
        $n++
    }
    Write-Line ""
    Write-Line ("  共 {0} 个模型    文件 {1}" -f $n, $path)
    Write-Line ""
}

# ---------------------------------------------------------------- 命令：sync

function Invoke-Sync {
    $path = Get-PatchPath $Profile
    if (-not $path) { Write-Line "  找不到 dsh 的 cordis.patch.yml（profile=$Profile）"; return }

    $procs = Test-DshRunning
    if ($procs.Count -gt 0 -and -not $Force -and -not $DryRun) {
        Write-Line ""
        Write-Line ("  dsh 正在运行（{0} 个进程），现在写配置会被它覆盖。" -f $procs.Count)
        Write-Line "  请先完全退出 dsh（托盘也要退），再执行："
        Write-Line ""
        Write-Line "      .\wbtool.ps1 sync"
        Write-Line ""
        Write-Line "  确实要强写就加 -Force。"
        Write-Line ""
        return
    }

    if (-not (Test-Gateway)) {
        Write-Line ""
        Write-Line "  网关没在运行，读不到模型能力。先启动："
        Write-Line "      .\wbtool.ps1 start"
        Write-Line ""
        return
    }

    Write-Line "  正在读取模型目录…"
    $catalog = Get-Catalog

    $lines = Read-Patch $path
    $block = Find-WbBlock $lines
    if (-not $block) { Write-Line "  patch 里没有 llm-pi-ai 条目，先让 dsh 自己建好 provider 再来"; return }

    $existing = Read-ExistingModels $lines $block
    if ($existing.Count -eq 0) { Write-Line "  models 列表是空的"; return }

    $newBlock = Build-ModelsBlock -Existing $existing -Catalog $catalog -Indent $block.ModelsIndent -CtxMode $Context -EffortFilter $Effort

    if ($DryRun) {
        Write-Head "预览（未写入）"
        foreach ($l in $newBlock) { Write-Line $l }
        Write-Line ""
        Write-Line "  加 -DryRun 只预览。确认无误后去掉参数再跑一次。"
        Write-Line ""
        return
    }

    # 备份
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $bak = "$path.$stamp.bak"
    Copy-Item $path $bak -Force

    # 拼接
    $head = @()
    if ($block.ModelsIndex -gt 0) { $head = $lines[0..($block.ModelsIndex - 1)] }
    $tail = @()
    if ($block.EndIndex -lt $lines.Count) { $tail = $lines[$block.EndIndex..($lines.Count - 1)] }

    $merged = @()
    $merged += $head
    $merged += $newBlock
    $merged += $tail

    $text = ($merged -join "`n") + "`n"
    [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))

    # 校验
    $check = Test-PatchSyntax $path
    Write-Head "已写入 dsh 配置"
    Write-Item "文件" $path
    Write-Item "备份" (Split-Path $bak -Leaf)
    Write-Item "模型数" ([string]$existing.Count)

    if ($null -eq $check) {
        Write-Line ""
        Write-Line "  没找到 Python，跳过了结构校验。"
        Write-Line "  建议打开 dsh 看一眼模型能不能用。"
    } elseif ($check.Ok) {
        $j = $check.Message | ConvertFrom-Json
        Write-Item "带强度档" ([string]$j.efforts)
        Write-Item "带上下文" ([string]$j.cw)
        Write-Item "带输出上限" ([string]$j.mt)
        Write-Line ""
        Write-Line "  结构校验通过。现在启动 dsh，模型菜单里就有思考强度了。"
    } else {
        Write-Line ""
        Write-Line "  结构校验没通过："
        Write-Line ("    " + $check.Message)
        Write-Line ""
        Write-Line ("  回滚： copy `"$bak`" `"$path`"")
    }
    Write-Line ""
}

# ---------------------------------------------------------------- 命令：status

function Invoke-Status {
    $gw = Get-GatewayStatus
    $procs = Test-DshRunning
    $path = Get-PatchPath $Profile

    Write-Head "运行状态"
    $gwText = "未运行"
    if ($gw.Up) { $gwText = "运行中（PID $($gw.Pid)）" }
    Write-Item "网关" ("$BaseUrl  " + $gwText)
    Write-Item "dsh" $(if ($procs.Count -gt 0) { "运行中（$($procs.Count) 个进程）" } else { "未运行" })
    Write-Item "配置文件" $(if ($path) { $path } else { "未找到" })

    $task = $null
    try { $task = Get-ScheduledTask -TaskName "WorkBuddy Gateway" -ErrorAction SilentlyContinue } catch { }
    Write-Item "开机自启" $(if ($task) { "已开启" } else { "未开启" })

    if ($gw.Up) {
        try {
            $bill = Invoke-RestMethod "$BaseUrl/v1/dashboard/billing/subscription" -Headers @{ Authorization = "Bearer $ApiKey" } -TimeoutSec 15 -Proxy $null
            Write-Item "剩余积分" ("{0:N2}  约 ¥{1:N2}" -f [double]$bill.codebuddy_credits_remaining, [double]$bill.codebuddy_balance_cny)
        } catch { }
    }
    Write-Line ""
}

# ---------------------------------------------------------------- 命令：进程

function Invoke-StartGateway {
    $gw = Get-GatewayStatus
    if ($gw.Up) { Write-Line "  网关已经在跑了（PID $($gw.Pid)）"; return }
    $script = Join-Path $PSScriptRoot "start.ps1"
    if (-not (Test-Path $script)) { Write-Line "  没找到 start.ps1"; return }
    & $script
}

function Invoke-StopGateway {
    $gw = Get-GatewayStatus
    if (-not $gw.Up) { Write-Line "  网关没在跑"; return }
    if (-not $gw.Pid) { Write-Line "  找不到监听进程"; return }
    Write-Line ("  正在停止 PID " + $gw.Pid + " …")
    Stop-Process -Id $gw.Pid -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 800
    if (Test-Gateway) { Write-Line "  还在响应，可能有多实例，用 netstat 查一下" }
    else { Write-Line "  已停止" }
}

# ---------------------------------------------------------------- 命令：自启

$TaskName = "WorkBuddy Gateway"

function Invoke-Autostart {
    param([string]$Mode)
    if ($Mode -eq "on") {
        $script = Join-Path $PSScriptRoot "start.ps1"
        $action = New-ScheduledTaskAction -Execute "powershell.exe" `
            -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
        try {
            Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Description "WorkBuddy 反向代理网关（开机自启）" -Force | Out-Null
            Write-Line "  已开启开机自启（计划任务：$TaskName）"
            Write-Line "  下次登录 Windows 会自动起网关。"
        } catch {
            Write-Line ("  设置失败：" + $_.Exception.Message)
            Write-Line "  可能需要在「任务计划程序」里手动允许，或用管理员身份运行一次。"
        }
    } elseif ($Mode -eq "off") {
        try {
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
            Write-Line "  已关闭开机自启"
        } catch {
            Write-Line "  本来就没开启"
        }
    } else {
        $task = $null
        try { $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch { }
        if ($task) { Write-Line "  开机自启：已开启" } else { Write-Line "  开机自启：未开启" }
        Write-Line "  开启： .\wbtool.ps1 autostart on"
        Write-Line "  关闭： .\wbtool.ps1 autostart off"
    }
}

# ---------------------------------------------------------------- 菜单

function Show-Menu {
    while ($true) {
        Get-Config | Out-Null
        $gw = Get-GatewayStatus
        $procs = Test-DshRunning

        Write-Line ""
        Write-Line "  ┌────────────────────────────────────────────┐"
        Write-Line "  │  WorkBuddy 网关 · dsh 模型配置             │"
        Write-Line "  └────────────────────────────────────────────┘"
        $state = "未运行"
        if ($gw.Up) { $state = "运行中" }
        $dstate = "关"
        if ($procs.Count -gt 0) { $dstate = "开" }
        Write-Line ("   网关 {0}    dsh {1}    {2}" -f $state, $dstate, $BaseUrl)
        Write-Line ""
        Write-Line "   1   查用量（WorkBuddy 额度）"
        Write-Line "   2   同步模型能力到 dsh（思考强度 / 上下文）"
        Write-Line "   3   查看 dsh 当前模型配置"
        Write-Line "   4   启动网关"
        Write-Line "   5   停止网关"
        Write-Line "   6   开机自启 开/关"
        Write-Line "   0   退出"
        Write-Line ""
        $choice = Read-Host "  选一个"

        switch ($choice.Trim()) {
            "1" {
                $d = Read-Host "  几天？（回车=今天）"
                $n = 1
                if ($d -match '^\d+$') { $n = [int]$d }
                Invoke-Usage -DaysBack $n
                Write-Line ""
                Read-Host "  回车继续" | Out-Null
            }
            "2" {
                Write-Line ""
                Write-Line "  上下文窗口："
                Write-Line "    d  用上游默认档（推荐，稳）"
                Write-Line "    m  用模型上限（跑满，可能撞上游限制）"
                Write-Line "    n  指定数字，例如 600000"
                $c = Read-Host "  选（回车=d）"
                $ctx = "default"
                if ($c -match '^\d+$') { $ctx = $c }
                elseif ($c -eq "m") { $ctx = "max" }
                $script:Context = $ctx
                Invoke-Sync
                Read-Host "  回车继续" | Out-Null
            }
            "3" { Invoke-Show; Read-Host "  回车继续" | Out-Null }
            "4" { Invoke-StartGateway; Read-Host "  回车继续" | Out-Null }
            "5" { Invoke-StopGateway; Read-Host "  回车继续" | Out-Null }
            "6" {
                $t = $null
                try { $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch { }
                if ($t) { Invoke-Autostart "off" } else { Invoke-Autostart "on" }
                Read-Host "  回车继续" | Out-Null
            }
            "0" { return }
            "" { }
            default { Write-Line "  没有这个选项" }
        }
    }
}

# ---------------------------------------------------------------- 入口

Get-Config | Out-Null

switch ($Command.ToLowerInvariant()) {
    "" { Show-Menu }
    "menu" { Show-Menu }
    "usage" {
        $n = $Days
        if ($Arg -match '^\d+$') { $n = [int]$Arg }
        Invoke-Usage -DaysBack $n
    }
    "show" { Invoke-Show }
    "sync" { Invoke-Sync }
    "status" { Invoke-Status }
    "start" { Invoke-StartGateway }
    "stop" { Invoke-StopGateway }
    "autostart" { Invoke-Autostart $Arg }
    "help" { Get-Help $PSCommandPath -Detailed }
    default {
        Write-Line ""
        Write-Line ("  不认识的命令：" + $Command)
        Write-Line "  可用： menu | usage | show | sync | status | start | stop | autostart"
        Write-Line ""
    }
}
