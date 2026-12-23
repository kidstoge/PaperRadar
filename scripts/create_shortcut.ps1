# 在当前用户桌面创建“PaperRadar”快捷方式
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$exe = Join-Path $root 'PaperRadar.exe'
if (-not (Test-Path -LiteralPath $exe)) {
    throw "客户端尚未构建：$exe。请先运行 scripts\build_client.ps1"
}
$desktop = [Environment]::GetFolderPath('Desktop')
$linkPath = Join-Path $desktop 'PaperRadar.lnk'

$ws = New-Object -ComObject WScript.Shell
$shortcut = $ws.CreateShortcut($linkPath)
$shortcut.TargetPath = $exe
$shortcut.Arguments = ''
$shortcut.WorkingDirectory = $root
$shortcut.IconLocation = $exe + ',0'
$shortcut.Description = 'PaperRadar · AI / 嵌入式 / FPGA 论文与开源项目日报'
$shortcut.WindowStyle = 1
$shortcut.Save()
Write-Output "已在桌面创建快捷方式：$linkPath"

