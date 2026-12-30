# Offline fixture for test_agent_deployment.py. All scheduled-task and ACL
# commands are local functions. The only process launched is the test runtime.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Sandbox,
    [Parameter(Mandatory)][ValidateSet('L','A')][string]$Previous
)
$ErrorActionPreference = 'Stop'
Import-Module "$PSHOME\Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1"
Import-Module "$PSHOME\Modules\Microsoft.PowerShell.Management\Microsoft.PowerShell.Management.psd1"
$PSModuleAutoLoadingPreference = 'None'
$root = (Resolve-Path -LiteralPath $Sandbox).ProviderPath
if ($root -ne $env:ProgramData -or $root -ne (Get-Location).ProviderPath -or
    $root -eq [Environment]::GetFolderPath('CommonApplicationData') -or
    !(Test-Path -LiteralPath (Join-Path $root 'L.zip'))) {
    throw 'Requires the isolated pytest fixture.'
}
$base = Join-Path $root 'CSI-Lab-MiniHost'
$python = Join-Path $base 'runtime\python.exe'
$upgrade = Join-Path (Split-Path -Parent $PSScriptRoot) 'Update-MiniHostAgent.ps1'
$rollback = Join-Path (Split-Path -Parent $PSScriptRoot) 'Rollback-MiniHostAgent.ps1'
$digests = @{}
foreach ($label in 'L','A','B') {
    $digests[$label] = (Get-FileHash -LiteralPath (Join-Path $root "$label.zip") -Algorithm SHA256).Hash
}
function Get-ReleaseName([string]$Label) {
    return 'agent-' + $digests[$Label].Substring(0,16).ToLowerInvariant()
}
function Get-IdentityDigests {
    foreach ($file in 'hub.pem','node-credentials.json') {
        (Get-FileHash -LiteralPath (Join-Path $base $file) -Algorithm SHA256).Hash
    }
}
$identity = (Get-IdentityDigests) -join ';'

