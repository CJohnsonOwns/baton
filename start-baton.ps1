# Start this copy of Baton in the background, with no window. Safe to run twice.
# If an older version of this same copy is running, it is stopped first. Another copy on this PC is left alone.
$root = $PSScriptRoot
$base = if ($env:BATON_HOME) { $env:BATON_HOME } else { $root }      # where its settings, memory and logs are
$own = Join-Path $base 'config.toml'
$port = 8377
foreach ($file in (Join-Path $root 'config.toml'), $own) {
    if ((Test-Path -LiteralPath $file) -and (Get-Content -LiteralPath $file -Raw) -match '(?m)^\s*port\s*=\s*(\d+)') { $port = [int]$Matches[1] }
}
$new = if ((Get-Content -LiteralPath (Join-Path $root 'batond\__init__.py') -Raw) -match '__version__\s*=\s*"([^"]+)"') { $Matches[1] } else { '' }

function Get-Baton { try { Invoke-RestMethod "http://127.0.0.1:$port/status" -TimeoutSec 2 } catch { $null } }

$py = Join-Path $root '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $py)) { throw "Baton is not installed yet: $py is missing. README.md has the steps." }
$up = Get-Baton
if ($up -and $up.folder -ne $root) {
    "Port $port is taken by another copy of Baton$(if ($up.folder) { " ($($up.folder))" }). Stop that one, or set another port in $own."
    return
}
if ($up -and $up.version -eq $new) { "Baton $new is already running."; return }
if ($up) {
    "Baton $($up.version) is running. Switching to $new."
    $keep = Join-Path $base "data\backup-$($up.version)"
    if (-not (Test-Path -LiteralPath $keep)) {
        New-Item -ItemType Directory $keep | Out-Null
        Get-ChildItem -LiteralPath (Join-Path $base 'data') -Filter *.json | Copy-Item -Destination $keep
    }
    & (Join-Path $root 'stop-baton.ps1')
    foreach ($i in 1..20) { if (-not (Get-Baton)) { break }; Start-Sleep -Milliseconds 250 }
}
Start-Process -FilePath $py -ArgumentList '-m', 'batond' -WorkingDirectory $root -WindowStyle Hidden
foreach ($i in 1..40) { Start-Sleep -Milliseconds 500; if (Get-Baton) { break } }
if (-not (Get-Baton)) { "Baton did not come up. See $base\logs\baton.log"; return }
# The speech models take a few seconds to load.
foreach ($i in 1..60) { $s = Get-Baton; if ($s.ear_ready) { break }; Start-Sleep -Milliseconds 500 }
if ($s.ear_ready) {
    $wake = if ($s.wake_phrase) { ", or say `"$((Get-Culture).TextInfo.ToTitleCase($s.wake_phrase)), ...`"" } else { '' }
    "Baton $new is running. Tap or hold $($s.talk_key) to talk$wake. Try: `"What can I say?`""
}
else { "Baton is running, but voice is not ready (no microphone, or the speech models are missing). See $base\logs\baton.log" }
