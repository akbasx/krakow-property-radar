[CmdletBinding()]
param(
    [ValidateSet('Snapshot', 'StopTask', 'StartTask', 'EnableTask', 'DisableTask')]
    [string]$Operation = 'Snapshot',
    [ValidateSet('Krakow Property Radar', 'Krakow Property Radar - Telegram Control',
        'Krakow Property Radar - Daily Top Picks')]
    [string]$TaskName,
    [string]$ProductionRoot,
    [string]$ExpectedArguments,
    [string]$ExpectedExecutable,
    [AllowEmptyString()][string]$ExpectedWorkingDirectory,
    [switch]$Execute
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$names = @('Krakow Property Radar', 'Krakow Property Radar - Telegram Control',
    'Krakow Property Radar - Daily Top Picks')
if ($Operation -ne 'Snapshot') {
    if (-not $TaskName) { throw 'TaskName is required.' }
    $task = Get-ScheduledTask -TaskName $TaskName -TaskPath '\'
    if (@($task.Actions).Count -ne 1 -or -not $ExpectedArguments -or
        -not $ExpectedExecutable -or
        $task.Actions[0].Arguments -cne $ExpectedArguments -or
        $task.Actions[0].Execute -cne $ExpectedExecutable -or
        [string]$task.Actions[0].WorkingDirectory -cne $ExpectedWorkingDirectory) {
        throw 'Task action changed/unverified; refusing mutation.'
    }
    if (-not $Execute) {
        [pscustomobject]@{dry_run = $true; operation = $Operation; task = $TaskName} |
            ConvertTo-Json -Compress
        return
    }
    if ($Operation -eq 'StartTask') {
        if ($TaskName -eq 'Krakow Property Radar - Daily Top Picks') {
            throw 'Maintenance never starts Daily Top Picks.'
        }
        if (-not $task.Settings.Enabled) { throw 'Refusing to start a disabled task.' }
        Start-ScheduledTask -InputObject $task
    } elseif ($Operation -eq 'StopTask') {
        Stop-ScheduledTask -InputObject $task
    } elseif ($Operation -eq 'EnableTask') {
        Enable-ScheduledTask -InputObject $task | Out-Null
    } else {
        Disable-ScheduledTask -InputObject $task | Out-Null
    }
    return
}

$tasks = @(foreach ($name in $names) {
    try {
        $task = Get-ScheduledTask -TaskName $name -TaskPath '\'
        $info = Get-ScheduledTaskInfo -InputObject $task
        [pscustomobject]@{
            name = $name; state = $task.State.ToString(); enabled = [bool]$task.Settings.Enabled
            last_result = [long]$info.LastTaskResult
            last_run = $info.LastRunTime.ToUniversalTime().ToString('o')
            actions = @($task.Actions | ForEach-Object {
                [pscustomobject]@{executable = $_.Execute; arguments = $_.Arguments;
                    working_directory = $_.WorkingDirectory}
            })
            error = $null
        }
    } catch {
        # Do not print exception contents or raw command lines (may contain credentials).
        [pscustomobject]@{name = $name; state = 'Unknown'; enabled = $null;
            last_result = $null; last_run = $null; actions = @(); error = 'Task inspection failed'}
    }
})
$processes = @(Get-CimInstance Win32_Process | ForEach-Object {
    [pscustomobject]@{
        pid = [int]$_.ProcessId; parent_pid = [int]$_.ParentProcessId; name = $_.Name
        executable = $_.ExecutablePath; command_line = $_.CommandLine
        created = if ($_.CreationDate) { $_.CreationDate.ToFileTimeUtc().ToString() } else { $null }
    }
})
$extraTasks = @()
if ($ProductionRoot) {
    # Inspect additional restart paths; never mutate them. Avoid returning arbitrary arguments.
    $extraTasks = @(Get-ScheduledTask | Where-Object {
        $candidate = $_
        if ($candidate.TaskPath -eq '\' -and $names -contains $candidate.TaskName) {
            return $false
        }
        foreach ($action in $candidate.Actions) {
            $arguments = [string]$action.Arguments
            if ($arguments.IndexOf($ProductionRoot, [StringComparison]::OrdinalIgnoreCase) -ge 0 -or
                $arguments -match 'run_(property_radar|telegram_control|daily_top_picks)\.ps1' -or
                $arguments -match 'app\.(monitoring|telegram)\.' -or
                ([string]$action.WorkingDirectory).TrimEnd('\') -ieq $ProductionRoot.TrimEnd('\') -or
                ([string]$action.Execute).IndexOf($ProductionRoot,
                    [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                return $true
            }
        }
        return $false
    } | ForEach-Object { [pscustomobject]@{name = $_.TaskName; path = $_.TaskPath} })
}
[pscustomobject]@{tasks = $tasks; processes = $processes; extra_tasks = $extraTasks} |
    ConvertTo-Json -Depth 6 -Compress
