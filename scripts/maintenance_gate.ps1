# Shared with maintenance_session.py. Hold ONLY around barrier publication/removal
# or launcher check + child spawn. Never hold while waiting for a Python child.
function Enter-MaintenanceGate {
    param([Parameter(Mandatory = $true)][string]$Root)
    $normalized = [System.IO.Path]::GetFullPath($Root).TrimEnd('\').ToLowerInvariant()
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hash = [BitConverter]::ToString($sha.ComputeHash(
            [System.Text.Encoding]::UTF8.GetBytes($normalized))).Replace('-', '').ToLowerInvariant()
    } finally { $sha.Dispose() }
    $mutex = New-Object System.Threading.Mutex($false, "Global\KrakowPropertyRadarMaintenance_$hash")
    try {
        try { $acquired = $mutex.WaitOne(30000) }
        catch [System.Threading.AbandonedMutexException] { $acquired = $true }
        if (-not $acquired) { throw 'Maintenance startup gate timed out; refusing launch.' }
        return $mutex
    } catch { $mutex.Dispose(); throw }
}

function Test-MaintenanceBarrier {
    param([Parameter(Mandatory = $true)][string]$Root)
    # Any object at active, even a file or corrupt/incomplete directory, blocks.
    # Access errors fail closed. No parsing/expiry/automatic stale-marker removal.
    $active = Join-Path $Root '.maintenance\active'
    $directory = Join-Path $Root '.maintenance'
    try { $attributes = [System.IO.File]::GetAttributes($directory) }
    catch [System.IO.FileNotFoundException] { return $false }
    catch [System.IO.DirectoryNotFoundException] { return $false }
    if (($attributes -band [System.IO.FileAttributes]::Directory) -eq 0 -or
        ($attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'Maintenance state directory invalid; refusing launch.'
    }
    try { [void][System.IO.File]::GetAttributes($active); return $true }
    catch [System.IO.FileNotFoundException] { return $false }
}

function Exit-MaintenanceGate {
    param($Gate)
    if ($null -ne $Gate) {
        try { $Gate.ReleaseMutex() } finally { $Gate.Dispose() }
    }
}
