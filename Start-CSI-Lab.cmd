@echo off
setlocal
pushd "%~dp0" || exit /b 1
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Start-Lab.ps1" -OpenBrowser
if errorlevel 1 (
    echo CSI Lab startup failed. Check the message above.
    pause
    popd
    exit /b 1
)
popd
