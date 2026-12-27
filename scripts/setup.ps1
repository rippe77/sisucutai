param([switch]$Audio)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    if (-not (Test-Path -LiteralPath 'settings.local.toml')) {
        [System.IO.File]::Copy((Resolve-Path 'settings.example.toml').Path, (Join-Path $PWD 'settings.local.toml'), $false)
    }
    if ($Audio) { uv sync --locked --extra audio }
    else { uv sync --locked --inexact }
    if ($LASTEXITCODE -ne 0) { throw 'uv sync failed. Check Python, network access and uv.lock.' }
    if ($Audio) {
        & .\.venv\Scripts\python.exe .\scripts\audio-models.py
        if ($LASTEXITCODE -ne 0) { throw 'Audio model setup failed.' }
    }
    & .\.venv\Scripts\sisucutai.exe --json doctor
    if ($LASTEXITCODE -ne 0) { throw 'Check settings.local.toml and run doctor again.' }
} finally {
    Pop-Location
}
