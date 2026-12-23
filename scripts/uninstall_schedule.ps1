$ErrorActionPreference = 'Stop'
$taskName = 'PaperRadar Daily'
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Output "已删除计划任务：$taskName"
} else {
    Write-Output "没有找到计划任务：$taskName"
}

