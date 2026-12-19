param([string]$HubIP='')
$ErrorActionPreference='Stop'
Set-Location $PSScriptRoot
if (!$HubIP -and (Test-Path hub-ip.txt)) { $HubIP=(Get-Content hub-ip.txt -Raw).Trim() }
if (!$HubIP) { throw 'Specify -HubIP or create hub-ip.txt' }
$python=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (!(Test-Path $python)) { $python=Join-Path $PSScriptRoot '..\..\demo\csi_collect\.venv\Scripts\python.exe' }
if (Get-NetTCPConnection -State Listen -LocalPort 8780 -ErrorAction SilentlyContinue) { throw 'Port 8780 already in use' }
New-Item -ItemType Directory -Path station-data -Force | Out-Null
$proc=Start-Process -FilePath $python -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -ArgumentList @('-u','station.py','--name','PC-A','--bind',$HubIP) -RedirectStandardOutput 'station-data\hub.log' -RedirectStandardError 'station-data\hub.err' -PassThru
$proc.Id
Start-Sleep -Seconds 3
Get-Content station-data\hub.log,station-data\hub.err -Tail 3
