$ErrorActionPreference = "SilentlyContinue"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile = Join-Path $Root ".cache\quantbot-dashboard.pid"

if (Test-Path $PidFile) {
    $ExistingPid = Get-Content $PidFile | Select-Object -First 1
    if ($ExistingPid) {
        $Process = Get-Process -Id $ExistingPid -ErrorAction SilentlyContinue
        if ($Process) {
            Stop-Process -Id $ExistingPid -Force
            Write-Host "Quantbot stopped. Process ID: $ExistingPid"
        }
    }
    Remove-Item $PidFile -Force
}

$Connections = Get-NetTCPConnection -LocalPort 8765 -ErrorAction SilentlyContinue
foreach ($Connection in $Connections) {
    $Process = Get-Process -Id $Connection.OwningProcess -ErrorAction SilentlyContinue
    if ($Process -and $Process.ProcessName -like "python*") {
        Stop-Process -Id $Connection.OwningProcess -Force
        Write-Host "Stopped remaining Quantbot server process: $($Connection.OwningProcess)"
    }
}

Write-Host "Quantbot is not running."
