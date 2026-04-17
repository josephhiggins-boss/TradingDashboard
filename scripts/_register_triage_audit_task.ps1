$action = New-ScheduledTaskAction -Execute 'python' -Argument '-u E:\Projects\ForexTrader\scripts\audit_triage_decisions.py --days 7 --sample 20' -WorkingDirectory 'E:\Projects\ForexTrader'
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At '11:00pm'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'ForexTrader_TriageAudit' -Action $action -Trigger $trigger -Settings $settings -Description 'Weekly audit: replay Haiku-declined cycles through Opus to check for missed setups' -Force | Out-Null
Get-ScheduledTask -TaskName 'ForexTrader_TriageAudit' | Format-List TaskName, State
