# Run locally as Administrator while idle. The original TLS identity is retained.
[CmdletBinding(SupportsShouldProcess)]
param([Parameter(Mandatory)][string]$Address)
$ErrorActionPreference = 'Stop'
$base = Join-Path $env:ProgramData 'CSI-Lab-MiniHost'
$task = Get-ScheduledTask -TaskName 'CSI-Lab-MiniHost-Agent' -TaskPath '\'
if ($task.Actions.Count -ne 1 -or $task.Actions[0].WorkingDirectory -ne $base -or
    $task.Actions[0].Arguments -notmatch '--route discover') { throw 'Install the discovery Agent first.' }
if ($Address -eq 'auto') { $Address = '' } else {
    $ip = $null
    if (![Net.IPAddress]::TryParse($Address,[ref]$ip) -or $ip.ToString() -ne $Address -or
        $ip.AddressFamily -ne 'InterNetwork' -or [Net.IPAddress]::IsLoopback($ip) -or
         $ip.GetAddressBytes()[0] -eq 0 -or $ip.GetAddressBytes()[0] -ge 224) { throw 'Use an IPv4 address or auto.' }
}
if (!$PSCmdlet.ShouldProcess($task.TaskName,'Set Hub route and restart idle Agent')) {return}
$path = Join-Path $base 'hub-address.json'
@{address=$Address} | ConvertTo-Json | Set-Content -LiteralPath $path -Encoding UTF8
if ($task.State -eq 'Running') {
    Stop-ScheduledTask -InputObject $task
    for ($i=0;$i -lt 40;$i++) {
        if ((Get-ScheduledTask -TaskName $task.TaskName -TaskPath '\').State -ne 'Running') {break}
        Start-Sleep -Milliseconds 250
    }
    if ($i -eq 40) {throw 'Agent has not stopped.'}
}
Start-ScheduledTask -InputObject $task
