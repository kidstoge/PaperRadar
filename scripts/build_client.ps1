# 构建独立桌面客户端（单文件 exe）
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$pyinstaller = Join-Path $root '.venv\Scripts\pyinstaller.exe'
$icon = Join-Path $root 'static\icon.ico'

& $pyinstaller --noconfirm --clean --onefile --windowed `
  --name PaperRadar `
  --icon $icon `
  --add-data "templates;templates" `
  --add-data "static;static" `
  --add-data "config;config" `
  --collect-all webview `
  --collect-all pythonnet `
  --collect-all clr_loader `
  --hidden-import webview.platforms.edgechromium `
  --hidden-import webview.platforms.winforms `
  client.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败，退出码 $LASTEXITCODE" }

$built = Join-Path $root 'dist\PaperRadar.exe'
if (-not (Test-Path $built)) { throw "没有找到构建产物：$built" }
$target = Join-Path $root 'PaperRadar.exe'
Copy-Item -LiteralPath $built -Destination $target -Force
Write-Output "已生成客户端：$target"



