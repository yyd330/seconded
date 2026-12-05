# Seconded launcher (Windows) — first run creates .venv and installs deps,
# then hands over to the real CLI (cli.py).
#
#   .\seconded.ps1              guided setup, then start the server
#   .\seconded.ps1 launch -d    start in the background
#   .\seconded.ps1 doctor       diagnose an install that won't start
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$py = ".venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    .\setup.ps1
}

& $py -c "import flask, requests, truststore" 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Finishing dependency install (several GB with torch - be patient)..."
    & $py -m pip install --upgrade pip | Out-Null
    & $py -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

& $py cli.py @args
exit $LASTEXITCODE
