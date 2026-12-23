# Muse Windows 直驱桥 — 卸载脚本 v1.0.0
# 在 my-windows-pc 真机上跑：powershell -ExecutionPolicy Bypass -File uninstall.ps1
# 作用：停掉并删除开机自启计划任务 MuseBridgeAgent，删除 config.json（含 Token）。
# 默认保留 workdir 里的文件；加 -RemoveData 才连 workdir 一起删。
param(
    [switch]$RemoveData,
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"
$BridgeDir = Join-Path $env:USERPROFILE "muse-bridge"
$TaskName = "MuseBridgeAgent"

Write-Host "Muse Windows 直驱桥 v1.0.0 卸载"

if ($WhatIf) {
    Write-Host "[WhatIf] 将删除计划任务 $TaskName 与 $BridgeDir\config.json"
    if ($RemoveData) { Write-Host "[WhatIf] 将删除 $BridgeDir\workdir" }
    exit 0
}

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($task) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "已删除计划任务：$TaskName"
} else {
    Write-Host "计划任务 $TaskName 不存在，跳过。"
}

$config = Join-Path $BridgeDir "config.json"
if (Test-Path $config) {
    Remove-Item $config -Force
    Write-Host "已删除 $config（含 Token）"
}

if ($RemoveData) {
    $workdir = Join-Path $BridgeDir "workdir"
    if (Test-Path $workdir) {
        Remove-Item $workdir -Recurse -Force
        Write-Host "已删除 $workdir"
    }
} else {
    Write-Host "workdir 已保留。如需连文件一起删，重跑：uninstall.ps1 -RemoveData"
}

Write-Host "卸载完成。云端队列里已排队的任务不会自动消失；如需作废，改云函数环境变量 BRIDGE_TOKEN 即可让旧 Token 立即失效。"
