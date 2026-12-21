# Run on MiniHost from an elevated Windows PowerShell after all sessions stop.
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][string]$Bundle,
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$Sha256
)
$ErrorActionPreference = 'Stop'
$taskName = 'CSI-Lab-MiniHost-Agent'
$base = Join-Path $env:ProgramData 'CSI-Lab-MiniHost'
$python = Join-Path $base 'runtime\python.exe'
$source = (Resolve-Path -LiteralPath $Bundle).Path
if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne $Sha256) {
    throw 'Agent archive checksum mismatch.'
}
$task = Get-ScheduledTask -TaskName $taskName -TaskPath '\'
if ($task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne $python -or
    $task.Actions[0].WorkingDirectory -ne $base) {
    throw 'This task is not the expected CSI Lab runtime. No changes made.'
}
$registration = Get-Content -LiteralPath (Join-Path $base 'node-credentials.json') -Raw | ConvertFrom-Json
if ($registration.name -ne 'MiniHost' -or $registration.url -notmatch '^https://[a-zA-Z0-9.-]+:[0-9]{1,5}$' -or
    !(Test-Path -LiteralPath (Join-Path $base 'hub.pem') -PathType Leaf)) {
    throw 'Check the existing MiniHost registration and CA before installing.'
}
$tag = $Sha256.Substring(0, 16).ToLowerInvariant()
$release = "agent-$tag"
$target = Join-Path $base $release
if (!$PSCmdlet.ShouldProcess($taskName, "Install $release and restart the Agent")) { return }

# Keep the previous tree, task XML, boot trigger, account, credentials and CA.
# Copy first, then verify in the ACL-protected directory before extracting.
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$backup = Join-Path $base "previous-$stamp"
New-Item -ItemType Directory -Path $backup | Out-Null
Export-ScheduledTask -TaskName $taskName -TaskPath '\' |
    Set-Content -LiteralPath (Join-Path $backup 'task.xml') -Encoding Unicode
$archive = Join-Path $backup 'agent.zip'
Copy-Item -LiteralPath $source -Destination $archive
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $Sha256) {
    throw 'Archive changed during copy.'
}
if (!(Test-Path -LiteralPath $target)) {
    Expand-Archive -LiteralPath $archive -DestinationPath $target
}
$manifest = Get-Content -LiteralPath (Join-Path $target 'manifest.json') -Raw | ConvertFrom-Json
if ($manifest.readout -ne 'RANGE v3') { throw 'Unsupported protocol.' }
foreach ($entry in $manifest.sha256.PSObject.Properties) {
    $file = Join-Path $target $entry.Name
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $entry.Value) {
        throw "Invalid file: $($entry.Name)"
    }
}
# The embedded interpreter's ._pth otherwise gives the old site precedence.
$init = "import sys,os,runpy;sys.path.insert(0,os.path.abspath('$release'));"
Push-Location -LiteralPath $base
try {
    & $python -B -c ($init + "import csi_lab.agent as a;assert os.path.commonpath([sys.path[0],a.__file__])==sys.path[0];assert a.RANGE_PROTOCOL==3;assert a.parse_args().ids;print(a.__version__)") --url $registration.url --name MiniHost --all-boards
    if ($LASTEXITCODE -ne 0) { throw 'Agent package smoke test failed.' }
    $run = $init + "runpy.run_module('csi_lab.agent',run_name='__main__')"
} finally {
    Pop-Location
}
$arguments = '-B -u -c "' + $run + '" --url ' + $registration.url +
    ' --ca hub.pem --name MiniHost --all-boards --credentials node-credentials.json'
$action = New-ScheduledTaskAction -Execute $python -WorkingDirectory $base -Argument $arguments
$previous = $task.Actions[0]
$running = $task.State -eq 'Running'
function Stop-LabWorker {
    if ((Get-ScheduledTask -TaskName $taskName -TaskPath '\').State -eq 'Running') {
        Stop-ScheduledTask -TaskName $taskName -TaskPath '\'
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 200
            if ((Get-ScheduledTask -TaskName $taskName -TaskPath '\').State -ne 'Running') { return }
        }
        throw 'Previous Agent is still running.'
    }
}
Stop-LabWorker
try {
    Set-ScheduledTask -TaskName $taskName -TaskPath '\' -Action $action | Out-Null
    Start-ScheduledTask -TaskName $taskName -TaskPath '\'
    Start-Sleep -Seconds 4
    if ((Get-ScheduledTask -TaskName $taskName -TaskPath '\').State -ne 'Running') {
        throw 'Agent did not remain running.'
    }
} catch {
    Stop-LabWorker
    Set-ScheduledTask -TaskName $taskName -TaskPath '\' -Action $previous | Out-Null
    if ($running) { Start-ScheduledTask -TaskName $taskName -TaskPath '\' }
    throw
}
Write-Output "Running $release. Verify the node and board identities on the Hub."
Write-Output "Previous action: $backup\task.xml"
