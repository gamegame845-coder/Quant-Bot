$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$CacheDir = Join-Path $Root ".cache"
$ReportDir = Join-Path $Root "reports"
$PidFile = Join-Path $CacheDir "quantbot-dashboard.pid"
$ErrLog = Join-Path $ReportDir "dashboard.err.log"
$Url = "http://127.0.0.1:8765/"

New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
New-Item -ItemType Directory -Force -Path $ReportDir | Out-Null

if (Test-Path $PidFile) {
    $ExistingPid = Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($ExistingPid) {
        $ExistingProcess = Get-Process -Id $ExistingPid -ErrorAction SilentlyContinue
        if ($ExistingProcess) {
            Write-Host "Quantbot is already running at $Url"
            Write-Host "Process ID: $ExistingPid"
            exit 0
        }
    }
}

$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    $Python = "python"
}

$ProcessInfo = [System.Diagnostics.ProcessStartInfo]::new()
$ProcessInfo.FileName = $Python
$ProcessInfo.Arguments = "dashboard.py"
$ProcessInfo.WorkingDirectory = $Root
$ProcessInfo.UseShellExecute = $true
$ProcessInfo.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden

$Process = [System.Diagnostics.Process]::Start($ProcessInfo)
if (-not $Process) {
    throw "Quantbot server could not be started."
}

Set-Content -Path $PidFile -Value $Process.Id -Encoding ASCII
Start-Sleep -Milliseconds 900

try {
    $Response = Invoke-WebRequest -UseBasicParsing $Url -TimeoutSec 5
    if ($Response.StatusCode -eq 200) {
        Write-Host "Quantbot started successfully."
        Write-Host "Open: $Url"
        Write-Host "Process ID: $($Process.Id)"
        exit 0
    }
} catch {
    Write-Host "Quantbot started, but it is not responding yet."
    Write-Host "Open after a moment: $Url"
    Write-Host "Error log: $ErrLog"
    exit 1
}
