<#
MeetingRecap Lite installer for Windows. No admin rights needed; safe to re-run (it also restarts the app).
  powershell -ExecutionPolicy Bypass -File install.ps1 -Owner "Your Name" [-Library <folder>] [-Vault <folder>] [-Inbox <folder>] [-NoStart]
-Library  folder holding voiceprints.json (an existing MeetingRecap data folder is found automatically under OneDrive)
-Vault    notes go to <Vault>\Meetings (default: <Library>\vault)
-Inbox    optional second copy of each note, for an assistant to read
-Owner    your name exactly as it appears in the voice library
Settings already in ~/.meetingrecap-lite/config.json are kept unless you pass a new value.
#>
param([string]$Library, [string]$Vault, [string]$Inbox, [string]$Owner, [switch]$NoStart)
$ErrorActionPreference = "Stop"
$App = Join-Path $PSScriptRoot "app"
$LiteHome = Join-Path $env:USERPROFILE ".meetingrecap-lite"
$Venv = Join-Path $env:USERPROFILE ".venvs\meetingrecap-lite"
New-Item -ItemType Directory -Force (Join-Path $LiteHome "models") | Out-Null

# 0. stop a running copy (a recording in progress is finished and processed when the app starts again)
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -like "*lite\app\tray.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host "stopped running app ($($_.ProcessId))" }

# 1. Python 3.12 + packages, in a venv outside any synced folder
function Find-Python {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $p = & py -3.12 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $p) { return $p }
    }
    $uv = Get-ChildItem "$env:APPDATA\uv\python" -Directory -Filter "cpython-3.12*" -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
    if ($uv) { return (Join-Path $uv.FullName "python.exe") }
    $std = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python" -Directory -Filter "Python312*" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($std) { return (Join-Path $std.FullName "python.exe") }
    throw "Python 3.12 not found. Install it without admin rights: winget install --id Python.Python.3.12 --scope user"
}
$Py = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $Py)) { $base = Find-Python; Write-Host "creating venv with $base"; & $base -m venv $Venv }
& $Py -m pip install -q --disable-pip-version-check -r (Join-Path $PSScriptRoot "requirements.txt")
if ($LASTEXITCODE) { throw "pip install failed" }

# 2. models (sherpa-onnx releases): Parakeet-TDT 0.6B int8, TitaNet-large (same as MeetingRecap's voice library), Silero VAD
$ModelDir = Join-Path $LiteHome "models"; $B = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
$models = @(
    @{ check = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8\encoder.int8.onnx"; url = "$B/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2" },
    @{ check = "nemo_en_titanet_large.onnx"; url = "$B/speaker-recongition-models/nemo_en_titanet_large.onnx" },
    @{ check = "silero_vad.onnx"; url = "$B/asr-models/silero_vad.onnx" })
foreach ($model in $models) {
    if (Test-Path (Join-Path $ModelDir $model.check)) { continue }
    $name = Split-Path $model.url -Leaf; Write-Host "downloading $name"
    $dest = Join-Path $ModelDir $name
    $ProgressPreference = "SilentlyContinue"; Invoke-WebRequest $model.url -OutFile $dest
    if ($name -like "*.tar.bz2") { tar -xjf $dest -C $ModelDir; Remove-Item $dest }
}

# 3. config
$cfgFile = Join-Path $LiteHome "config.json"
$cfg = if (Test-Path $cfgFile) { Get-Content $cfgFile -Raw | ConvertFrom-Json } else { [pscustomobject]@{} }
function Set-Cfg($k, $v) { if ($v) { $cfg | Add-Member -NotePropertyName $k -NotePropertyValue $v -Force } }
if (-not $Library -and -not $cfg.library) {
    foreach ($od in @($env:OneDriveCommercial, $env:OneDrive) | Where-Object { $_ }) {
        $hit = Get-ChildItem $od -Directory -Recurse -Depth 3 -Filter "MeetingRecap-data" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) { $Library = $hit.FullName; break }
    }
}
Set-Cfg library $Library; Set-Cfg vault $Vault; Set-Cfg inbox $Inbox; Set-Cfg owner $Owner
if (-not $cfg.library) { Set-Cfg library $LiteHome }
if (-not $cfg.vault) { Set-Cfg vault (Join-Path $cfg.library "vault") }
if (-not $cfg.owner) { throw "Pass -Owner with your name as it appears in the voice library." }
$cfg | ConvertTo-Json | Set-Content $cfgFile -Encoding utf8
Write-Host "config: $cfgFile"; Get-Content $cfgFile

# 4. start at logon (Startup folder shortcut: no admin, no scheduled task), add a Start menu entry, and start now
$pyw = Join-Path $Venv "Scripts\pythonw.exe"
foreach ($folder in "Startup", "Programs") {
    $lnk = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath($folder)) "MeetingRecap Lite.lnk"))
    $lnk.TargetPath = $pyw; $lnk.Arguments = "-B `"$App\tray.py`""; $lnk.WorkingDirectory = $App; $lnk.Description = "MeetingRecap Lite"; $lnk.Save()
}
if (-not $NoStart) { Start-Process $pyw -ArgumentList "-B", "`"$App\tray.py`"" -WorkingDirectory $App; Write-Host "MeetingRecap Lite is running (grey dot in the system tray; it may sit under the ^ overflow arrow)." }
