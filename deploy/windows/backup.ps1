#Requires -RunAsAdministrator
<#
.SYNOPSIS
  Daily encrypted database backup (schedule it with Task Scheduler as your admin account).

.DESCRIPTION
  Dumps the 'carter' database, encrypts the dump with 'age' to a public key whose
  private key is kept OFF the VPS, copies it to the destination folder (for
  example a synced cloud-drive folder), deletes the unencrypted dump, and keeps
  30 days of backups. Restoring needs the private key, so a stolen backup is unreadable.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Destination,
    # The age public key, read from a file so a long (post-quantum, age1pq1...) key
    # never has to be typed. Written once when the backup key is created (runbook step 6).
    [string] $RecipientFile = 'C:\Carter\backup-recipient.txt',
    [string] $AgeExe = 'C:\Carter\tools\age.exe',
    [string] $PgBin = 'C:\Program Files\PostgreSQL\16\bin',
    [int] $KeepDays = 30
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path $RecipientFile)) { throw "backup public key not found at $RecipientFile (see the runbook)." }
$recipient = (Get-Content $RecipientFile -Raw).Trim()
if ($recipient -notmatch '^age1[0-9a-z]+$' -or $recipient -match 'SECRET') {
    throw "$RecipientFile must hold only an age public key (age1...), never the secret key."
}
if (-not (Test-Path $AgeExe)) { throw "age not found at $AgeExe (see the runbook)." }
New-Item -ItemType Directory -Force -Path $Destination | Out-Null
& icacls $Destination /inheritance:r /grant:r 'Administrators:(OI)(CI)F' 'SYSTEM:(OI)(CI)F' | Out-Null

$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss')
$dump = Join-Path $env:TEMP "carter-$stamp.dump"
$out = Join-Path $Destination "carter-$stamp.dump.age"
try {
    # Uses the carter_owner entry in this admin account's pgpass.conf.
    & (Join-Path $PgBin 'pg_dump.exe') -h 127.0.0.1 -U carter_owner -d carter -Fc -f $dump
    if ($LASTEXITCODE -ne 0) { throw 'pg_dump failed' }
    & $AgeExe -R $RecipientFile -o $out $dump
    if ($LASTEXITCODE -ne 0) { throw 'age encryption failed' }
} finally {
    if (Test-Path $dump) { Remove-Item $dump -Force }
}
Get-ChildItem $Destination -Filter 'carter-*.dump.age' |
    Where-Object { $_.LastWriteTimeUtc -lt (Get-Date).ToUniversalTime().AddDays(-$KeepDays) } |
    Remove-Item -Force
Write-Host "Encrypted backup written: $out"
