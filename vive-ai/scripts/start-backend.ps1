Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    $env:PYTHONPATH='backend'
    .venv/Scripts/python.exe -m app.launch
} finally { Pop-Location }
exit $LASTEXITCODE
