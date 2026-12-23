# Which AI Baton asks when no session of yours is listening: show it, connect one, disconnect it. .\connect.ps1 help lists all.
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) { throw "Baton is not installed yet: $py is missing. README.md has the steps." }
Push-Location -LiteralPath $PSScriptRoot
try { & $py -m batond.connect @args } finally { Pop-Location }
exit $LASTEXITCODE
