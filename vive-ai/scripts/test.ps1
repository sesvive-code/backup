param([switch]$Live)
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    if ($Live) { $env:SESVIVE_LIVE_TESTS='1' }
    .venv/Scripts/python.exe -m pytest backend/tests -q
    if ($LASTEXITCODE -ne 0) { throw 'Backend tests failed.' }
    npm.cmd --prefix frontend run test:unit
    if ($LASTEXITCODE -ne 0) { throw 'Angular unit tests failed.' }
    npm.cmd --prefix frontend test
} finally { Pop-Location }
exit $LASTEXITCODE
