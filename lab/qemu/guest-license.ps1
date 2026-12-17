# Once per guest, from an elevated PowerShell: keep the session automatic and the
# evaluation licence in order. The evaluation build of October 2021 is only valid
# with the clock inside its own validity period, hence the date below.
$w = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
Set-ItemProperty $w AutoAdminLogon '1'
Set-ItemProperty $w DefaultUserName 'lab'
Set-ItemProperty $w DefaultPassword 'Lab-Pass-2026'
Set-Date -Date '2021-11-01 12:00:00'
& net.exe accounts /maxpwage:unlimited
& cscript.exe //nologo C:\Windows\System32\slmgr.vbs /rearm
"Restart the guest once (vm.sh stop, vm.sh run) for the rearm to take effect."
