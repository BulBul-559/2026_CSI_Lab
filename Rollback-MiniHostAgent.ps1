# Elevated Windows PowerShell on an idle MiniHost. Supply the trusted OLD ZIP digest.
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$PreviousSha256
)
$ErrorActionPreference = 'Stop'
$taskName = 'CSI-Lab-MiniHost-Agent'
$base = Join-Path $env:ProgramData 'CSI-Lab-MiniHost'
$python = Join-Path $base 'runtime\python.exe'
$registration = Get-Content -LiteralPath (Join-Path $base 'node-credentials.json') -Raw | ConvertFrom-Json
if ($registration.name -cne 'MiniHost' -or !$registration.token -or
    $registration.url -notmatch '^https://[a-zA-Z0-9.-]+:[0-9]{1,5}$' -or
    !(Test-Path -LiteralPath $python -PathType Leaf) -or
    !(Test-Path -LiteralPath (Join-Path $base 'hub.pem') -PathType Leaf)) {
    throw 'Invalid MiniHost runtime, registration or CA.'
}

function Get-AgentArguments([string]$release) {
    $init = "import sys,os,runpy;sys.path.insert(0,os.path.abspath('$release'));"
    $run = $init + "runpy.run_module('csi_lab.agent',run_name='__main__')"
    return '-B -u -c "' + $run + '" --url ' + $registration.url +
        ' --ca hub.pem --name MiniHost --all-boards --credentials node-credentials.json'
}

# Update-MiniHostAgent stores the incoming archive alongside the outgoing action.
$history = @(Get-ChildItem -LiteralPath $base -Directory |
    Where-Object { $_.Name -match '^previous-\d{8}-\d{6}-\d{3}$' } |
    Sort-Object Name -Descending)
if ($history.Count -lt 2) { throw 'Missing previous deployment archives.' }
$last = $history[0].FullName
$currentHash = (Get-FileHash -LiteralPath (Join-Path $last 'agent.zip') -Algorithm SHA256).Hash
$current = 'agent-' + $currentHash.Substring(0, 16).ToLowerInvariant()
$old = 'agent-' + $PreviousSha256.Substring(0, 16).ToLowerInvariant()
$task = Get-ScheduledTask -TaskName $taskName -TaskPath '\'
if ($old -eq $current -or $task.State -notin @('Ready', 'Running') -or
    $task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne $python -or
    $task.Actions[0].WorkingDirectory -ne $base -or
    $task.Actions[0].Arguments -cne (Get-AgentArguments $current)) {
    throw 'Active task does not correspond to the latest upgrade.'
}
$xml = New-Object System.Xml.XmlDocument
$xml.XmlResolver = $null
$xml.Load((Join-Path $last 'task.xml'))
$exec = $xml.Task.Actions.Exec
$arguments = Get-AgentArguments $old
if ($xml.Task.Actions.ChildNodes.Count -ne 1 -or $exec.Command -ne $python -or
    $exec.WorkingDirectory -ne $base -or $exec.Arguments -cne $arguments) {
    throw 'The specified release is not the previous MiniHost action.'
}

# Compare the retained runtime tree to the trusted ZIP, including extra imports.
$source = $null
foreach ($entry in ($history | Select-Object -Skip 1)) {
    $file = Join-Path $entry.FullName 'agent.zip'
    if ((Test-Path -LiteralPath $file -PathType Leaf) -and
        (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -eq $PreviousSha256) {
        $source = $file
        break
    }
}
if (!$source) { throw 'No retained ZIP matches the trusted digest.' }
$target = Join-Path $base $old
$files = @{}
foreach ($dir in @($target, (Join-Path $target 'csi_lab'))) {
    if ((Get-Item -LiteralPath $dir).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Linked release directories are not supported.'
    }
    foreach ($item in Get-ChildItem -LiteralPath $dir -Force) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected link.' }
        if ($item.PSIsContainer -and $item.FullName -eq (Join-Path $target 'csi_lab')) { continue }
        if ($item.PSIsContainer) { throw 'Unexpected subdirectory.' }
        $files[$item.FullName.Substring($target.Length + 1).Replace('\','/')] = $item.FullName
    }
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::OpenRead($source)
try {
    foreach ($entry in $zip.Entries) {
        $path = $files[$entry.FullName]
        if (!$path) { throw "Missing release file: $($entry.FullName)" }
        $stream = $entry.Open()
        try { $expected = (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash }
        finally { $stream.Dispose() }
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $expected) {
            throw "Release file differs: $path"
        }
        $files.Remove($entry.FullName)
    }
    if ($files.Count) { throw 'Unexpected files in the old release.' }
} finally { $zip.Dispose() }
$manifest = Get-Content -LiteralPath (Join-Path $target 'manifest.json') -Raw | ConvertFrom-Json
if ($manifest.readout -ne 'RANGE v3') { throw 'Incompatible release.' }
if (!$PSCmdlet.ShouldProcess($taskName, "Restore $old instead of $current")) { return }

# Never import task XML or restore credentials. Keep the current principal and triggers.
function Set-AgentAction($action) {
    if ((Get-ScheduledTask -TaskName $taskName -TaskPath '\').State -eq 'Running') {
        Stop-ScheduledTask -TaskName $taskName -TaskPath '\'
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 200
            if ((Get-ScheduledTask -TaskName $taskName -TaskPath '\').State -eq 'Ready') { break }
        }
    }
    if ((Get-ScheduledTask -TaskName $taskName -TaskPath '\').State -ne 'Ready') {
        throw 'Agent did not stop.'
    }
    Set-ScheduledTask -TaskName $taskName -TaskPath '\' -Action $action | Out-Null
    if ($running) {
        Start-ScheduledTask -TaskName $taskName -TaskPath '\'
        Start-Sleep -Seconds 4
        if ((Get-ScheduledTask -TaskName $taskName -TaskPath '\').State -ne 'Running') {
            throw 'Agent did not remain running.'
        }
    }
}
$running = $task.State -eq 'Running'
$original = $task.Actions[0]
$replacement = New-ScheduledTaskAction -Execute $python -WorkingDirectory $base -Argument $arguments
try { Set-AgentAction $replacement }
catch {
    $failure = $_
    Set-AgentAction $original
    throw $failure
}
Write-Output "Restored $old. Verify the node and board identities on the Hub."
