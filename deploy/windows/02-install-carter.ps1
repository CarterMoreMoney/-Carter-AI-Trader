#Requires -RunAsAdministrator
<#
.SYNOPSIS
  Step 2 (as your admin account): install Carter, its database and folder permissions.

.DESCRIPTION
  Expects Python 3.12, Git, PostgreSQL 16 and MetaTrader 5 (portable, in
  C:\Carter\mt5) to be installed already; the runbook shows how. Then:
  - clones or updates the repository into C:\Carter\app and installs it;
  - creates the 'carter' database with two roles: carter_owner (runs
    migrations) and carter_app (what Carter uses day to day), which can read
    and add rows but can never change or delete audit, ledger, snapshot or
    contract-history rows;
  - restricts C:\Carter so only administrators and the carter user can use it.
#>
[CmdletBinding()]
param(
    [string] $Repo = 'https://github.com/CarterMoreMoney/-Carter-AI-Trader.git',
    [string] $Root = 'C:\Carter',
    [string] $PgBin = 'C:\Program Files\PostgreSQL\16\bin'
)
$ErrorActionPreference = 'Stop'

function Read-Secret([string] $Prompt) {
    $s = Read-Host -AsSecureString $Prompt
    [Runtime.InteropServices.Marshal]::PtrToStringUni([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))
}
function Assert-Exists([string] $Path, [string] $What) {
    if (-not (Test-Path $Path)) { throw "$What not found at $Path. See the runbook." }
}

Write-Host '== Prerequisites'
$python = (& py -3.12 -c 'import sys; print(sys.executable)').Trim()
Assert-Exists $python 'Python 3.12'
Get-Command git -ErrorAction Stop | Out-Null
Assert-Exists (Join-Path $PgBin 'psql.exe') 'PostgreSQL 16'
Assert-Exists (Join-Path $Root 'mt5\terminal64.exe') 'MetaTrader 5 (portable)'

Write-Host '== Carter code'
$app = Join-Path $Root 'app'
if (Test-Path (Join-Path $app '.git')) { git -C $app pull --ff-only } else { git clone $Repo $app }
$venv = Join-Path $Root 'venv'
if (-not (Test-Path $venv)) { & $python -m venv $venv }
& (Join-Path $venv 'Scripts\python.exe') -m pip install --upgrade pip
& (Join-Path $venv 'Scripts\python.exe') -m pip install -e $app

Write-Host '== Database'
$env:PGPASSWORD = Read-Secret 'Password of the PostgreSQL superuser (postgres) chosen at install'
$psql = Join-Path $PgBin 'psql.exe'
$ownerPw = Read-Secret 'Choose a password for carter_owner (migrations)'
$appPw = Read-Secret 'Choose a password for carter_app (daily use)'
$sql = @"
DO `$`$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'carter_owner') THEN
    CREATE ROLE carter_owner LOGIN PASSWORD '$($ownerPw.Replace("'", "''"))';
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'carter_app') THEN
    CREATE ROLE carter_app LOGIN PASSWORD '$($appPw.Replace("'", "''"))';
  END IF;
END `$`$;
"@
& $psql -X -v ON_ERROR_STOP=1 -U postgres -h 127.0.0.1 -c $sql
$exists = & $psql -X -tA -U postgres -h 127.0.0.1 -c "SELECT 1 FROM pg_database WHERE datname='carter'"
if ($exists -ne '1') { & $psql -X -v ON_ERROR_STOP=1 -U postgres -h 127.0.0.1 -c 'CREATE DATABASE carter OWNER carter_owner' }
Remove-Item Env:\PGPASSWORD

$env:PATH = "$PgBin;$env:PATH"
$ownerUrl = "postgresql://carter_owner:$([uri]::EscapeDataString($ownerPw))@127.0.0.1:5432/carter"
& (Join-Path $venv 'Scripts\python.exe') -m carter.db.migrate --database-url $ownerUrl
$env:PGPASSWORD = $ownerPw
$grants = @'
GRANT CONNECT ON DATABASE carter TO carter_app;
GRANT USAGE ON SCHEMA public TO carter_app;
GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA public TO carter_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO carter_app;
GRANT UPDATE ON users, user_roles, refresh_tokens, trading_state, symbols, ledgers TO carter_app;
GRANT DELETE ON user_roles TO carter_app;
REVOKE UPDATE, DELETE, TRUNCATE ON audit_log, ledger_entries, account_snapshots, symbol_specs,
    schema_migrations FROM carter_app;
ALTER DEFAULT PRIVILEGES FOR ROLE carter_owner IN SCHEMA public
    GRANT SELECT, INSERT ON TABLES TO carter_app;
ALTER DEFAULT PRIVILEGES FOR ROLE carter_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO carter_app;
'@
& $psql -X -v ON_ERROR_STOP=1 -U carter_owner -h 127.0.0.1 -d carter -c $grants
Remove-Item Env:\PGPASSWORD
Write-Host 'carter_app can add records but never change or delete audit, ledger or snapshot rows.'

Write-Host '== Folder permissions'
& icacls $Root /inheritance:r /grant:r 'Administrators:(OI)(CI)F' 'SYSTEM:(OI)(CI)F' 'carter:(OI)(CI)RX' | Out-Null
& icacls (Join-Path $Root 'mt5') /grant 'carter:(OI)(CI)M' | Out-Null
Write-Host "Only administrators and 'carter' can use $Root; MT5's folder is writable by 'carter'."

Write-Host ''
Write-Host 'Done. Next (see the runbook): set up automatic sign-in for carter with Autologon,' -ForegroundColor Green
Write-Host 'then sign in as carter and run 03-carter-user.ps1. Keep the carter_app password for that step.'
