#requires -Version 7
# scripts/check.ps1: the deterministic "done" gate for humans, agents, Orca automations and CI.
#   pwsh -NoProfile -File scripts/check.ps1 -Tier fast|quick|full
#   fast: lint      quick: + typecheck, tests      full: + client build
# Exit code 0 = pass. Steps skip cleanly until server/ and client/ exist (v1-core fills them in).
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
$py = if (Test-Path 'server/.venv/Scripts/python.exe') { 'server/.venv/Scripts/python.exe' } elseif (Test-Path 'server/.venv/bin/python') { 'server/.venv/bin/python' } else { 'python' }
try {
    Step 'docs present' @('fast', 'quick', 'full') { foreach ($f in 'docs/PRD.md', 'docs/EDGE_CASES.md') { if (-not (Test-Path $f)) { throw "missing $f" } } }
    if ($hasServer) {
        Step 'ruff' @('fast', 'quick', 'full') { & $py -m ruff check server/app server/tests }
        Step 'pytest' @('quick', 'full') { Push-Location server; try { & ../$py -m pytest -q } finally { Pop-Location } }
    }
    if ($hasClient) {
        Step 'typecheck' @('quick', 'full') { Push-Location client; try { npx tsc -b } finally { Pop-Location } }
        Step 'build' @('full') { npm run build --prefix client --silent }
    }
} finally { Pop-Location }
if ($failed.Count) { Write-Host "check ($Tier): FAILED -> $($failed -join ', ')" -ForegroundColor Red; exit 1 }
Write-Host "check ($Tier): OK" -ForegroundColor Green