function New-ScheduledTaskAction($Execute, $WorkingDirectory, $Argument) {
    if ($Execute -ne $python -or $WorkingDirectory -ne $base) { throw 'Runtime mismatch' }
    return [pscustomobject]@{Execute=$Execute;WorkingDirectory=$WorkingDirectory;Arguments=$Argument}
}
$init = "import sys,os,runpy;sys.path.insert(0,os.path.abspath('$(Get-ReleaseName L)'));"
$run = $init + "runpy.run_module('csi_lab.agent',run_name='__main__')"
$legacy = '-B -u -c "' + $run + '" --url https://example.invalid:8781 --ca hub.pem --name MiniHost --all-boards --credentials node-credentials.json'
$fixture = [pscustomobject]@{
    Actions = @(New-ScheduledTaskAction $python $base $legacy)
    State = 'Ready'; Principal = 'LOCAL SERVICE'; Trigger = 'Boot'
    Starts = 0; Stops = 0; FailOnce = $false; Pulse = ''
}
function Get-ScheduledTask($TaskName,$TaskPath) {
    if ($TaskName -ne 'CSI-Lab-MiniHost-Agent' -or $TaskPath -ne '\') { throw 'Unexpected task' }
    return $fixture
}
function Set-ScheduledTask($TaskName,$TaskPath,$Action) {
    if ($fixture.State -ne 'Ready') { throw 'Changed a running task' }
    $fixture.Actions = @($Action)
}
function Export-ScheduledTask($TaskName,$TaskPath) {
    $worker = $fixture.Actions[0]
    $command = [Security.SecurityElement]::Escape($worker.Execute)
    $work = [Security.SecurityElement]::Escape($worker.WorkingDirectory)
    $arguments = [Security.SecurityElement]::Escape($worker.Arguments)
    "<Task><Actions><Exec><Command>$command</Command><Arguments>$arguments</Arguments><WorkingDirectory>$work</WorkingDirectory></Exec></Actions></Task>"
}
function Stop-ScheduledTask($TaskName,$TaskPath) {
    $fixture.Stops++
    $fixture.State = 'Ready'
}
function Start-ScheduledTask($TaskName,$TaskPath) {
    $fixture.Starts++
    if ($fixture.FailOnce) {
        $fixture.FailOnce = $false
        return
    }
    $worker = $fixture.Actions[0]
    if ($worker.Arguments -cnotmatch '^-B -u -c "([^"]+)" (.+)$') { throw 'Broken task arguments' }
    $code = $Matches[1]
    $flags = $Matches[2].Split(' ')
    Push-Location -LiteralPath $worker.WorkingDirectory
    try {
        $fixture.Pulse = & $python -B -u -c $code @flags
        if ($LASTEXITCODE) { throw 'Synthetic Agent failed' }
    } finally {
        Pop-Location
    }
    $fixture.State = 'Running'
}
function Start-Sleep($Seconds,$Milliseconds) {}
function icacls.exe {
    if ((Split-Path -Parent $args[0]) -ne $base) { throw 'Unexpected ACL target' }
    $global:LASTEXITCODE = 0
}
function Assert-Running([string]$Label) {
    if ($fixture.Pulse -ne "heartbeat-$Label" -or $fixture.State -ne 'Running' -or
        !$fixture.Actions[0].Arguments.Contains((Get-ReleaseName $Label)) -or
        $fixture.Principal -ne 'LOCAL SERVICE' -or $fixture.Trigger -ne 'Boot' -or
        ((Get-IdentityDigests) -join ';') -cne $identity) {
        throw "Expected active release $Label and unchanged registration."
    }
    if ($Label -eq 'L' -and $fixture.Actions[0].Arguments -cne $legacy) { throw 'Changed legacy flags' }
}
function Install-TestRelease([string]$Label) {
    & $upgrade -Bundle (Join-Path $root "$Label.zip") -Sha256 $digests[$Label] -Confirm:$false
    Assert-Running $Label
}

Start-ScheduledTask
Assert-Running L
& $upgrade -Bundle (Join-Path $root 'A.zip') -Sha256 $digests.A -WhatIf
if ($fixture.Stops -or (Test-Path -LiteralPath (Join-Path $base (Get-ReleaseName A)))) {
    throw 'Installation preflight changed state.'
}
Install-TestRelease A
$active = 'A'
# A startup failure must preserve both the live action and the previous history.
$fixture.FailOnce = $true
try {
    Install-TestRelease B
    throw 'Accepted startup failure'
} catch {
    if ($_.Exception.Message -ne 'Agent did not remain running.') { throw }
}
Assert-Running A
if (@(Get-ChildItem -LiteralPath $base -Directory -Filter 'previous-*').Count -ne 2) {
    throw 'Failed install damaged rollback history.'
}
$extra = Join-Path $base "$(Get-ReleaseName B)\csi_lab\hardware\extra.py"
$stops = $fixture.Stops
[IO.File]::WriteAllText($extra, 'raise RuntimeError("Never load this module")')
try {
    Install-TestRelease B
    throw 'Accepted unexpected file on reinstall'
} catch {
    if ($_.Exception.Message -ne 'Agent preflight failed.') { throw }
} finally {
    Remove-Item -LiteralPath $extra
}
if ($fixture.Stops -ne $stops) { throw 'Validation stopped the live task.' }
Assert-Running A
if ($Previous -eq 'A') {
    Install-TestRelease B
    $active = 'B'
    $file = Join-Path $base "$(Get-ReleaseName A)\csi_lab\hardware\transport.py"
} else {
    $file = Join-Path $base "$(Get-ReleaseName L)\transport.py"
}
$stops = $fixture.Stops
$original = [IO.File]::ReadAllBytes($file)
[IO.File]::WriteAllText($file, '# changed')
try {
    & $rollback -PreviousSha256 $digests[$Previous] -Confirm:$false
    throw 'Accepted modified rollback target'
} catch {
    if ($_.Exception.Message -ne 'Previous Agent verification failed.') { throw }
} finally {
    [IO.File]::WriteAllBytes($file,$original)
}
& $rollback -PreviousSha256 $digests[$Previous] -WhatIf
if ($stops -ne $fixture.Stops) { throw 'Validation touched the active task.' }
Assert-Running $active
$fixture.FailOnce = $true
try {
    & $rollback -PreviousSha256 $digests[$Previous] -Confirm:$false
    throw 'Accepted rollback startup failure'
} catch {
    if ($_.Exception.Message -ne 'Agent did not remain running.') { throw }
}
Assert-Running $active
& $rollback -PreviousSha256 $digests[$Previous] -Confirm:$false
Assert-Running $Previous
Stop-ScheduledTask
Start-ScheduledTask
Assert-Running $Previous
Write-Output "Deployment rehearsal passed: $active to $Previous"
