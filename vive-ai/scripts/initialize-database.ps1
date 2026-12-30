Push-Location (Split-Path $PSScriptRoot -Parent)
try { .venv/Scripts/python.exe -m alembic -c backend/alembic.ini upgrade head } finally { Pop-Location }
exit $LASTEXITCODE
