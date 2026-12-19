#Requires -RunAsAdministrator
<#
.SYNOPSIS
  Step 1 (as the VPS provider's Administrator): accounts, lockout, firewall,
  audit logging, remote-desktop security and the update window.

.DESCRIPTION
  Creates your own admin account and the non-admin 'carter' account (passwords
  are typed into hidden prompts), then hardens Windows. It never disables the
  built-in Administrator itself: sign in with your new admin account first,
  then follow the printed instruction. Restricting remote desktop to Tailscale
  is a separate switch, used only once you are connected through Tailscale.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $AdminName,
    [switch] $RestrictRdpToTailscale
)
$ErrorActionPreference = 'Stop'

function New-CarterUser([string] $Name, [string] $Description, [bool] $IsAdmin) {
    if (Get-LocalUser -Name $Name -ErrorAction SilentlyContinue) {
        Write-Host "User '$Name' already exists; leaving it unchanged."
    } else {
        $pw = Read-Host -AsSecureString "Choose a long, unique password for '$Name'"
        $pw2 = Read-Host -AsSecureString "Type it again"
        $a = [Runtime.InteropServices.Marshal]::PtrToStringUni([Runtime.InteropServices.Marshal]::SecureStringToBSTR($pw))
        $b = [Runtime.InteropServices.Marshal]::PtrToStringUni([Runtime.InteropServices.Marshal]::SecureStringToBSTR($pw2))
        if ($a -ne $b) { throw "Passwords for '$Name' did not match; nothing was created." }
        if ($a.Length -lt 16) { throw "Use at least 16 characters for '$Name'." }
        New-LocalUser -Name $Name -Password $pw -Description $Description -PasswordNeverExpires | Out-Null
        Write-Host "Created user '$Name'."
    }
    $group = if ($IsAdmin) { 'Administrators' } else { 'Users' }
    if (-not (Get-LocalGroupMember -Group $group -Member $Name -ErrorAction SilentlyContinue)) {
        Add-LocalGroupMember -Group $group -Member $Name
    }
    if (-not $IsAdmin -and (Get-LocalGroupMember -Group 'Administrators' -Member $Name -ErrorAction SilentlyContinue)) {
        throw "'$Name' must not be an administrator."
    }
}

Write-Host '== Accounts'
New-CarterUser -Name $AdminName -Description 'Carter VPS administrator' -IsAdmin $true
New-CarterUser -Name 'carter' -Description 'Runs MetaTrader 5 and the Carter gateway' -IsAdmin $false
# 'carter' signs in by remote desktop for step 4 (it is not an administrator).
if (-not (Get-LocalGroupMember -Group 'Remote Desktop Users' -Member 'carter' -ErrorAction SilentlyContinue)) {
    Add-LocalGroupMember -Group 'Remote Desktop Users' -Member 'carter'
}
& net accounts /lockoutthreshold:5 /lockoutduration:30 /lockoutwindow:30 | Out-Null
Write-Host 'Lockout: 5 failed sign-ins lock an account for 30 minutes.'

Write-Host '== Firewall: block all inbound except remote desktop'
Set-NetFirewallProfile -Profile Domain,Public,Private -Enabled True `
    -DefaultInboundAction Block -DefaultOutboundAction Allow -NotifyOnListen False
Enable-NetFirewallRule -DisplayGroup 'Remote Desktop'

Write-Host '== Remote desktop: Network Level Authentication on'
Set-ItemProperty -Path 'HKLM:\System\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp' `
    -Name UserAuthentication -Value 1

if ($RestrictRdpToTailscale) {
    $ts = Get-NetAdapter -Name 'Tailscale' -ErrorAction SilentlyContinue
    if (-not $ts -or $ts.Status -ne 'Up') {
        throw 'Tailscale is not connected on this VPS. Install and sign in to Tailscale first.'
    }
    Get-NetFirewallRule -DisplayGroup 'Remote Desktop' | Set-NetFirewallRule -InterfaceAlias 'Tailscale'
    Write-Host 'Remote desktop now accepts connections only through Tailscale.'
}

Write-Host '== Audit logging for sign-ins and account changes (feeds the watchdog alerts)'
& auditpol /set /subcategory:'Logon' /success:enable /failure:enable | Out-Null
& auditpol /set /subcategory:'User Account Management' /success:enable /failure:enable | Out-Null
& auditpol /set /subcategory:'Security Group Management' /success:enable /failure:enable | Out-Null

Write-Host '== Windows Update: install and restart only on Saturday 02:00 (markets closed)'
$wu = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
New-Item -Path $wu -Force | Out-Null
Set-ItemProperty -Path $wu -Name NoAutoUpdate -Value 0
Set-ItemProperty -Path $wu -Name AUOptions -Value 4
Set-ItemProperty -Path $wu -Name ScheduledInstallDay -Value 7
Set-ItemProperty -Path $wu -Name ScheduledInstallTime -Value 2

Write-Host ''
Write-Host 'Done. Next:' -ForegroundColor Green
Write-Host "  1. Sign out, then sign in as '$AdminName' to prove it works."
Write-Host "  2. As '$AdminName', disable the provider's account:  Disable-LocalUser -Name Administrator"
Write-Host '  3. Continue with 02-install-carter.ps1.'
