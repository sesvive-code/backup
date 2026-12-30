param(
    [Parameter(Mandatory)]
    [ValidateSet('Install', 'IssueCertificate', 'Privatize')]
    [string]$Phase,
    [string]$CertificateEmail
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script from an elevated Windows PowerShell.'
}

$install = Join-Path $env:ProgramFiles 'SesviveProxy'
$nginxPath = Join-Path $install 'nginx'
$nginx = Join-Path $nginxPath 'nginx.exe'
$wacs = Join-Path $install 'win-acme\wacs.exe'
$reload = Join-Path $install 'reload-nginx.ps1'
$prefix = $nginxPath.Replace('\', '/') + '/'
$domains = @('ai.sesvive.com', 'dest.sesvive.com')
$httpApp = Join-Path $nginxPath 'conf\http-app.conf'
$tls = Join-Path $nginxPath 'conf\tls\sesvive.conf'
$task = 'Sesvive Nginx'

function Assert-HttpsSites {
    foreach ($domain in $domains) {
        & curl.exe --noproxy '*' --fail --silent --show-error --max-time 8 --resolve "${domain}:443:127.0.0.1" "https://$domain/" -o NUL
        if ($LASTEXITCODE) { throw "HTTPS verification failed for $domain." }
    }
}

function Install-Archive($uri, $archiveName, $target, $executable, $archiveRoot) {
    if (Test-Path -LiteralPath (Join-Path $target $executable)) { return }
    $staging = Join-Path $install $archiveName
    $zip = Join-Path $install "$archiveName.zip"
    Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile $zip
    Expand-Archive -LiteralPath $zip -DestinationPath $staging -Force
    $source = $staging
    if ($archiveRoot) { $source = Join-Path $staging $archiveRoot }
    New-Item -ItemType Directory -Path $target -Force | Out-Null
    Copy-Item -Path (Join-Path $source '*') -Destination $target -Recurse -Force
    if (-not (Test-Path -LiteralPath (Join-Path $target $executable))) { throw "Missing $executable in $archiveName." }
}

if ($Phase -eq 'Install') {
    $existingTask = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
    if (-not $existingTask -and (netstat -ano -p TCP | Select-String ':(80|443)\s+.*LISTENING')) {
        throw 'Another service is listening on port 80 or 443.'
    }
    New-Item -ItemType Directory -Path $install -Force | Out-Null
    Install-Archive 'https://nginx.org/download/nginx-1.30.8.zip' 'nginx-1.30.8' $nginxPath 'nginx.exe' 'nginx-1.30.8'
    Install-Archive 'https://github.com/win-acme/win-acme/releases/download/v2.4.1/win-acme.v2.4.1.2444.x64.pluggable.zip' 'win-acme-2.4.1' (Split-Path $wacs) 'wacs.exe' ''
    New-Item -ItemType Directory -Force -Path (Join-Path $nginxPath 'acme\.well-known\acme-challenge'), (Join-Path $nginxPath 'conf\tls'), (Join-Path $nginxPath 'logs') | Out-Null
    $certs = Join-Path $nginxPath 'certs'
    New-Item -ItemType Directory -Force -Path $certs | Out-Null
    & icacls.exe $certs /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE) { throw 'Could not secure the PEM directory.' }
    foreach ($file in @('nginx.conf', 'tls-common.conf', 'upstream.conf')) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination (Join-Path $nginxPath 'conf')
    }
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'reload-nginx.ps1') -Destination $reload
    if (-not (Test-Path -LiteralPath $httpApp)) { Set-Content -LiteralPath $httpApp -Encoding Ascii -Value 'return 503;' }
    & $nginx -p $prefix -t
    if ($LASTEXITCODE) { throw 'Nginx configuration test failed.' }

    $action = New-ScheduledTaskAction -Execute $nginx -Argument ('-p "' + $prefix + '"') -WorkingDirectory $nginxPath
    $reloadAction = New-ScheduledTaskAction -Execute $nginx -Argument ('-p "' + $prefix + '" -s reload') -WorkingDirectory $nginxPath
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
    Register-ScheduledTask -TaskName $task -Action $action -Trigger (New-ScheduledTaskTrigger -AtStartup) -Settings $settings -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
    Register-ScheduledTask -TaskName "$task Reload" -Action $reloadAction -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
    foreach ($port in @(80, 443)) {
        $rule = "SesviveNginxTCP$port"
        if (-not (Get-NetFirewallRule -Name $rule -ErrorAction SilentlyContinue)) {
            New-NetFirewallRule -Name $rule -DisplayName "Sesvive Nginx TCP $port" -Direction Inbound -Action Allow -Protocol TCP -LocalPort $port -Program $nginx -Profile Any | Out-Null
        }
    }
    if ((Get-ScheduledTask -TaskName $task).State -eq 'Running') {
        & $reload
    } else {
        Start-ScheduledTask -TaskName $task
    }
    $probe = Join-Path $nginxPath 'acme\.well-known\acme-challenge\sesvive-probe'
    Set-Content -LiteralPath $probe -Encoding Ascii -Value 'sesvive-acme-ready'
    $verified = $false
    for ($attempt = 0; $attempt -lt 15 -and -not $verified; $attempt++) {
        $response = & curl.exe --noproxy '*' --silent --max-time 2 -H "Host: $($domains[0])" 'http://127.0.0.1/.well-known/acme-challenge/sesvive-probe'
        $verified = $LASTEXITCODE -eq 0 -and $response -eq 'sesvive-acme-ready'
        if (-not $verified) { Start-Sleep -Seconds 1 }
    }
    if (-not $verified) { throw 'Nginx did not serve the local ACME probe. Check logs/error.log and the startup task.' }
    Write-Output 'Nginx is serving the ACME probe. Check it over public HTTP for both domains before certificate issuance.'
}

