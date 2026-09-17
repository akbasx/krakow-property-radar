[CmdletBinding()]
param(
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$logsDirectory = Join-Path $projectRoot "logs"
$logPath = Join-Path $logsDirectory "daily_top_picks.log"
$lockPath = Join-Path $logsDirectory "daily_top_picks.lock"
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"

New-Item -ItemType Directory -Path $logsDirectory -Force | Out-Null

function Write-RunLog {
    param([Parameter(Mandatory = $true)][string]$Message)

    $timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "[$timestamp] $Message"
    Add-Content -LiteralPath $logPath -Value $line -Encoding UTF8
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
try {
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
    Write-RunLog "Command: .venv\Scripts\python.exe $($runnerArguments -join ' ')"

    $processOutput = & $pythonPath @runnerArguments 2>&1
    $processExitCode = $LASTEXITCODE
    foreach ($outputLine in $processOutput) {
        $text = $outputLine.ToString()
        Add-Content -LiteralPath $logPath -Value $text -Encoding UTF8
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
    $lockStream.Dispose()
}

exit $exitCode
