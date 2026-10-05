[CmdletBinding()]
param(
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'maintenance_gate.ps1')
$logsDirectory = Join-Path $projectRoot "logs"
$logPath = Join-Path $logsDirectory "daily_top_picks.log"
$lockPath = Join-Path $logsDirectory "daily_top_picks.lock"
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

# Keep the Python pipe, PowerShell's native-process decoder, and console on UTF-8.
# This is required for deterministic behavior in Windows PowerShell 5.1 and Task Scheduler.
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

New-Item -ItemType Directory -Path $logsDirectory -Force | Out-Null

function Add-Utf8LogLine {
    param(
        [Parameter(Mandatory = $true)]
        [AllowEmptyString()]
        [string]$Text
    )

    [System.IO.File]::AppendAllText(
        $logPath,
        $Text + [Environment]::NewLine,
        $utf8NoBom
    )
}

function Write-RunLog {
    param([Parameter(Mandatory = $true)][string]$Message)

    $timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "[$timestamp] $Message"
    Add-Utf8LogLine $line
    Write-Output $line
}

try {
    $lockStream = [System.IO.File]::Open(
        $lockPath,
        [System.IO.FileMode]::OpenOrCreate,
        [System.IO.FileAccess]::ReadWrite,
        [System.IO.FileShare]::None
    )
}
catch [System.IO.IOException] {
    Write-RunLog "Another Daily Top Picks run is already active; skipping."
    exit 0
}

$exitCode = 0
$maintenanceGate = $null
try {
    $maintenanceGate = Enter-MaintenanceGate -Root $projectRoot
    if (Test-MaintenanceBarrier -Root $projectRoot) {
        Write-RunLog 'Maintenance barrier active; refusing to spawn writer.'
        exit 0
    }
    $mode = if ($DryRun) { "dry-run" } else { "production" }
    Write-RunLog "Starting Daily Top Picks run"
    Write-RunLog "Mode: $mode"
    Set-Location -LiteralPath $projectRoot

    if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
        throw "Virtual environment Python was not found at .venv\Scripts\python.exe."
    }

    $runnerArguments = @(
        "-m", "app.monitoring.top_picks",
        "--daily-balanced",
        "--apartments", "3",
        "--houses", "3"
    )
    if (-not $DryRun) {
        $runnerArguments += "--send"
        $env:PROPERTY_RADAR_EXTERNAL_DELIVERY_LOCK = "daily_top_picks"
    }
    $displayArguments = [string]::Join(" ", [string[]]$runnerArguments)
    Write-RunLog "Command: .venv\Scripts\python.exe $displayArguments"

    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $pythonPath
    $startInfo.Arguments = $runnerArguments -join ' '
    $startInfo.WorkingDirectory = $projectRoot
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.StandardOutputEncoding = $utf8NoBom
    $startInfo.StandardErrorEncoding = $utf8NoBom
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $startInfo
    [void]$process.Start()
    Exit-MaintenanceGate $maintenanceGate
    $maintenanceGate = $null
    $stdoutTask = $process.StandardOutput.ReadToEndAsync()
    $stderrTask = $process.StandardError.ReadToEndAsync()
    $process.WaitForExit()
    $processExitCode = $process.ExitCode
    $processOutput = @($stdoutTask.Result, $stderrTask.Result) -split "`r?`n"
    foreach ($outputLine in $processOutput) {
        $text = $outputLine.ToString()
        Add-Utf8LogLine $text
        Write-Output $text
    }

    Write-RunLog "Process exit code: $processExitCode"
    if ($processExitCode -ne 0) {
        $exitCode = $processExitCode
        Write-RunLog "Daily Top Picks process failed."
    }
    else {
        Write-RunLog "Completed successfully"
    }
}
catch {
    $exitCode = 1
    Write-RunLog "Daily Top Picks launcher failed: $($_.Exception.Message)"
}
finally {
    Exit-MaintenanceGate $maintenanceGate
    $lockStream.Dispose()
}

exit $exitCode
