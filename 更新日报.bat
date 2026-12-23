@echo off
cd /d "%~dp0"
echo Updating PaperRadar in the background...
powershell -NoProfile -Command "Start-Process -FilePath '%~dp0PaperRadar.exe' -ArgumentList '--run','--quiet' -WorkingDirectory '%~dp0' -Wait"
echo.
echo Done. Open the PaperRadar desktop shortcut to view the daily digest.
pause
