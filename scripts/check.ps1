#requires -Version 7
# scripts/check.ps1: the deterministic "done" gate for humans, agents, Orca automations and CI.
#   pwsh -NoProfile -File scripts/check.ps1 -Tier fast|quick|full
#   fast: lint      quick: + typecheck, server + client tests      full: + client build
# Exit code 0 = pass. pytest needs Postgres: the script starts `docker compose up -d db` unless
# TEST_ADMIN_DATABASE_URL is set (CI points it at a service container instead).
param([ValidateSet('fast', 'quick', 'full')][string]$Tier = 'quick')
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Push-Location $root
$failed = @()
function Step([string]$Name, [string[]]$Tiers, [scriptblock]$Run) {
    if ($Tiers -notcontains $script:Tier) { return }
    Write-Host "-> $Name" -ForegroundColor Cyan
    try { $global:LASTEXITCODE = 0; & $Run; if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw "exit $LASTEXITCODE" } }
    catch { Write-Host "   FAILED: $Name ($_)" -ForegroundColor Red; $script:failed += $Name }
}
$hasServer = Test-Path 'server/pyproject.toml'
$hasClient = Test-Path 'client/package.json'
function Ensure-Db {
    if ($env:TEST_ADMIN_DATABASE_URL) { return }
    $running = @(docker compose ps --status running --services 2>$null)
    if ($running -notcontains 'db') { docker compose up -d db | Out-Host; if ($LASTEXITCODE) { throw 'docker compose up -d db failed (is Docker running?)' } }
    $deadline = (Get-Date).AddSeconds(60)
    while ((docker inspect -f '{{.State.Health.Status}}' (docker compose ps -q db)) -ne 'healthy') {
        if ((Get-Date) -gt $deadline) { throw 'db did not become healthy within 60s' }
        Start-Sleep -Milliseconds 500
    }
    $global:LASTEXITCODE = 0
}
$py = if (Test-Path 'server/.venv/Scripts/python.exe') { 'server/.venv/Scripts/python.exe' } elseif (Test-Path 'server/.venv/bin/python') { 'server/.venv/bin/python' } else { 'python' }
try {
    Step 'docs present' @('fast', 'quick', 'full') { foreach ($f in 'docs/PRD.md', 'docs/EDGE_CASES.md') { if (-not (Test-Path $f)) { throw "missing $f" } } }
    if ($hasServer) {
        Step 'ruff' @('fast', 'quick', 'full') { & $py -m ruff check server/app server/tests scripts }
        Step 'pytest' @('quick', 'full') { Ensure-Db; Push-Location server; try { & ../$py -m pytest -q } finally { Pop-Location } }
    }
    if ($hasClient) {
        Step 'client tests' @('quick', 'full') { npm test --prefix client --silent }
        Step 'typecheck' @('quick', 'full') { Push-Location client; try { npx tsc -b } finally { Pop-Location } }
        Step 'build' @('full') { npm run build --prefix client --silent }
        # CI builds and smoke-tests the image in its own job; locally, full also proves the Dockerfile builds.
        if (-not $env:CI -and (Get-Command docker -ErrorAction SilentlyContinue)) {
            Step 'prod image' @('full') { docker build -q -t retro-room:check . | Out-Null }
        }
    }
} finally { Pop-Location }
if ($failed.Count) { Write-Host "check ($Tier): FAILED -> $($failed -join ', ')" -ForegroundColor Red; exit 1 }
Write-Host "check ($Tier): OK" -ForegroundColor Green
