@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo The Guidewire AI Python environment is missing.
    exit /b 1
)

rem The proxy's default HTTP listener answers even when the apps are stopped.
curl.exe --noproxy "*" --silent --max-time 2 --output NUL http://127.0.0.1/
if errorlevel 1 (
    schtasks.exe /Run /TN "Sesvive Nginx"
    if errorlevel 1 (
        echo Could not start Nginx. Run this file as Administrator and check the Sesvive Nginx task.
        exit /b 1
    )
)

curl.exe --noproxy "*" --fail --silent --max-time 2 --output NUL http://127.0.0.1:8000/api/health
if errorlevel 1 start "Guidewire AI - port 8000" powershell.exe -NoProfile -NoExit -File "%~dp0start-ec2.ps1" -ReverseProxy -TrustProxyHeaders

curl.exe --noproxy "*" --fail --silent --max-time 2 --output NUL http://127.0.0.1:8002/api/ratebooks
if errorlevel 1 start "Rate Book Destination - port 8002" powershell.exe -NoProfile -NoExit -File "%~dp0start-ec2.ps1" -Destination -ReverseProxy -TrustProxyHeaders

echo Checking both local HTTPS routes...
call :check ai.sesvive.com
if errorlevel 1 exit /b 1
call :check dest.sesvive.com
exit /b %errorlevel%

:check
for /l %%A in (1,1,15) do (
    curl.exe --noproxy "*" --fail --silent --max-time 2 --resolve "%~1:443:127.0.0.1" --output NUL "https://%~1/"
    if not errorlevel 1 (
        echo Ready: https://%~1/
        exit /b 0
    )
    ping.exe -n 2 127.0.0.1 >NUL
)
echo https://%~1/ did not become ready. Check the app window and the Nginx error log.
exit /b 1
