Push-Location (Split-Path $PSScriptRoot -Parent)
try { npm.cmd --prefix frontend run start } finally { Pop-Location }
exit $LASTEXITCODE
