# Setup script for Seconded (Windows PowerShell)
# Usage:  powershell -ExecutionPolicy Bypass -File setup.ps1
# Creates .venv and installs deps. Models download on first run.

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$Venv = ".venv"

function Find-Python {
    # prefer the py launcher, then explicit versions on PATH
    $cands = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in @("-3.12", "-3.13", "-3.11", "-3.10")) {
            & py $v -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) { return @("py", $v) }
        }
    }
    foreach ($name in @("python3.12", "python3", "python")) {
        if (Get-Command $name -ErrorAction SilentlyContinue) {
            & $name -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) { return @($name) }
        }
    }
    return $null
}

if (Test-Path $Venv) {
    if (-not (Test-Path "$Venv\Scripts\python.exe")) {
        Write-Host "Existing $Venv is broken. Remove it and re-run:  rmdir -Recurse $Venv"
        exit 1
    }
    Write-Host "Using existing virtualenv at $Venv\"
} else {
    $py = Find-Python
    if (-not $py) {
        Write-Host "ERROR: no Python >= 3.10 found. Install from https://www.python.org/downloads/ (tick 'Add to PATH')."
        exit 1
    }
    Write-Host "Creating virtualenv with: $($py -join ' ')"
    & $py[0] ($py[1..($py.Length-1)] + @("-m", "venv", $Venv))
}

Write-Host "Installing dependencies (several GB with torch - be patient)..."
& "$Venv\Scripts\python.exe" -m pip install --upgrade pip
& "$Venv\Scripts\python.exe" -m pip install -r requirements.txt

Write-Host ""
Write-Host "Setup complete."
Write-Host "ffmpeg is required for audio/video uploads:  winget install ffmpeg"
Write-Host "For trusted HTTPS on your LAN (mic on phones):  winget install mkcert  (then: mkcert -install)"
Write-Host ""
Write-Host "Quick test:  .\$Venv\Scripts\python.exe server.py --file samples\sample_meeting_mixed.wav"
Write-Host "Run server:  .\$Venv\Scripts\python.exe server.py --https-port 8766"
Write-Host "  then open http://localhost:8765  (mic capture: the printed https:// URL)"
