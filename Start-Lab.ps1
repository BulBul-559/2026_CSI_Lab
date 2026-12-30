# PC-A only. Run .\Start-Lab.ps1 -Preview before an upgrade.
# Stop acquisition and back up the existing data root before changing versions.
[CmdletBinding(SupportsShouldProcess)]
param(
    [switch]$Preview,
    [switch]$OpenBrowser,
    [switch]$Ethernet,
    [string]$RuntimeDir,
    [string]$DataRoot,
    [ValidateRange(1, 65535)][int]$LocalPort = 8790,
    [ValidateRange(1, 65535)][int]$WebPort = 8792
)
$ErrorActionPreference = 'Stop'
if (!$RuntimeDir) { $RuntimeDir = Join-Path $PSScriptRoot 'runtime' }
if (!$DataRoot) { $DataRoot = Join-Path $PSScriptRoot 'lab-data' }

function Resolve-LabFile([string]$Path) {
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Missing file: $Path" }
    return (Get-Item -LiteralPath $Path).FullName
}

function Read-LabEndpoint([string]$Path) {
    # Keep the token out of output, command lines and JSON parser errors.
    try {
        $record = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        throw 'Cannot read node credentials as UTF-8 JSON.'
    }
    if (!$record.token -or !$record.node_id -or $record.name -isnot [string] -or
        $record.name -notmatch '^[^-"\x00-\x1f\\][^"\x00-\x1f\\]*$' -or
        $record.url -isnot [string] -or
        $record.url -notmatch '^https://([0-9.]+):([0-9]{1,5})/?$') {
        throw 'Expected existing PC-A credentials and an HTTPS IPv4 URL with a port.'
    }
    $lan = $Matches[1]
    $port = [int]$Matches[2]
    $ip = $null
    if (![Net.IPAddress]::TryParse($lan, [ref]$ip) -or $ip.ToString() -ne $lan -or
        [Net.IPAddress]::IsLoopback($ip) -or $lan -eq '0.0.0.0' -or
        $port -lt 1 -or $port -gt 65535) {
        throw 'The node URL must use a LAN IPv4 address and a valid port.'
    }
    # The Agent requires an exact URL and name match, including a trailing slash.
    return [pscustomobject]@{ Address = $lan; Port = $port; Url = $record.url; Name = $record.name }
}

$python = Resolve-LabFile (Join-Path $PSScriptRoot '.venv\Scripts\python.exe')
$cert = Resolve-LabFile (Join-Path $RuntimeDir 'hub.pem')
$key = Resolve-LabFile (Join-Path $RuntimeDir 'private.pem')
$credentials = Resolve-LabFile (Join-Path $RuntimeDir 'node-credentials.json')
$DataRoot = Split-Path -Parent (Resolve-LabFile (Join-Path $DataRoot 'lab.sqlite'))
$null = Resolve-LabFile (Join-Path $PSScriptRoot 'web\dist\index.html')
$node = Read-LabEndpoint $credentials
$lan = $node.Address
$ports = @($LocalPort, $WebPort, $node.Port)
if (@($ports | Sort-Object -Unique).Count -ne 3) { throw 'Use three distinct ports.' }

$versionFile = Join-Path $PSScriptRoot 'csi_lab\__init__.py'
if ((Get-Content -LiteralPath $versionFile -Raw -Encoding UTF8) -notmatch '(?m)^__version__ = "([^"]+)"') {
    throw 'Cannot determine the Hub version.'
}
$version = $Matches[1]
$schema = @(Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'csi_lab\migrations') -Filter '*.sql' -File).Count
if (!$schema) { throw 'Missing Hub migrations.' }
$localUrl = "http://127.0.0.1:$LocalPort"
$route = if ($Ethernet) { 'Ethernet first' } else { 'USB first' }
Write-Output "CSI Lab $version (schema $schema) | $DataRoot"
Write-Output "Local $localUrl/ | Web dynamic HTTPS port $WebPort | Agent HTTPS port $($node.Port)"
Write-Output "Agent --all-boards --auto-paths ($route)"
Write-Output 'Open access. Use only on a trusted network.'
if ($Preview -or $WhatIfPreference) {
    Write-Output 'Offline preview only. Live checks, TLS handshake and startup skipped.'
    return
}
if (!$PSCmdlet.ShouldProcess('PC-A', 'Start CSI Lab Hub and Agent')) { return }

function Start-LabWorker([string]$Role, [string[]]$Arguments) {
    # Windows PowerShell joins ArgumentList with spaces. Quote each item.
    $line = ($Arguments | ForEach-Object { '"{0}"' -f $_ }) -join ' '
    $options = @{
        FilePath = $python
        WorkingDirectory = $PSScriptRoot
        ArgumentList = $line
        WindowStyle = 'Hidden'
        RedirectStandardOutput = Join-Path $logs "$Role.log"
        RedirectStandardError = Join-Path $logs "$Role.err"
        PassThru = $true
    }
    return Start-Process @options
}

