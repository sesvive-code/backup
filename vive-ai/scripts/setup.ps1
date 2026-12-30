param([string]$Python='python')
$ErrorActionPreference='Stop'
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    if (!(Test-Path .venv/Scripts/python.exe)) {
        & $Python -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.12 or pass its path with -Python.' }
    }
    .venv/Scripts/python.exe -m pip --cache-dir .cache/pip install -r backend/requirements.lock
    if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed.' }
    npm.cmd --prefix frontend ci --cache .cache/npm
    if ($LASTEXITCODE -ne 0) { throw 'Angular dependency installation failed.' }
    if (!(Test-Path backend/.env)) { .venv/Scripts/python.exe scripts/create_local_env.py }
} finally { Pop-Location }
