[CmdletBinding()]
param(
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$logsDirectory = Join-Path $projectRoot "logs"
$logPath = Join-Path $logsDirectory "property_radar.log"
$lockPath = Join-Path $logsDirectory "property_radar.lock"
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

New-Item -ItemType Directory -Path $logsDirectory -Force | Out-Null

function Write-RunLog {
    param([Parameter(Mandatory = $true)][string]$Message)

    $timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "[$timestamp] $Message"
    Add-Utf8LogLine $line
    Write-Output $line
}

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

try {
    $lockStream = [System.IO.File]::Open(
        $lockPath,
        [System.IO.FileMode]::OpenOrCreate,
        [System.IO.FileAccess]::ReadWrite,
        [System.IO.FileShare]::None
    )
}
catch [System.IO.IOException] {
    Write-RunLog "Another run is already active; skipping."
    exit 0
}

$exitCode = 0
try {
    Write-RunLog "Starting property radar run"
    Set-Location -LiteralPath $projectRoot

    if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
        throw "Virtual environment Python was not found at .venv\Scripts\python.exe."
    }

    $runnerArguments = @("-m", "app.monitoring.gmail_runner")
    if ($DryRun) {
        $runnerArguments += "--dry-run"
        Write-RunLog "Dry-run mode enabled; SQLite writes and Telegram delivery are disabled."
    }

    $processOutput = & $pythonPath @runnerArguments 2>&1
    $processExitCode = $LASTEXITCODE
    foreach ($outputLine in $processOutput) {
        $text = $outputLine.ToString()
        Add-Utf8LogLine $text
        Write-Output $text
    }

    if ($processExitCode -ne 0) {
        $exitCode = $processExitCode
        Write-RunLog "Property radar process failed with exit code $processExitCode."
    }
    else {
        Write-RunLog "Completed successfully"
    }
}
catch {
    $exitCode = 1
    Write-RunLog "Property radar launcher failed: $($_.Exception.Message)"
}
finally {
    $lockStream.Dispose()
}

exit $exitCode
