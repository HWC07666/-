<#
.SYNOPSIS
    One-click release builder for 摸鱼台球: builds 摸鱼台球.exe, copies to Desktop,
    generates dist\MoyuBilliards.exe + update.json with exact SHA-256 for GitHub Releases.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\tools\publish_release.ps1 -Notes "新增xxx功能"
#>
param(
    [string]$Notes = '',
    [switch]$OpenReleasePage
)

$repoDir = Split-Path -Parent $PSScriptRoot
Set-Location $repoDir
$py = Join-Path $repoDir '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) {
    $py = 'python'
}

$ver = (& $py -c 'import dib; print(dib.__version__)').Trim()
if ($LASTEXITCODE -ne 0 -or -not $ver) {
    Write-Error 'Failed to read version from dib/__init__.py'
    exit 1
}

$owner = (& $py -c 'from dib import config; print(config.GITHUB_OWNER)').Trim()
$repo  = (& $py -c 'from dib import config; print(config.GITHUB_REPO)').Trim()
if (-not $Notes) {
    $Notes = (& $py -c 'from dib.autoupdate import RELEASE_NOTES_CURRENT; print(RELEASE_NOTES_CURRENT)').Trim()
}

$vfile = Join-Path $repoDir 'build\version_info.txt'
& $py -X utf8 (Join-Path $repoDir 'tools\gen_version_info.py') --version $ver --output $vfile
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$env:DIB_VERSION = $ver
$env:DIB_VERSION_INFO_FILE = $vfile
& $py -m PyInstaller --noconfirm --distpath (Join-Path $repoDir 'dist') --workpath (Join-Path $repoDir 'build\pyinstaller') (Join-Path $repoDir 'DesktopIconBilliards.spec')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$exe = Join-Path $repoDir 'dist\摸鱼台球.exe'
& icacls.exe $exe /setintegritylevel M | Out-Null

$assetExe = Join-Path $repoDir 'dist\MoyuBilliards.exe'
Copy-Item -Path $exe -Destination $assetExe -Force
& icacls.exe $assetExe /setintegritylevel M | Out-Null

$desktop = [Environment]::GetFolderPath('Desktop')
$desktopExe = Join-Path $desktop '摸鱼台球.exe'
Copy-Item -Path $exe -Destination $desktopExe -Force
& icacls.exe $desktopExe /setintegritylevel M | Out-Null

$size = (Get-Item $assetExe).Length
$sha256 = (Get-FileHash $assetExe -Algorithm SHA256).Hash.ToUpper()
$today = Get-Date -Format 'yyyy-MM-dd'
$dlUrl = "https://github.com/$owner/$repo/releases/download/v$ver/MoyuBilliards.exe"

$manifest = [ordered]@{
    version      = $ver
    download_url = $dlUrl
    sha256       = $sha256
    size         = $size
    date         = $today
    notes        = $Notes
}
$jsonText = $manifest | ConvertTo-Json -Depth 4
$updateJsonPath = Join-Path $repoDir 'update.json'
[System.IO.File]::WriteAllText($updateJsonPath, $jsonText + "`n", (New-Object System.Text.UTF8Encoding($false)))

Write-Output "=== BUILD & MANIFEST READY ==="
Write-Output "Version    : v$ver"
Write-Output "Desktop EXE: $desktopExe"
Write-Output "Release EXE: $assetExe"
Write-Output "Update JSON: $updateJsonPath"
Write-Output "Size       : $size bytes"
Write-Output "SHA-256    : $sha256"
Write-Output "Release URL: https://github.com/$owner/$repo/releases/new?tag=v$ver&title=v$ver"

if ($OpenReleasePage) {
    Start-Process "https://github.com/$owner/$repo/releases/new?tag=v$ver&title=v$ver"
}
