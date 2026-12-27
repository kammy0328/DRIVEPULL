$ErrorActionPreference = "Stop"
$quiet = @("/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART")
function Run($f, $a) {
  $p = Start-Process $f -ArgumentList $a -PassThru
  if (-not $p.WaitForExit(240000)) { throw "timeout $f" }
  $p.ExitCode
}
function Need($cond, $msg) { if (-not $cond) { throw "FAIL: $msg" }; Write-Host "INSTALLER_OK $msg" }
function WaitApp($path) {
  foreach ($i in 1..60) {
    Start-Sleep 1
    $p = Get-Process DRIVEPULL -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $path }
    if ($p) { return $p }
  }
  return $null
}
function StopApp { Get-Process DRIVEPULL -ErrorAction SilentlyContinue | Stop-Process -Force; Start-Sleep 2 }

$setup = (Resolve-Path dist\DRIVEPULL_Setup.exe).Path
$oldDir = "$env:LOCALAPPDATA\Programs\Drivepull"
$dir = "$env:ProgramFiles\Drivepull"
$exe = "$dir\DRIVEPULL.exe"
$key = "Software\Microsoft\Windows\CurrentVersion\Uninstall\{6B1F6A53-2D0E-4C59-9E0B-9D6E0B7C41A2}_is1"

# 예전 버전이 깔린 PC
gh release download v0.9.0 -p DRIVEPULL_Setup.exe -D old_setup
Need ((Run "old_setup\DRIVEPULL_Setup.exe" $quiet) -eq 0) "old 0.9.0 installed"
Need (Test-Path "$oldDir\DRIVEPULL.exe") "old copy is in user folder"
New-Item -ItemType Directory -Force "$env:APPDATA\DRIVEPULL" | Out-Null
Set-Content "$env:APPDATA\DRIVEPULL\keep.txt" "x"

Need ((Run $setup ($quiet + "/TASKS=desktopicon")) -eq 0) "new version installed"
Need (Test-Path $exe) "installed to Program Files"
Need (-not (Test-Path "$oldDir\DRIVEPULL.exe")) "old user-folder copy removed"
Need (-not (Test-Path "HKCU:\$key")) "old uninstall entry removed"
Need (Test-Path "HKLM:\$key") "one uninstall entry"
Need (Test-Path "$env:APPDATA\DRIVEPULL\keep.txt") "settings kept"
Need (Test-Path "$([Environment]::GetFolderPath('CommonPrograms'))\Drivepull.lnk") "start menu shortcut"
Need (Test-Path "$([Environment]::GetFolderPath('CommonDesktopDirectory'))\Drivepull.lnk") "desktop shortcut"

$env:QT_QPA_PLATFORM = "offscreen"
Need ((Run $exe @("--selftest-player","tests\data\prores4444_moov_end.mov")) -eq 0) "installed exe plays ProRes"
Remove-Item Env:QT_QPA_PLATFORM

Need ((Run $exe @("--selftest-taskbar")) -eq 0) "taskbar progress works"
Need ((Run $exe @("--selftest-unzip", "`"$env:TEMP\dp_unzip_test`"")) -eq 0) "installed exe unpacks zip"
Need ((Run $exe @("--selftest-ui", "`"$env:TEMP\dp_ui_test`"")) -eq 0) "installed exe has its font and draws the window"
$a = Start-Process $exe -PassThru; Start-Sleep 10
Need (-not $a.HasExited) "app starts"
$logFile = "$env:APPDATA\DRIVEPULL\drivepull.log"
Need ((Test-Path $logFile) -and ((Get-Content $logFile -Raw -Encoding UTF8) -match "Drivepull \d+\.\d+")) "log file written"
$b = Start-Process $exe -PassThru
Need ($b.WaitForExit(20000)) "second instance exits"
Need (-not $a.HasExited) "first instance keeps running"
StopApp

# 앱 안에서 업데이트 (설치판): 조용히 설치하고 앱이 다시 켜져야 함
Set-Content "$dir\_internal\stale.txt" "x"      # 업데이트가 폴더를 새로 채웠는지 보는 표시
Need ((Run $exe @("--selftest-update", "`"$setup`"")) -eq 0) "update started"
Need ($null -ne (WaitApp $exe)) "app restarted after update"
Need (-not (Test-Path "$dir\_internal\stale.txt")) "update replaced files"
Start-Sleep 5
Need ($null -ne (Get-Process DRIVEPULL -ErrorAction SilentlyContinue)) "updated app keeps running"
StopApp

# 예전 버전(0.17.0 까지)은 창을 닫아도 프로세스가 잠깐 남아 파일을 잡고 있음: 놓을 때까지 기다렸다가 설치해야 함
Set-Content "$dir\_internal\stale.txt" "x"
$hold = Start-Process powershell -PassThru -WindowStyle Hidden -ArgumentList "-NoProfile","-Command","`$f=[IO.File]::Open('$exe','Open','Read','Read'); Start-Sleep 25; `$f.Close()"
Start-Sleep 4
$began = Get-Date
Need ((Run $setup @("/SILENT","/SUPPRESSMSGBOXES","/NORESTART","/update=1")) -eq 0) "update waits for the old process"
$took = ((Get-Date) - $began).TotalSeconds
Need ($took -gt 12) "it really waited ($([int]$took)s)"
Need (-not (Test-Path "$dir\_internal\stale.txt")) "files replaced after waiting"
Need ($null -ne (WaitApp $exe)) "app restarted after waiting"
StopApp

# 앱 안에서 업데이트 (단일 exe)
New-Item -ItemType Directory -Force "portable dir" | Out-Null
Copy-Item dist\DRIVEPULL.exe "portable dir\DRIVEPULL.exe"
Copy-Item dist\DRIVEPULL.exe new.exe
Add-Content new.exe "x" -NoNewline               # 크기를 달리해서 바뀐 걸 확인
$pexe = (Resolve-Path "portable dir\DRIVEPULL.exe").Path
$new = (Resolve-Path new.exe).Path
Need ((Run $pexe @("--selftest-update", "`"$new`"")) -eq 0) "portable update applied"
Need ((Get-Item $pexe).Length -eq (Get-Item $new).Length) "portable exe replaced"
Need ($null -ne (WaitApp $pexe)) "portable app restarted"
Start-Sleep 12
Need (-not (Test-Path "$pexe.old")) "old portable exe cleaned"
StopApp

Run "$dir\unins000.exe" $quiet | Out-Null
Start-Sleep 5
Need (-not (Test-Path $exe)) "uninstalled"
Write-Host "INSTALLER_OK size $([int]((Get-Item $setup).Length/1MB))MB"
