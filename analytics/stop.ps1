# Stop only this checkout's analytics server on the selected loopback port.
param([ValidateRange(1,65535)][int]$Port = 8000)
$ErrorActionPreference = 'Stop'
$python = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '.venv\Scripts\python.exe')).Path
$listener = @(Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
if ($listener.Count -eq 0) { Write-Output 'Server is not running.'; return }
if ($listener.Count -ne 1) { throw 'More than one listener. No process stopped.' }
$serverId = [int]$listener[0].OwningProcess
$server = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$serverId"
$pattern = '^"?' + [regex]::Escape($python) + '"?\s+(?:-B\s+)?(?:-X\s+utf8\s+)?-m\s+analytics(?:\s|$)'
if ($server.Name -ne 'python.exe' -or $server.CommandLine -notmatch $pattern) {
    throw 'Port is not owned by this analytics environment. No process stopped.'
}
$process = Get-Process -Id $serverId
if ($process.HasExited) { return }
Stop-Process -InputObject $process
Write-Output "Server stopped on port $Port."
