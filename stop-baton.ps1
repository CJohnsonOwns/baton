# Stop this copy of Baton: its server and its on-screen layer. Nothing else is touched, not another copy of Baton
# and not the programs Baton opened for you.
$root = $PSScriptRoot
$all = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe' OR Name='electron.exe'")
function Test-Inside($p, $folder) { $p.ExecutablePath -and $p.ExecutablePath.StartsWith($folder + '\', [StringComparison]::OrdinalIgnoreCase) }

$server = @($all | Where-Object { $_.CommandLine -match '-m\s+batond\b' -and (Test-Inside $_ (Join-Path $root '.venv')) })
# The Python in .venv starts the real one as its child, with the same command line.
$real = @($all | Where-Object { $c = $_; $_.CommandLine -match '-m\s+batond\b' -and ($server | Where-Object { $_.ProcessId -eq $c.ParentProcessId -and $_.CreationDate -le $c.CreationDate }) })
$layer = @($all | Where-Object { Test-Inside $_ (Join-Path $root 'overlay') })
$ids = @($server + $real + $layer | ForEach-Object { [int]$_.ProcessId } | Sort-Object -Unique)
if (-not $ids.Count) { 'Baton was not running.'; return }
foreach ($id in $ids) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
"Stopped Baton ($($ids.Count) processes)."
