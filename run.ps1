$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) {
    Write-Host "==> Creating virtual environment"
    python -m venv .venv
}
& .\.venv\Scripts\Activate.ps1
Write-Host ""
Write-Host "==> Starting Customerly Refund Agent on http://localhost:8000"
Write-Host "    Provider comes from .env (LLM_PROVIDER). Falls back to offline mock if no key."
Write-Host ""
Set-Location backend
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
