<#
.SYNOPSIS
  Step 3 (signed in as 'carter', NOT as an administrator): connect Carter to
  the database and MT5, and start the watchdog at every sign-in.

.DESCRIPTION
  - Stores the carter_app database password in PostgreSQL's per-user password
    file, readable only by 'carter' (it never goes into environment variables).
  - Runs 'store-credentials' so you type the MT5 demo login into a hidden prompt;
    it is saved encrypted for this Windows user only.
  - Registers two sign-in tasks: lock the screen, and start the watchdog (which
    starts the gateway and restarts it if needed).
#>
[CmdletBinding()]
param([string] $Root = 'C:\Carter')
$ErrorActionPreference = 'Stop'

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if ($identity.Name -notmatch '\\carter$') { throw "Run this signed in as 'carter' (you are $($identity.Name))." }
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "'carter' must not be an administrator."
}
$python = Join-Path $Root 'venv\Scripts\python.exe'

Write-Host '== Database connection (no password in environment variables)'
$pgDir = Join-Path $env:APPDATA 'postgresql'
New-Item -ItemType Directory -Force -Path $pgDir | Out-Null
$appPw = Read-Host -AsSecureString 'carter_app database password (from step 2)'
$plain = [Runtime.InteropServices.Marshal]::PtrToStringUni([Runtime.InteropServices.Marshal]::SecureStringToBSTR($appPw))
$pgpass = Join-Path $pgDir 'pgpass.conf'
# pgpass format: backslashes and colons inside the password must be escaped.
$escaped = $plain.Replace('\', '\\').Replace(':', '\:')
Set-Content -Path $pgpass -Value "127.0.0.1:5432:carter:carter_app:$escaped" -Encoding ascii
& icacls $pgpass /inheritance:r /grant:r "$($identity.Name):F" | Out-Null
[Environment]::SetEnvironmentVariable('CARTER_DATABASE_URL', 'postgresql://carter_app@127.0.0.1:5432/carter', 'User')
$pgBin = 'C:\Program Files\PostgreSQL\16\bin'
$userPath = [Environment]::GetEnvironmentVariable('PATH', 'User')
if (-not ($userPath -split ';' -contains $pgBin)) {
    [Environment]::SetEnvironmentVariable('PATH', (@($userPath, $pgBin) -join ';').Trim(';'), 'User')
}

Write-Host '== MT5 demo login (typed into a hidden prompt, stored encrypted)'
$login = (Read-Host 'MT5 login number').Trim()
if ($login -notmatch '^\d+$') { throw 'The MT5 login number must be digits only.' }
$server = (Read-Host 'MT5 server name (for example Deriv-Demo)').Trim()
# PowerShell's own hidden prompt: pasting works in every console window.
$p1 = Read-Host -AsSecureString 'MT5 password (nothing shows as you type or paste)'
$p2 = Read-Host -AsSecureString 'MT5 password again'
$a = [Runtime.InteropServices.Marshal]::PtrToStringUni([Runtime.InteropServices.Marshal]::SecureStringToBSTR($p1))
$b = [Runtime.InteropServices.Marshal]::PtrToStringUni([Runtime.InteropServices.Marshal]::SecureStringToBSTR($p2))
if ($a -ne $b) { throw 'The MT5 passwords did not match. Nothing was saved; run this script again.' }
# Piped to Python as UTF-8 so it never appears in a command line or environment variable.
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$a | & $python -m carter.gateway store-credentials --login $login --server $server --password-stdin
$a = $null; $b = $null
if ($LASTEXITCODE -ne 0) { throw 'Storing the MT5 login failed.' }
$config = Join-Path $env:LOCALAPPDATA 'Carter\gateway.json'
if (-not (Test-Path $config)) {
    @{ terminal_path = (Join-Path $Root 'mt5\terminal64.exe') } | ConvertTo-Json | Set-Content -Path $config -Encoding utf8
}

Write-Host '== Sign-in tasks'
$me = $identity.Name
$lock = New-ScheduledTaskAction -Execute 'rundll32.exe' -Argument 'user32.dll,LockWorkStation'
Register-ScheduledTask -TaskName 'Carter - lock screen at sign-in' -Force `
    -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $me) -Action $lock | Out-Null
$watch = New-ScheduledTaskAction -Execute $python -Argument '-m carter.ops watchdog' -WorkingDirectory (Join-Path $Root 'app')
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName 'Carter - watchdog' -Force -Settings $settings `
    -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $me) -Action $watch | Out-Null

Write-Host ''
Write-Host 'Done. Next (on a weekday, market open):' -ForegroundColor Green
Write-Host "  & '$python' -m carter.gateway measure-offset"
Write-Host "  Start-ScheduledTask -TaskName 'Carter - watchdog'"
Write-Host "  & '$python' -m carter.ops preflight"
