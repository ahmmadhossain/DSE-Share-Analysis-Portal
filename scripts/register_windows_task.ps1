# Registers a Windows Task Scheduler job that keeps the DSE data current.
# Runs Sunday-Thursday at 16:30 local time (set your PC clock to Bangladesh time, or adjust -At).
# Usage (PowerShell, from the dse-portal folder):   powershell -ExecutionPolicy Bypass -File scripts\register_windows_task.ps1
# Remove it later with:                              Unregister-ScheduledTask -TaskName "DSE Data Update" -Confirm:$false
param(
    [string]$Python = "python",
    [string]$At = "16:30",
    [string]$TaskName = "DSE Data Update"
)
$root = Split-Path -Parent $PSScriptRoot
$action = New-ScheduledTaskAction -Execute $Python -Argument "scripts\update_dse_data.py" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday,Monday,Tuesday,Wednesday,Thursday -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Description "Fetch new DSE daily prices into dse-portal\data\dse.db" -Force
Write-Host "Registered '$TaskName' ($At, Sun-Thu). Log: $root\logs\dse_update.log"
