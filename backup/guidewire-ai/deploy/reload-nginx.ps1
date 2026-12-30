$ErrorActionPreference = 'Stop'
$nginxPath = Join-Path $PSScriptRoot 'nginx'
$prefix = $nginxPath.Replace('\', '/') + '/'
& (Join-Path $nginxPath 'nginx.exe') -p $prefix -t
if ($LASTEXITCODE) { throw 'Nginx configuration test failed.' }
$task = 'Sesvive Nginx Reload'
$previousRun = (Get-ScheduledTaskInfo -TaskName $task).LastRunTime
Start-Sleep -Seconds 1
Start-ScheduledTask -TaskName $task
for ($attempt = 0; $attempt -lt 40; $attempt++) {
    $result = Get-ScheduledTaskInfo -TaskName $task
    if ($result.LastRunTime -gt $previousRun -and $result.LastTaskResult -ne 267009 -and
        (Get-ScheduledTask -TaskName $task).State -eq 'Ready') {
        if ($result.LastTaskResult) { throw "Nginx reload exited with $($result.LastTaskResult)." }
        return
    }
    Start-Sleep -Milliseconds 500
}
throw 'The Nginx reload task did not complete.'
