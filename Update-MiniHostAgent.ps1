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
$verifier = Join-Path $PSScriptRoot 'AgentBundle.py'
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
& $python -I -S -B $verifier check $source $Sha256 $target
if ($LASTEXITCODE) { throw 'Agent preflight failed.' }
if (!$PSCmdlet.ShouldProcess($taskName, "Install $release and restart the Agent")) { return }

# LOCAL SERVICE must not have write access to code, certificates or credentials.
$caFile = Join-Path $base 'hub.pem'
$pin = & $python -I -S -B -c "import hashlib,ssl,sys;print(hashlib.sha256(ssl.PEM_cert_to_DER_cert(open(sys.argv[1]).read())).hexdigest()[:16])" $caFile
if ($LASTEXITCODE -or $pin -notmatch '^[a-f0-9]{16}$') { throw 'Invalid certificate identity.' }
foreach ($ext in 'txt','dns') {
    $file = Join-Path $base "hub-last-$pin.$ext"
    if (!(Test-Path -LiteralPath $file)) { New-Item -ItemType File -Path $file | Out-Null }
    if ((Get-Item -LiteralPath $file).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected cache link.' }
    & icacls.exe $file /grant '*S-1-5-19:(W)' | Out-Null
    if ($LASTEXITCODE) { throw 'Cannot grant address cache write access.' }
}

# Keep the previous tree, task XML, boot trigger, account, credentials and CA.
# Publish rollback history only after the new Agent is running. A failed
# upgrade must not hide the previous successful deployment.
$pending = Join-Path $base ('pending-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $pending | Out-Null
Export-ScheduledTask -TaskName $taskName -TaskPath '\' |
    Set-Content -LiteralPath (Join-Path $pending 'task.xml') -Encoding Unicode
$archive = Join-Path $pending 'agent.zip'
Copy-Item -LiteralPath $source -Destination $archive
& $python -I -S -B $verifier install $archive $Sha256 $target
if ($LASTEXITCODE) { throw 'Agent installation failed.' }
# The embedded interpreter's ._pth otherwise gives the old site precedence.
$init = "import sys,os,runpy;sys.path.insert(0,os.path.abspath('$release'));"
Push-Location -LiteralPath $base
try {
    & $python -I -B -c ($init + "import csi_lab.agent as a;assert os.path.commonpath([sys.path[0],a.__file__])==sys.path[0];assert a.RANGE_PROTOCOL==3;assert a.parse_args().ids;print(a.__version__)") --url $registration.url --name MiniHost --all-boards --route discover --auto-paths
    if ($LASTEXITCODE -ne 0) { throw 'Agent package smoke test failed.' }
    $run = $init + "runpy.run_module('csi_lab.agent',run_name='__main__')"
} finally {
    Pop-Location
}
$arguments = '-B -u -c "' + $run + '" --url ' + $registration.url +
    ' --ca hub.pem --name MiniHost --all-boards --credentials node-credentials.json --route discover --auto-paths'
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
    $name = 'previous-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
    $backup = Join-Path $base $name
    Rename-Item -LiteralPath $pending -NewName $name
} catch {
    Stop-LabWorker
    Set-ScheduledTask -TaskName $taskName -TaskPath '\' -Action $previous | Out-Null
    if ($running) { Start-ScheduledTask -TaskName $taskName -TaskPath '\' }
    throw
}
Write-Output "Running $release. Verify the node and board identities on the Hub."
Write-Output "Previous action: $backup\task.xml"
