@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "MOZHOU_SHORTCUT_ROOT=%~dp0"
powershell.exe -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$desktop = [Environment]::GetFolderPath('DesktopDirectory');" ^
  "$path = Join-Path $desktop '墨舟工作台.lnk';" ^
  "$launcher = Get-Item -LiteralPath (Join-Path $env:MOZHOU_SHORTCUT_ROOT 'start_local.bat');" ^
  "$icon = Get-Item -LiteralPath (Join-Path $env:MOZHOU_SHORTCUT_ROOT 'desktop\mozhou.ico');" ^
  "$link = (New-Object -ComObject WScript.Shell).CreateShortcut($path);" ^
  "if (Test-Path -LiteralPath $path) {" ^
  "  if ($link.TargetPath -eq $launcher.FullName -and !$link.Arguments) { exit 0 };" ^
  "  throw '已保留桌面上的同名快捷方式。如需新建，请先将原快捷方式改名。'" ^
  "};" ^
  "$link.TargetPath = $launcher.FullName;" ^
  "$link.WorkingDirectory = $launcher.DirectoryName;" ^
  "$link.IconLocation = $icon.FullName + ',0';" ^
  "$link.Description = '启动墨舟笔记，在默认浏览器打开工作台';" ^
  "$link.WindowStyle = 7;" ^
  "$link.Save()"
if errorlevel 1 (
    pause
    exit /b 1
)
echo 桌面上的「墨舟工作台」已就绪。