if ($Phase -eq 'IssueCertificate') {
    if (-not (Test-Path -LiteralPath $wacs)) { throw 'Run the Install phase first.' }
    foreach ($domain in $domains) {
        $addresses = (Resolve-DnsName $domain -Type A).IPAddress
        if ('13.126.97.1' -notin $addresses) { throw "$domain does not resolve to 13.126.97.1." }
    }
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'reload-nginx.ps1') -Destination $reload -Force
    $arguments = @('--baseuri', 'https://acme-v02.api.letsencrypt.org/',
        '--source', 'manual', '--host', ($domains -join ','), '--validation', 'filesystem',
        '--webroot', (Join-Path $nginxPath 'acme'), '--store', 'pemfiles', '--pemfilespath', (Join-Path $nginxPath 'certs'),
        '--pemfilesname', 'sesvive', '--installation', 'script', '--script', $reload,
        '--id', 'sesvive-proxy', '--accepttos')
    if ($CertificateEmail) { $arguments += @('--emailaddress', $CertificateEmail) }
    & $wacs @arguments
    if ($LASTEXITCODE) { throw 'win-acme failed. Verify public reachability on port 80 and inspect its log.' }
    $httpBefore = Get-Content -LiteralPath $httpApp -Raw
    $tlsBefore = if (Test-Path -LiteralPath $tls) { Get-Content -LiteralPath $tls -Raw }
    try {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'tls.conf') -Destination $tls -Force
        Set-Content -LiteralPath $httpApp -Encoding Ascii -Value 'return 308 https://$host$request_uri;'
        & $reload
        foreach ($domain in $domains) {
            & curl.exe --noproxy '*' --silent --show-error --retry 3 --retry-connrefused --max-time 5 --resolve "${domain}:443:127.0.0.1" "https://$domain/" -o NUL
            if ($LASTEXITCODE) { throw "Nginx did not serve a trusted certificate for $domain." }
        }
        Write-Output 'Nginx is serving the trusted HTTPS certificate. Verify both routes before privatizing backend ports.'
    } catch {
        Set-Content -LiteralPath $httpApp -Encoding Ascii -Value $httpBefore
        if ($null -eq $tlsBefore) { Remove-Item -LiteralPath $tls -ErrorAction SilentlyContinue }
        else { Set-Content -LiteralPath $tls -Encoding Ascii -Value $tlsBefore }
        & $reload
        throw
    }
}

if ($Phase -eq 'Privatize') {
    Assert-HttpsSites
    foreach ($port in @(8000, 8002)) {
        $mapping = netsh interface portproxy show v4tov4 |
            Select-String "^\s*172\.31\.3\.220\s+$port\s+127\.0\.0\.1\s+$port\s*$"
        if ($mapping) {
            & netsh interface portproxy delete v4tov4 listenaddress=172.31.3.220 "listenport=$port"
            if ($LASTEXITCODE) { throw "Could not remove port forwarding for $port." }
        }
        $rule = "SesvivePrivateBackend$port"
        if (-not (Get-NetFirewallRule -Name $rule -ErrorAction SilentlyContinue)) {
            New-NetFirewallRule -Name $rule -DisplayName "Block direct Sesvive backend TCP $port" -Direction Inbound -Action Block -Protocol TCP -LocalAddress '172.31.3.220' -LocalPort $port -Profile Any | Out-Null
        }
    }
}
