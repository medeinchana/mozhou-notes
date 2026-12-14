param([switch]$Refresh, [switch]$Installer, [switch]$SplitInstaller)
$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot
$build = Join-Path $repo 'output/desktop-build'
$destination = Join-Path $repo 'output/Mozhou-win-x64'
if ($Refresh) {
    if (-not (Test-Path -LiteralPath "$destination/Mozhou.exe")) { throw "Missing Mozhou build: $destination" }
} elseif (Test-Path -LiteralPath $destination) { throw "Build destination already exists: $destination" }

function Copy-Tree($source, $target, $extra = @()) {
    if (-not (Test-Path -LiteralPath $source -PathType Container)) { throw "Missing directory: $source" }
    & robocopy $source $target /E /XJ /R:1 /W:1 /MT:8 /NFL /NDL /NJH /NJS /NP /XD __pycache__ /XF *.pyc *.log *.db *.db-wal *.db-shm .env .env.* @extra | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Copy failed: $source" }
}

$resources = Join-Path $destination 'resources'
$python = Join-Path $resources 'python'
$backend = Join-Path $resources 'backend'
Copy-Tree (Join-Path $repo 'skills/mozhou-notes') (Join-Path $resources 'skills/mozhou-notes')
if (-not $Refresh) {
    $venv = Join-Path $repo 'backend/.venv'
    $runtime = ((Get-Content (Join-Path $venv 'pyvenv.cfg') | Where-Object { $_ -match '^home\s*=' }) -split '=', 2)[1].Trim()
    Copy-Tree (Join-Path $build 'node_modules/electron/dist') $destination @('/XF', 'default_app.asar')
    Rename-Item -LiteralPath (Join-Path $destination 'electron.exe') -NewName 'Mozhou.exe'
    Rename-Item -LiteralPath (Join-Path $destination 'LICENSE') -NewName 'LICENSE.electron'
    Copy-Tree $runtime $python @('/XD', 'site-packages', 'Scripts', 'include', 'libs')
    Copy-Tree (Join-Path $venv 'Lib/site-packages') (Join-Path $python 'Lib/site-packages') @(
        '/XF', '*.lib', '*.exp', 'direct_url.json', '_virtualenv.pth', '_virtualenv.py',
        '/XD', 'PyInstaller', '_pyinstaller_hooks_contrib', '_pytest', 'pytest', "$venv\Lib\site-packages\torch\include"
    )
}
foreach ($name in @('app', 'events', 'tools', 'skills')) {
    Copy-Tree (Join-Path $repo "backend/$name") (Join-Path $backend $name)
}
Copy-Item -LiteralPath (Join-Path $repo 'backend/main.py'), (Join-Path $repo 'backend/ffmpeg_helper.py'), (Join-Path $PSScriptRoot 'server.py') -Destination $backend
if (Test-Path -LiteralPath (Join-Path $backend 'web')) {
    Remove-Item -LiteralPath (Join-Path $backend 'web') -Recurse -Force
}
Copy-Tree (Join-Path $repo 'BillNote_frontend_vue/dist') (Join-Path $backend 'web')
$shell = New-Item -ItemType Directory -Force -Path (Join-Path $resources 'app')
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'main.cjs'), (Join-Path $PSScriptRoot 'preload.cjs'), (Join-Path $PSScriptRoot 'package.json'), (Join-Path $PSScriptRoot 'mozhou.ico') -Destination $shell.FullName
$mediaTools = New-Item -ItemType Directory -Force -Path (Join-Path $resources 'ffmpeg')
foreach ($name in @('ffmpeg.exe', 'ffprobe.exe')) {
    Copy-Item -LiteralPath (Get-Command $name -CommandType Application | Select-Object -First 1).Source -Destination $mediaTools.FullName
}
$ffmpegRoot = Split-Path (Split-Path (Get-Command ffmpeg.exe -CommandType Application | Select-Object -First 1).Source)
Copy-Item -LiteralPath (Join-Path $ffmpegRoot 'LICENSE') -Destination (Join-Path $mediaTools.FullName 'LICENSE')
Copy-Item -LiteralPath (Join-Path $repo 'LICENSE'), (Join-Path $repo 'NOTICE.md') -Destination $destination
Copy-Item -LiteralPath (Join-Path $PSScriptRoot '使用说明.txt') -Destination $destination
& "$repo/backend/.venv/Scripts/python.exe" -c "import sys; from PyInstaller import config; from PyInstaller.utils.win32.icon import CopyIcons; config.CONF['workpath'] = sys.argv[1]; CopyIcons(sys.argv[2], sys.argv[3])" $build "$destination/Mozhou.exe" "$PSScriptRoot/mozhou.ico"
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply app icon' }
Write-Output $destination
if ($Installer -or $SplitInstaller) {
    $compiler = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6/ISCC.exe'
    $options = @('/Q')
    if ($SplitInstaller) { $options += '/DSplitInstaller' }
    & $compiler @options (Join-Path $PSScriptRoot 'mozhou.iss')
    if ($LASTEXITCODE -ne 0) { throw 'Installer build failed' }
}
exit 0
