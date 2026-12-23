Add-Type -AssemblyName System.Windows.Forms,System.Drawing
New-Item -ItemType Directory -Force shots | Out-Null
function Shot($n) { $b=[System.Windows.Forms.SystemInformation]::VirtualScreen
 $i=New-Object System.Drawing.Bitmap $b.Width,$b.Height
 [System.Drawing.Graphics]::FromImage($i).CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size); $i.Save("$pwd\shots\$n.jpg",[System.Drawing.Imaging.ImageFormat]::Jpeg)
 $t=[Convert]::ToBase64String([IO.File]::ReadAllBytes("$pwd\shots\$n.jpg")); for($o=0;$o -lt $t.Length;$o+=8000){"SHOT|$n|"+$t.Substring($o,[Math]::Min(8000,$t.Length-$o))} }
$w = New-Object -ComObject WScript.Shell
Start-Process dist\InvestApp-Setup.exe; Start-Sleep 8; Shot 1-tasks
$w.AppActivate("Setup - InvestApp"); [System.Windows.Forms.SendKeys]::SendWait("{ENTER}"); Start-Sleep 6; Shot 2-progress
Start-Sleep 40; Shot 3-finished
$w.AppActivate("Setup - InvestApp"); [System.Windows.Forms.SendKeys]::SendWait("{ENTER}")
foreach ($k in 1..8) { Start-Sleep -Milliseconds 700; Shot "4-start-$k" }
Start-Sleep 25; Shot 5-open
$app="$env:LOCALAPPDATA\Programs\InvestApp"
Start-Process "$app\python\pythonw.exe" "-m investapp.windows_app stop"; Start-Sleep 6; Shot 6-stopped
[System.Windows.Forms.SendKeys]::SendWait("{ENTER}"); Start-Sleep 2
Start-Process "$app\unins000.exe" "/SILENT"; Start-Sleep 10; Shot 7-uninstall
[System.Windows.Forms.SendKeys]::SendWait("%n"); Start-Sleep 5; Shot 8-after
Get-Process | Where-Object { $_.Path -like "$app*" } | Stop-Process -Force
if (Test-Path "$app\unins000.exe") { Start-Process "$app\unins000.exe" "/VERYSILENT /SUPPRESSMSGBOXES" -Wait; Start-Sleep 5 }
Remove-Item "$env:LOCALAPPDATA\InvestApp" -Recurse -Force -ErrorAction SilentlyContinue
exit 0
