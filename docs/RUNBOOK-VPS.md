# Carter VPS runbook (Phase 2: read-only, Deriv MT5 demo)

Everything here is done from your iPad through **Windows App** (Microsoft's remote
desktop app). Nothing in this phase can place a trade: the gateway is read-only
and refuses any account that is not a demo.

You will type three secrets on the VPS, never in chat or in GitHub:
your admin password, the `carter` user's password, and your Deriv MT5 demo password.

---

## 0. Rent the VPS

- Windows Server 2022 or 2025 **with desktop** (not "Core"), about 2 vCPU, 4 GB RAM, 60 GB disk.
- Save the Administrator password in a password manager **before** the server is created:
  providers usually cannot reset a Windows Administrator password (Contabo cannot); the fix is a reinstall.
- Turn on two-factor sign-in for the provider's control panel.
- Note the public IP address and the Administrator password the provider gives you.

## 1. First connection and hardening

1. On the iPad, open **Windows App** → **+** → **Add PC** → enter the IP address, and
   user `Administrator` with the provider's password.
2. Inside the VPS, open **PowerShell as administrator** and download Carter's scripts:

   ```
   $ProgressPreference='SilentlyContinue'; New-Item -ItemType Directory C:\Carter -Force | Out-Null; Invoke-WebRequest https://github.com/CarterMoreMoney/-Carter-AI-Trader/archive/refs/heads/main.zip -OutFile C:\Carter\carter.zip -UseBasicParsing; Expand-Archive C:\Carter\carter.zip C:\Carter\src -Force; cd C:\Carter\src\*\deploy\windows
   ```

   Keep it on one line: when several lines are pasted at once, later lines can be read as
   answers to a password prompt. Unpacking prints nothing for a minute; don't tap the window
   (a tap pauses PowerShell until you press Esc).

