$ErrorActionPreference = 'Stop'
$taskName = 'Sesvive Nginx'
$nginxPath = Join-Path $env:ProgramFiles 'SesviveProxy\nginx\nginx.exe'
$backends = @{
    8000 = 'guidewire.api:app'
    8002 = 'guidewire.ratebook_destination:app'
}

try {
    $identity = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run stop-all.bat as Administrator to stop the Nginx task.'
    }

    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($task -and $task.State -eq 'Running') {
        Stop-ScheduledTask -TaskName $taskName
    }
    # A Windows Nginx worker can outlive the scheduled master process.
    Get-Process -Name nginx -ErrorAction SilentlyContinue |
        Where-Object Path -EQ $nginxPath |
        Stop-Process

    foreach ($port in @(8000, 8002)) {
        $listeners = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
        foreach ($processId in ($listeners.OwningProcess | Select-Object -Unique)) {
            $process = Get-CimInstance Win32_Process -Filter "ProcessId=$processId"
            $module = [regex]::Escape($backends[$port])
            if ($process.CommandLine -match "(?:^|\s)-m\s+uvicorn\s+$module(?:\s|$)") {
                Stop-Process -Id $processId
            }
        }
    }

    $remaining = Get-NetTCPConnection -State Listen -LocalPort 80,443,8000,8002 -ErrorAction SilentlyContinue
    if ($remaining) {
        $remaining | Select-Object LocalAddress, LocalPort, OwningProcess | Format-Table | Out-Host
        throw 'Some ports still have listeners. Check the processes listed above before stopping them.'
    }
    Write-Host 'Nginx and both application backends are stopped.'
} catch {
    Write-Host $_.Exception.Message
    exit 1
}
