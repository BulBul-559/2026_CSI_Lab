param([string]$HubIP='')
$ErrorActionPreference='Stop'
Set-Location $PSScriptRoot
if (!$HubIP -and (Test-Path hub-ip.txt)) { $HubIP=(Get-Content hub-ip.txt -Raw).Trim() }
if (!$HubIP) { throw 'Specify -HubIP or create hub-ip.txt' }
$python=Join-Path $PSScriptRoot 'runtime\python.exe'
if (!(Test-Path $python)) { $python=Join-Path $PSScriptRoot '.venv\Scripts\python.exe' }
if (Get-NetTCPConnection -State Listen -LocalPort 8780 -ErrorAction SilentlyContinue) { throw 'Port 8780 already in use' }
$node=Start-Process -FilePath $python -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -ArgumentList @('-u','station.py','--name','MiniHost','--join',$HubIP,'--pair','join.json') -RedirectStandardOutput 'station.log' -RedirectStandardError 'station.err' -PassThru
$node.Id
Start-Sleep -Seconds 3
Get-Content station.log,station.err -Tail 3
