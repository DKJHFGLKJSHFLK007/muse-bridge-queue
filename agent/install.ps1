# Muse Windows 直驱桥 — 一键安装脚本 v1.0.0
# 在 my-windows-pc 真机上跑：右键用 PowerShell 运行，或：
#   powershell -ExecutionPolicy Bypass -File install.ps1 -QueueUrl <队列地址>
# 作用：建目录、检查 Python、生成随机 Token 写 config.json、设开机自启计划任务。
# 免管理员优先：计划任务建在当前用户下，不提权。Token 只在本机落盘一次，
# 屏幕上只打印一次，请立即抄下并填到云函数环境变量 BRIDGE_TOKEN 里。
# 已存在 config.json 且未传 -Token / -Force 时，保留原 Token，不覆盖。
param(
    [string]$QueueUrl = "https://<你的 CloudBase 函数地址>",
    [string]$Token = "",
    [switch]$Force,
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"
$BridgeDir = Join-Path $env:USERPROFILE "muse-bridge"
$WorkDir = Join-Path $BridgeDir "workdir"
$ConfigPath = Join-Path $BridgeDir "config.json"
$AgentPath = Join-Path $PSScriptRoot "agent.py"
$TaskName = "MuseBridgeAgent"

Write-Host "Muse Windows 直驱桥 v1.0.0 安装"
Write-Host "目录：$BridgeDir"

if ($WhatIf) {
    Write-Host "[WhatIf] 将创建目录 $BridgeDir / $WorkDir"
    Write-Host "[WhatIf] 将检查 Python，写入 $ConfigPath，注册计划任务 $TaskName"
    exit 0
}

# 1. 检查 Python 3.8+
$py = $null
foreach ($cmd in @("py", "python")) {
    $found = Get-Command $cmd -ErrorAction SilentlyContinue
    if ($found) { $py = $found.Source; break }  # 绝对路径：计划任务启动时不加载用户 PATH，相对命令会报 0x80070002
}
if (-not $py) {
    Write-Error "未找到 Python。请先到 python.org 安装 Python 3.8+（安装时勾选 Add Python to PATH），再重跑本脚本。"
    exit 1
}
$pyVersion = & $py --version 2>&1
Write-Host "Python：$pyVersion（$py）"

# 2. 建目录
New-Item -ItemType Directory -Force -Path $BridgeDir, $WorkDir | Out-Null
if (-not (Test-Path $AgentPath)) {
    Write-Error "找不到 agent.py（期望在 $AgentPath）。请把 bridge 整个文件夹先拷到本机再跑安装。"
    exit 1
}
Copy-Item $AgentPath (Join-Path $BridgeDir "agent.py") -Force

# 3. Token：已有且未强制重建则保留；否则生成 32 字符随机串
$existingToken = ""
if ((Test-Path $ConfigPath) -and -not $Force -and -not $Token) {
    $existing = Get-Content $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $existingToken = $existing.token
}
if ($Token) {
    $finalToken = $Token
    Write-Host "使用传入的 Token。"
} elseif ($existingToken) {
    $finalToken = $existingToken
    Write-Host "保留 config.json 里的原 Token（未重建）。"
} else {
    $chars = ([char[]]([char]'a'..[char]'z' + [char]'A'..[char]'Z' + [char]'0'..[char]'9'))
    $finalToken = -join ((1..32) | ForEach-Object { $chars[(Get-Random -Maximum $chars.Count)] })
    Write-Host ""
    Write-Host "===== 新 Token（只显示这一次，请立即抄下）====="
    Write-Host $finalToken
    Write-Host "把它填进云函数环境变量 BRIDGE_TOKEN，再填进 Muse 侧 submit.py / 控制台。"
    Write-Host "================================================"
    Write-Host ""
}

$config = [ordered]@{
    queue_base_url       = $QueueUrl
    token                = $finalToken
    workdir              = "%USERPROFILE%\muse-bridge\workdir"
    poll_interval_seconds = 5
    agent_id             = $env:COMPUTERNAME
    codex_path           = "codex"
    worktree_roots       = @("%USERPROFILE%")
}
[System.IO.File]::WriteAllText($ConfigPath, ($config | ConvertTo-Json -Depth 4), (New-Object System.Text.UTF8Encoding($false)))
Write-Host "已写 $ConfigPath"

# 4. 开机自启计划任务（当前用户，免管理员）
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$BridgeDir\agent.py`" --config `"$ConfigPath`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit 0
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
try {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
        -Settings $settings -Principal $principal -Force | Out-Null
    Write-Host "已注册开机自启计划任务：$TaskName（登录后自动启动 Agent）"
} catch {
    Write-Warning "注册计划任务失败：$($_.Exception.Message)"
    Write-Warning "可先手动跑一次验证：$py `"$BridgeDir\agent.py`" --config `"$ConfigPath`" --rounds 12"
}

Write-Host ""
Write-Host "安装完成。下一步（见 HANDOVER.md）："
Write-Host " 1) 把上面那个 Token 填进云函数环境变量 BRIDGE_TOKEN。"
Write-Host " 2) 把 -QueueUrl 换成真实的 CloudBase 函数地址后重跑一次，或直接改 config.json 里的 queue_base_url。"
Write-Host " 3) 手动启动一次验证：Start-ScheduledTask -TaskName $TaskName"
Write-Host "    或在终端跑：$py `"$BridgeDir\agent.py`" --config `"$ConfigPath`" --rounds 12"