# A concurrent launcher must not adopt another Hub's health response.
$lock = [Threading.Mutex]::new($false, 'Local\CSI-Lab-PC-A-Start')
$owned = $false
try {
    try { $owned = $lock.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $owned = $true }
    if (!$owned) { throw 'Another PC-A startup is in progress.' }
    if ($OpenBrowser) {
        $existing = $null
        try {
            $existing = Invoke-RestMethod -Uri "$localUrl/api/v1/health" -UseBasicParsing -MaximumRedirection 0 -TimeoutSec 2
        } catch { }
        if ($existing -and $existing.version -eq $version -and $existing.schema -eq $schema) {
            Write-Output 'CSI Lab is already running.'
            Start-Process -FilePath "$localUrl/"
            return
        }
    }
    $addresses = [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() |
        Where-Object { $_.OperationalStatus -eq 'Up' } |
        ForEach-Object { $_.GetIPProperties().UnicastAddresses } |
        ForEach-Object { $_.Address.ToString() }
    if ($lan -notin $addresses) { Write-Output 'LAN changed. Check the current address in local Management.' }
    $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    foreach ($port in $ports) {
        if ($port -in $listeners.Port) { throw "TCP port $port is already in use." }
    }
    $running = Get-CimInstance -ClassName Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'"
    if ($running.CommandLine -match '(?:^|\s)"?-m"?\s+"?csi_lab\.agent"?(?:\s|$)') {
        throw 'A local CSI Lab Agent already exists. Check it before launching another.'
    }

    # Validate the key pair, trust, expiry and IP SAN before any data migration.
    # Use the same TLS library as the Agent, with no network sockets.
    $tlsCheck = @'
import ssl, sys
cert, key, ip = sys.argv[1:]
server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
server.load_cert_chain(cert, key, password=lambda: '')
client = ssl.create_default_context(cafile=cert)
a, b = ssl.MemoryBIO(), ssl.MemoryBIO()
web = server.wrap_bio(a, b, server_side=True)
peer = client.wrap_bio(b, a, server_hostname=ip)
for _ in range(8):
    for endpoint in (peer, web):
        try:
            endpoint.do_handshake()
        except ssl.SSLWantReadError:
            pass
    if peer.version() and web.version():
        break
else:
    raise RuntimeError('TLS handshake incomplete')
'@
    & $python -I -B -c $tlsCheck $cert $key $lan
    if ($LASTEXITCODE -ne 0) { throw 'TLS validation failed. Hub was not started.' }

    $logs = Join-Path (Split-Path -Parent $credentials) ('logs\' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
    $null = [IO.Directory]::CreateDirectory($logs)
    Write-Output "Logs $logs"
    $hub = Start-LabWorker hub @(
        '-u', '-m', 'csi_lab', '--root', $DataRoot, '--port', $LocalPort,
        '--dynamic-lan', '--tls-address', $lan, '--web-host', $lan, '--node-port', $node.Port,
        '--web-port', $WebPort, '--cert', $cert, '--key', $key
    )
    Write-Output "Hub PID $($hub.Id)"
    $health = $null
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    do {
        Start-Sleep -Milliseconds 500
        if ($hub.HasExited) { throw "Hub exited. Check $logs\hub.err" }
        try {
            $health = Invoke-RestMethod -Uri "$localUrl/api/v1/health" -UseBasicParsing -MaximumRedirection 0 -TimeoutSec 2
        } catch {
            continue
        }
    } until ($health -or [DateTime]::UtcNow -ge $deadline)
    if (!$health -or $hub.HasExited -or $health.version -ne $version -or
        $health.schema -ne $schema -or $health.open_access -ne $true) {
        throw "Hub health did not match. Check PID $($hub.Id) and $logs\hub.err. Agent not started."
    }
    $agentArgs = @(
        '-u', '-m', 'csi_lab.agent', '--url', $node.Url, '--ca', $cert,
        '--name', $node.Name, '--credentials', $credentials, '--route', 'local', '--all-boards', '--auto-paths'
    )
    if ($Ethernet) { $agentArgs += '--ethernet' }
    $agent = Start-LabWorker agent $agentArgs
    Start-Sleep -Seconds 2
    if ($agent.HasExited) { throw "Agent exited. Check $logs\agent.err. Hub PID $($hub.Id) was left running." }
    Write-Output "Hub healthy. Agent PID $($agent.Id) started. Verify heartbeats in Inventory."
    if ($OpenBrowser) { Start-Process -FilePath "$localUrl/" }
} finally {
    if ($owned) { $lock.ReleaseMutex() }
    $lock.Dispose()
}
