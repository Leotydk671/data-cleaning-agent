param(
    [string]$Csv = "tests/fixtures/a2-small.csv",
    [string]$Model = "xteristic/claude-opus-5-5",
    [int]$Runs = 5,
    [string]$Root = ".tmp/a2",
    [string]$Task = "",
    [string]$TaskFile = "scripts/a2-task-default.txt",
    [string]$Python = ".conda\python.exe"
)

# Keep this file ASCII-only. Windows PowerShell 5.1 reads BOM-less scripts as
# the active ANSI code page, so non-ASCII text here can silently turn into
# mojibake. The default task is stored separately as UTF-8 and read explicitly.

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$env:PATH = (Join-Path $repo ".tools\node") + ";" + $env:PATH
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.UTF8Encoding]::new()
$OutputEncoding = [Text.UTF8Encoding]::new()

if (-not $Task) {
    $taskPath = Join-Path $repo $TaskFile
    if (-not (Test-Path -LiteralPath $taskPath)) {
        throw "Task file not found: $taskPath"
    }
    $Task = (Get-Content -LiteralPath $taskPath -Encoding UTF8 -Raw).Trim()
}
if (-not $Task) {
    throw "Task is empty. Pass -Task or provide -TaskFile."
}
if ($Runs -lt 1) {
    throw "Runs must be at least 1."
}
if (-not (Test-Path -LiteralPath $Python)) {
    throw "Python not found: $Python. Follow docs/operations/cli.md to create .conda."
}
if (-not (Test-Path -LiteralPath (Join-Path $repo ".tools\node\node.exe"))) {
    throw "Project-local Node not found: .tools\node\node.exe"
}

Write-Host "A2 runbook: $Runs real run(s) in review mode"
Write-Host "CSV: $Csv"
Write-Host "Model: $Model"
Write-Host "Root: $Root"
Write-Host "Approval must be entered by you in this terminal; this script never types a hash."
Write-Host ""

for ($index = 1; $index -le $Runs; $index++) {
    $runRoot = Join-Path $Root ("run-{0:D2}" -f $index)
    $workspace = Join-Path $runRoot "workspace"
    if (Test-Path -LiteralPath $workspace) {
        throw "Workspace already exists; refusing to overwrite: $workspace. Use another -Root."
    }
    New-Item -ItemType Directory -Force -Path $runRoot | Out-Null
    Write-Host "=== Run $index / $Runs ==="
    & $Python -m dq_core.cli --workspace $workspace --json init --csv $Csv
    if ($LASTEXITCODE -ne 0) {
        throw "Initialization failed: $workspace"
    }
    Write-Host "Workspace: $workspace"
    Write-Host "Finish the task in the agent CLI, then enter /quit. The report runs after exit."
    node agent/src/cli.ts --workspace $workspace --model $Model --mode review $Task
    $reportPath = Join-Path $runRoot "report.json"
    & $Python scripts/a2_report.py --workspace $workspace --out $reportPath
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Report generation failed; audit logs remain under $workspace\.state\agent-cli"
    } else {
        Write-Host "Report: $reportPath"
    }
    Write-Host ""
}

Write-Host "A2 runs finished. Raw logs, proposals and reports are under $Root; do not treat counts as a quality score."
