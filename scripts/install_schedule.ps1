# 注册每日 08:30 的 Windows 计划任务：静默抓取并生成当日日报
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$exe = Join-Path $root 'PaperRadar.exe'
if (-not (Test-Path -LiteralPath $exe)) {
    throw "客户端尚未构建：$exe。请先运行 scripts\build_client.ps1"
}
$taskName = 'PaperRadar Daily'
$at = '08:30'

$action = New-ScheduledTaskAction -Execute $exe -Argument '--run --quiet' -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At $at
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Description 'PaperRadar：抓取公众号中的论文与开源项目并生成每日摘要' -Force | Out-Null
Write-Output "已注册/更新计划任务：$taskName（每天 $at）"