3. Run step 1 (choose your own admin name; you'll be asked for two passwords):

   ```
   powershell -ExecutionPolicy Bypass -File .\01-harden.ps1 -AdminName "yourname"
   ```

4. Sign out, add a new PC in Windows App with **your new admin account**, sign in, and
   only then run `Disable-LocalUser -Name Administrator`.

## 2. Install the software (as your admin account)

Python and Git install from an administrator PowerShell (open a new window afterwards):

```
winget install -e --id Python.Python.3.12 --scope machine --accept-package-agreements --accept-source-agreements; winget install -e --id Git.Git --scope machine --accept-package-agreements --accept-source-agreements
```

PostgreSQL 16 opens its own wizard (choose the `postgres` password there; untick Stack Builder at the end):

```
winget install -e --id PostgreSQL.PostgreSQL.16 --interactive --accept-package-agreements --accept-source-agreements
```

MetaTrader 5: deriv.com may redirect a UK/EU server to a page without the download. Use the
MetaQuotes installer instead (same terminal; you choose Deriv's server at login). In its first
screen click **Settings** and set the folder to `C:\Carter\mt5`:

```
$ProgressPreference='SilentlyContinue'; Invoke-WebRequest https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe -OutFile C:\Carter\mt5setup.exe -UseBasicParsing; Start-Process C:\Carter\mt5setup.exe
```

If it installed to `C:\Program Files\MetaTrader 5` instead, copy it:
`robocopy "C:\Program Files\MetaTrader 5" C:\Carter\mt5 /E`. To log in, use **File → Login to Trade
Account**; if the server list lacks Deriv, use **File → Open an Account**, pick the Deriv company
whose server matches your demo server (`Deriv-Demo` belongs to *Deriv.com Limited*), then
**Connect with an existing trade account**.

Reference list (all from official sources):

| Software | Where | Notes |
| --- | --- | --- |
| Python 3.12 (64-bit) | python.org | Tick "Add python.exe to PATH" |
| Git for Windows | git-scm.com | Defaults |
| PostgreSQL 16 | postgresql.org → Windows installer | Remember the `postgres` password; port 5432 |
| MetaTrader 5 (Deriv) | Deriv's MT5 download page | Install to `C:\Carter\mt5` |
| Sysinternals Autologon | download.sysinternals.com/files/AutoLogon.zip | Unzip into `C:\Carter\tools` |
| Tailscale (recommended) | tailscale.com | Sign in on the VPS and on your iPad |
| age (for backups) | github.com/FiloSottile/age releases | Put `age.exe` in `C:\Carter\tools` |

Make MT5 portable: create a shortcut to `C:\Carter\mt5\terminal64.exe /portable`, open it
once, sign in to your **Deriv MT5 demo** account (Standard), then in
**Tools → Options**:

- **Charts:** set **Max bars in chart** to **Unlimited** (needed for history exports).
- **Expert Advisors:** tick **Allow algorithmic trading** (only used from Phase 4).

Close MT5. Carter will open and sign it in from now on.

Then, in an administrator PowerShell in the `deploy\windows` folder:

```
powershell -ExecutionPolicy Bypass -File .\02-install-carter.ps1
```

It asks for the `postgres` password and lets you choose passwords for `carter_owner` and
`carter_app`. Keep them in a password manager.

## 3. Automatic sign-in for `carter`

Run `Autologon64.exe`, enter user `carter`, domain `.` (this computer) and the `carter`
password, and click **Enable**. Windows stores it encrypted; after any restart the VPS signs
in as `carter` by itself and the screen locks straight away.

## 4. Connect Carter (signed in as `carter`)

Sign out, then sign in as `carter` in Windows App. In a normal (not administrator) PowerShell:

```
cd C:\Carter\app\deploy\windows
powershell -ExecutionPolicy Bypass -File .\03-carter-user.ps1
```

It asks for the `carter_app` password, then for your **Deriv MT5 demo** login number, server
and password (hidden). Then, on a weekday while the market is open:

```
C:\Carter\venv\Scripts\python.exe -m carter.gateway measure-offset
Start-ScheduledTask -TaskName "Carter - watchdog"
C:\Carter\venv\Scripts\python.exe -m carter.ops preflight
```

Preflight lists every check. In Phase 2, expect **ledger** to fail until the $100 ledger
is opened, and **algo trading** to show as a warning; everything else should pass.

Then produce the symbol report and send it to Claude (no secrets in it):

```
C:\Carter\venv\Scripts\python.exe -m carter.symbols --out C:\Carter\symbol-report.md
```

## 5. Lock down remote desktop (after Tailscale works)

While connected **through Tailscale** (use the VPS's Tailscale address in Windows App), run in
an administrator PowerShell:

```
powershell -ExecutionPolicy Bypass -File .\01-harden.ps1 -AdminName "yourname" -RestrictRdpToTailscale
```

Remote desktop then no longer answers on the public internet.

## 6. Backups

As your admin account (administrator PowerShell). Install age into `C:\Carter\tools`:

```
$ProgressPreference='SilentlyContinue'; $a=(Invoke-RestMethod https://api.github.com/repos/FiloSottile/age/releases/latest).assets | ? name -like '*windows-amd64.zip'; Invoke-WebRequest $a.browser_download_url -OutFile $env:TEMP\age.zip -UseBasicParsing; Expand-Archive $env:TEMP\age.zip $env:TEMP\age -Force; Copy-Item $env:TEMP\age\age\age*.exe C:\Carter\tools\; C:\Carter\tools\age.exe --version
```

Create the key in memory, copy only the secret line to the clipboard, and save it in your
password manager (iPad Passwords: website `backup.carter.local`, user `age`). It is never
written to the VPS's disk. Then save the public key to `C:\Carter\backup-recipient.txt`:

```
$k = & C:\Carter\tools\age-keygen.exe; ($k | Select-String 'AGE-SECRET').Line | Set-Clipboard
(($k | Select-String 'public key').Line -replace '^# public key: ','').Trim() | Set-Content C:\Carter\backup-recipient.txt -Encoding ascii; Remove-Variable k; Set-Clipboard -Value ' '
```

If the key was already cleared from memory, paste the secret key into a hidden prompt to
recreate the public key: `$s = Read-Host -AsSecureString` then
`[Runtime.InteropServices.Marshal]::PtrToStringUni([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)) | C:\Carter\tools\age-keygen.exe -y | Set-Content C:\Carter\backup-recipient.txt -Encoding ascii`.

Give the backup its database login (`carter_owner`, in your admin account's pgpass.conf), run
one backup by hand, then schedule it nightly (S4U: runs signed out, stores no password):

```
powershell -ExecutionPolicy Bypass -File C:\Carter\app\deploy\windows\backup.ps1 -Destination C:\CarterBackups
```

Backups on the VPS's own disk protect against mistakes and database damage, not against
losing the VPS; add an off-server copy later. Test a restore once a month.

## Everyday rules

- **Close** the Windows App window to leave; never choose **Sign out** as `carter`
  (that stops MT5 and the gateway). If it happens, restart the VPS.
- Alerts (restarts, crash loops, suspicious sign-ins) are written to
  `%LOCALAPPDATA%\Carter\alerts.jsonl` until the mobile app delivers them (Phase 8).
- Never paste a password into chat, GitHub or an email.
