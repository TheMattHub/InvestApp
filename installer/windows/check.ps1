# Installs InvestApp-Setup.exe as a person would get it, uses it, updates it and removes it.
# Meant for the build machine: it removes InvestApp and its records at the end.
param([Parameter(Mandatory)][string]$Setup)
$ErrorActionPreference = "Stop"

$url = "http://127.0.0.1:8765"
$app = "$env:LOCALAPPDATA\Programs\InvestApp"
$records = "$env:LOCALAPPDATA\InvestApp"
$menu = "$([Environment]::GetFolderPath('Programs'))\InvestApp"
$desktop = "$([Environment]::GetFolderPath('Desktop'))\InvestApp.lnk"
$login = "$([Environment]::GetFolderPath('Startup'))\InvestApp.lnk"
if ((Test-Path $app) -or (Test-Path $records)) { throw "InvestApp is already installed here" }

function Check($what, $ok) {
  if (-not $ok) {
    Get-Content "$records\data\logs\web.log" -Tail 60 -ErrorAction SilentlyContinue
    Get-Content "$env:TEMP\setup.log" -Tail 60 -ErrorAction SilentlyContinue
    throw "failed: $what"
  }
  "ok: $what"
}
function Run($file, $arguments) { (Start-Process $file -ArgumentList $arguments -Wait -PassThru).ExitCode }
function Install($tasks) {
  $code = Run $Setup "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=`"$env:TEMP\setup.log`" /TASKS=`"$tasks`""
  Check "setup finished" ($code -eq 0)
}
function Up { try { (Invoke-RestMethod "$url/health" -TimeoutSec 5).status -eq "ok" } catch { $false } }
function WaitUp { foreach ($i in 1..120) { if (Up) { return $true }; Start-Sleep 1 }; $false }
# Not Run: Start-Process -Wait would also wait for the server that the launcher leaves running.
function Launch($folder, $command) {
  $p = Start-Process "$folder\python\pythonw.exe" -ArgumentList "-m investapp.windows_app $command" -PassThru
  $null = $p.Handle  # without it, ExitCode stays empty
  if (-not $p.WaitForExit(180000)) { return "still running after 3 minutes" }
  $p.ExitCode
}

Install "desktopicon"
Check "in the Start menu" (Test-Path "$menu\InvestApp.lnk")
Check "on the desktop" (Test-Path $desktop)
Check "not started at sign-in unless asked" (-not (Test-Path $login))
Check "not running yet" (-not (Up))

# Two quick double-clicks must give one server and no error window.
Start-Process $desktop; Start-Process $desktop
Check "opens with a double-click" (WaitUp)
Check "page" ((Invoke-WebRequest "$url/").Content -match "InvestApp")
Check "built-in lists" ((Invoke-RestMethod "$url/api/system/initialize-catalog" -Method Post).active -gt 1000)
$buy = '[{"symbol":"VWCE.DE","kind":"buy","traded_at":"2024-03-01","quantity":2.123456,"price":100.5,"currency":"EUR"}]'
$answer = Invoke-WebRequest "$url/api/transactions/" -Method Post -ContentType "application/json" -Body $buy
Check "record a purchase" ($answer.StatusCode -eq 201)
Check "records apart from the program" ((Test-Path "$records\data\investapp.db") -and -not (Test-Path "$app\app\data\investapp.db"))
Start-Sleep 3
$servers = @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -like "$app\*" })
Check "one program running" ($servers.Count -eq 1)
Check "command line" ((cmd /c "`"$app\investapp.cmd`" status") -join " " -match "running")
& "$app\python\python.exe" -c "import anthropic, zoneinfo; zoneinfo.ZoneInfo('Europe/Rome')"
Check "AI library and time zones inside" ($LASTEXITCODE -eq 0)

# An update over the running app. A file the new version doesn't have must go.
"old" | Set-Content "$app\app\src\investapp\left_over.py"
Install "desktopicon,autostart"
Check "stopped for the update" (-not (Up))
Check "copy saved before the update" (Get-ChildItem "$records\data\backups\*.gz")
Check "old files gone" (-not (Test-Path "$app\app\src\investapp\left_over.py"))
Check "starts at sign-in when asked" (Test-Path $login)
Check "starts" ((Launch $app "start") -eq 0)
Check "purchase kept" ((Invoke-WebRequest "$url/api/transactions/").Content -match "2.123456")

# Uninstalling stops the app and keeps the records.
Check "uninstall finished" ((Run "$app\unins000.exe" "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART") -eq 0)
foreach ($i in 1..30) { if (-not (Test-Path $app)) { break }; Start-Sleep 1 }
Check "stopped" (-not (Up))
Check "program gone" (-not (Test-Path $app))
Check "shortcuts gone" (-not ((Test-Path $menu) -or (Test-Path $desktop) -or (Test-Path $login)))
Check "records kept" (Test-Path "$records\data\investapp.db")

# Installed again, also under a name with a space and an accent, the records are there.
$odd = "$env:LOCALAPPDATA\Programs\Nicol$([char]0xF2) test"
$code = Run $Setup "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /TASKS=`"`" /DIR=`"$odd`""
Check "installed in another folder" ($code -eq 0)
$code = Launch $odd "start"
Check "starts there with the old records" ($code -eq 0 -and (Invoke-WebRequest "$url/api/transactions/").Content -match "2.123456")
Check "removed" ((Run "$odd\unins000.exe" "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART") -eq 0)
Remove-Item $records -Recurse -Force
exit 0
