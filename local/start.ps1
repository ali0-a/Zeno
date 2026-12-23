param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 8765
)

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$Python = Join-Path $PWD ".venv\Scripts\python.exe"

if (-not (Test-Path $Python)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv .venv
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        & python -m venv .venv
    } else {
        throw "Install Python 3.12 or newer from python.org before running Zeno."
    }
    if ($LASTEXITCODE -ne 0) { throw "Could not create Zeno's Python environment." }
}

& $Python -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"
if ($LASTEXITCODE -ne 0) { throw "Zeno requires Python 3.12 or newer. Recreate .venv with that version." }

# Check dependencies on every setup, including environments created by an older launcher.
& $Python -m pip install --disable-pip-version-check -e ".[browser,native]"
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }

& $Python -m playwright install chromium
if ($LASTEXITCODE -ne 0) { throw "Chromium setup failed." }

if (-not (Test-Path ".env.local")) {
    Copy-Item .env.example .env.local
    Write-Host "Created .env.local. Open it locally, set OPENROUTER_API_KEY, then run this script again."
    exit 0
}

Write-Host "Zeno will choose the isolated browser or your Windows desktop automatically."
Write-Host "Open the private dashboard link below in Chrome. Move the mouse to a corner to interrupt input."
& $Python -m zeno --backend browser --allow-native --env-file .env.local --port $Port
if ($LASTEXITCODE -ne 0) { throw "Zeno stopped with an error." }
