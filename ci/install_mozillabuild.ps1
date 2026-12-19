# SPDX-License-Identifier: MIT
$ErrorActionPreference = 'Stop'
$installer = Join-Path $env:RUNNER_TEMP 'MozillaBuildSetup.exe'
Write-Output 'Downloading MozillaBuild installer (HTTP timeout: 180 seconds).'
Invoke-WebRequest 'https://ftp.mozilla.org/pub/mozilla/libraries/win32/MozillaBuildSetup-Latest.exe' -OutFile $installer -TimeoutSec 180 -MaximumRetryCount 2 -RetryIntervalSec 5
Write-Output ('Installer size: ' + (Get-Item -LiteralPath $installer).Length + ' bytes')
$timer = [System.Diagnostics.Stopwatch]::StartNew()
$process = Start-Process -FilePath $installer -ArgumentList '/S' -PassThru -WindowStyle Hidden
while (-not $process.WaitForExit(30000)) {
    Write-Output ('MozillaBuild install heartbeat: ' + [int]$timer.Elapsed.TotalSeconds + ' seconds, PID ' + $process.Id)
    if ($timer.Elapsed.TotalMinutes -ge 10) {
        & taskkill.exe /PID $process.Id /T /F
        throw 'MozillaBuild installation exceeded 10 minutes.'
    }
}
if ($process.ExitCode -ne 0) { throw ('MozillaBuild installation failed: ' + $process.ExitCode) }
if (-not (Test-Path -LiteralPath 'C:\mozilla-build\msys2\usr\bin\sh.exe')) { throw 'MozillaBuild shell was not installed.' }
Write-Output ('MozillaBuild installation completed in ' + [int]$timer.Elapsed.TotalSeconds + ' seconds.')
Remove-Item -LiteralPath $installer
