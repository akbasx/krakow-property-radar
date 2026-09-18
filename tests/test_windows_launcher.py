"""Static safety checks for the Windows Task Scheduler launcher."""

from pathlib import Path


def test_property_radar_launcher_uses_native_exit_code_not_stderr() -> None:
    script = Path("scripts/run_property_radar.ps1").read_text(encoding="utf-8")

    assert "$startInfo.RedirectStandardError = $true" in script
    assert "$stderrTask = $process.StandardError.ReadToEndAsync()" in script
    assert "$processExitCode = $process.ExitCode" in script
    assert "$LASTEXITCODE" not in script
    assert 'if ($processExitCode -ne 0)' in script
    assert "Add-Utf8LogLine $text" in script
