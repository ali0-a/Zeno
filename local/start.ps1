$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    py -3 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Python 3.12 or newer is required." }
    & .venv\Scripts\python.exe -m pip install -e ".[native]"
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
}
if (-not (Test-Path ".env.local")) {
    Copy-Item .env.example .env.local
    Write-Host "Created .env.local. Open it locally, set OPENROUTER_API_KEY, then run this script again."
    exit 0
}
Write-Host "Zeno will control this Windows desktop. Use review mode first."
Write-Host "Move the mouse to a screen corner to trigger the PyAutoGUI fail-safe."
& .venv\Scripts\python.exe -m zeno --backend native --allow-native --env-file .env.local
if ($LASTEXITCODE -ne 0) { throw "Zeno stopped with an error." }
