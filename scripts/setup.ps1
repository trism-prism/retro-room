#requires -Version 7
# scripts/setup.ps1: idempotent dev setup (server venv + client node_modules). Orca runs it for each new worktree.
#   pwsh -NoProfile -File scripts/setup.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Push-Location $root
try {
    $venvPy = if ($IsWindows) { 'server/.venv/Scripts/python.exe' } else { 'server/.venv/bin/python' }
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        if (-not (Test-Path $venvPy)) { uv venv server/.venv --python 3.12 --quiet }
        uv pip install --quiet --python $venvPy -e './server[dev]'
    } else {
        if (-not (Test-Path $venvPy)) { python -m venv server/.venv }
        & $venvPy -m pip install --quiet -e './server[dev]'
    }
    if ($LASTEXITCODE) { throw "server install failed ($LASTEXITCODE)" }
    npm ci --prefix client --no-audit --no-fund --silent
    if ($LASTEXITCODE) { throw "client install failed ($LASTEXITCODE)" }
    Write-Host 'setup: OK' -ForegroundColor Green
} finally { Pop-Location }
