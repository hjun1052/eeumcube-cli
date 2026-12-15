$ErrorActionPreference = "Stop"

$RepoUrl = "https://github.com/hjun1052/eeumcube-cli.git"
$InstallDir = if ($env:EEUM_INSTALL_DIR) { $env:EEUM_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA "eeumcube-cli" }
$BinDir = Join-Path $InstallDir "bin"

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Error "Python 3.9+ 가 필요합니다."
    exit 1
}

if (Test-Path (Join-Path $InstallDir ".git")) {
    git -C $InstallDir pull --ff-only
} else {
    git clone --depth 1 $RepoUrl $InstallDir
}

$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($UserPath -notlike "*$BinDir*") {
    [Environment]::SetEnvironmentVariable("Path", "$UserPath;$BinDir", "User")
    Write-Host "PATH에 $BinDir 을 추가했습니다. 새 터미널을 열면 'eeum' 명령을 바로 사용할 수 있습니다."
}

& (Join-Path $BinDir "eeum.cmd") --version
