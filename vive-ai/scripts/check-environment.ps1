Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    node --version
    $env:PYTHONPATH='backend'
    .venv/Scripts/python.exe -m app.diagnose
} finally { Pop-Location }
exit $LASTEXITCODE
