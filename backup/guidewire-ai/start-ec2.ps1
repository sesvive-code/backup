param([switch]$Destination, [switch]$ReverseProxy, [switch]$TrustProxyHeaders)

$deploymentHosts = @('172.31.3.220', '13.126.97.1', 'ai.sesvive.com', 'dest.sesvive.com')
if ($env:GUIDEWIRE_ALLOWED_HOSTS) {
    $deploymentHosts += $env:GUIDEWIRE_ALLOWED_HOSTS.Split(',')
}
$env:GUIDEWIRE_ALLOWED_HOSTS = ($deploymentHosts | Select-Object -Unique) -join ','
if (-not $env:GUIDEWIRE_DESTINATION_BROWSER_URL) {
    $env:GUIDEWIRE_DESTINATION_BROWSER_URL = 'http://ai.sesvive.com:8002/'
    if ($ReverseProxy) { $env:GUIDEWIRE_DESTINATION_BROWSER_URL = 'https://dest.sesvive.com/' }
}
if (-not $env:GUIDEWIRE_SYNC_BROWSER_URL) {
    $env:GUIDEWIRE_SYNC_BROWSER_URL = 'http://ai.sesvive.com:8000/ratebook-sync/'
    if ($ReverseProxy) { $env:GUIDEWIRE_SYNC_BROWSER_URL = 'https://ai.sesvive.com/ratebook-sync/' }
}

$appModule = 'guidewire.api:app'
$port = 8000
if ($Destination) {
    $appModule = 'guidewire.ratebook_destination:app'
    $port = 8002
}

Push-Location -LiteralPath $PSScriptRoot
try {
    $proxyOptions = @('--no-proxy-headers')
    if ($TrustProxyHeaders) {
        if (-not $ReverseProxy) { throw 'Use -TrustProxyHeaders together with -ReverseProxy.' }
        $forwarder = netsh interface portproxy show v4tov4 |
            Select-String "\s+$port\s+127\.0\.0\.1\s+$port\s*$"
        if ($forwarder) { throw "Remove the direct Windows port forwarding to backend port $port first." }
        $proxyOptions = @('--proxy-headers', '--forwarded-allow-ips', '127.0.0.1')
    }
    & .\.venv\Scripts\python.exe -m uvicorn $appModule --host 127.0.0.1 --port $port @proxyOptions
} finally {
    Pop-Location
}
