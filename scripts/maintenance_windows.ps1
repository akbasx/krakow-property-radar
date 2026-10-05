[CmdletBinding()]
param(
    [ValidateSet('Snapshot', 'StopTask', 'StartTask')][string]$Operation = 'Snapshot',
    [ValidateSet('Krakow Property Radar', 'Krakow Property Radar - Telegram Control')]
    [string]$TaskName
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$names = @('Krakow Property Radar', 'Krakow Property Radar - Telegram Control',
    'Krakow Property Radar - Daily Top Picks')
if ($Operation -ne 'Snapshot') {
    if (-not $TaskName) { throw 'TaskName is required.' }
    $task = Get-ScheduledTask -TaskName $TaskName -TaskPath '\'
    if ($Operation -eq 'StartTask') {
        if (-not $task.Settings.Enabled) { throw 'Refusing to start a disabled task.' }
        Start-ScheduledTask -InputObject $task
    } else {
        Stop-ScheduledTask -InputObject $task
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
[pscustomobject]@{tasks = $tasks; processes = $processes} | ConvertTo-Json -Depth 6 -Compress
