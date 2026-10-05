[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'maintenance_gate.ps1')
$logsDirectory = Join-Path $projectRoot "logs"
$logPath = Join-Path $logsDirectory "telegram_control.log"
$lockPath = Join-Path $logsDirectory "telegram_control.lock"
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

New-Item -ItemType Directory -Path $logsDirectory -Force | Out-Null

function Add-Utf8LogLine {
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Text)

    [System.IO.File]::AppendAllText(
        $logPath,
        $Text + [Environment]::NewLine,
        $utf8NoBom
    )
}

function Write-RunLog {
    param([Parameter(Mandatory = $true)][string]$Message)

    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $Message"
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
    Write-RunLog "Another Telegram control worker is already active; skipping."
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
    Set-Location -LiteralPath $projectRoot
    if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
        throw "Virtual environment Python was not found at .venv\Scripts\python.exe."
    }
    Write-RunLog "Starting Telegram control worker"

    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $pythonPath
    $startInfo.Arguments = "-m app.telegram.control_runner"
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
    foreach ($line in @($stdoutTask.Result, $stderrTask.Result) -split "`r?`n") {
        if ($line.Length -gt 0) {
            Add-Utf8LogLine $line
            Write-Output $line
        }
    }
    if ($processExitCode -ne 0) {
        $exitCode = $processExitCode
        Write-RunLog "Telegram control worker failed with exit code $processExitCode."
    }
    else {
        Write-RunLog "Telegram control worker stopped successfully."
    }
}
catch {
    $exitCode = 1
    Write-RunLog "Telegram control launcher failed: $($_.Exception.Message)"
}
finally {
    Exit-MaintenanceGate $maintenanceGate
    $lockStream.Dispose()
}

exit $exitCode
