#Requires -Version 7.0
# Read-only checks for an already running local pilot. Never start a shift or request a poll.
$ErrorActionPreference = 'Stop'
$base = 'http://127.0.0.1:4317'

function Get-HarmonicsInspection([string]$service) {
    $id = docker compose --project-directory $PSScriptRoot ps -q $service
    if ($LASTEXITCODE -ne 0 -or !$id) { throw "Harmonics $service is not running" }
    $metadata = docker inspect $id | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or !$metadata) { throw "Cannot inspect $service" }
    return $metadata[0]
}

$coordinator = Get-HarmonicsInspection 'coordinator'
$proxy = Get-HarmonicsInspection 'dashboard'
if ($coordinator.State.Health.Status -ne 'healthy' -or !$coordinator.HostConfig.ReadonlyRootfs -or
    $coordinator.Mounts.Count -or $coordinator.Config.User -ne '10001:10001') {
    throw 'Expected a healthy, non-root coordinator with a read-only root and no host mounts'
}
$networks = @($coordinator.NetworkSettings.Networks.PSObject.Properties.Name)
if ($networks.Count -ne 1 -or $networks[0] -ne 'harmonics_default' -or
    (docker network inspect harmonics_default --format '{{.Internal}}') -ne 'true') {
    throw 'Coordinator must be on its private network only'
}
$ports = @($proxy.NetworkSettings.Ports.'8080/tcp')
if ($ports.Count -ne 1 -or $ports[0].HostIp -ne '127.0.0.1' -or $ports[0].HostPort -ne '4317') {
    throw 'Dashboard must be published on loopback only'
}

$http = @{ NoProxy = $true; TimeoutSec = 6; MaximumRedirection = 0 }
$page = Invoke-WebRequest @http -Uri "$base/"
if ($page.Content -notmatch 'Operations Dashboard' -or $page.Content -match 'Snapshot unavailable') {
    throw 'Dashboard did not render a valid snapshot'
}
foreach ($path in '/dashboard.css', '/vendor/phoenix_live_view/phoenix_live_view.js') {
    $asset = Invoke-WebRequest @http -Uri ($base + $path)
    if (!$asset.RawContentLength) { throw "Empty dashboard asset $path" }
}
$state = Invoke-RestMethod @http -Uri "$base/api/v1/state"
foreach ($key in 'running', 'retrying', 'blocked') {
    if ($state.counts.$key -ne 0) { throw "Expected idle scheduler, check $key" }
}
$foreign = Invoke-WebRequest @http -Uri "$base/" -Headers @{Origin='https://example.invalid'} -SkipHttpErrorCheck
if ($foreign.StatusCode -ne 403) { throw 'Dashboard accepted an unrelated origin' }

$socket = [System.Net.WebSockets.ClientWebSocket]::new()
$timeout = [System.Threading.CancellationTokenSource]::new(5000)
try {
    $socket.Options.Proxy = $null
    $socket.Options.SetRequestHeader('Origin', $base)
    $null = $socket.ConnectAsync([uri]'ws://127.0.0.1:4317/live/websocket?vsn=2.0.0', $timeout.Token).GetAwaiter().GetResult()
    if ($socket.State -ne 'Open') { throw 'LiveView WebSocket did not open' }
} finally {
    $socket.Dispose()
    $timeout.Dispose()
}
Write-Output 'Harmonics local checks passed: isolation, dashboard, idle API, origin filter and WebSocket.'
