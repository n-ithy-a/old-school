# Echo demo: start everything, load Northwind and resume only missing extraction work.
# Usage: powershell -ExecutionPolicy Bypass -File .\demo.ps1 [-RunEval]
param([switch]$RunEval)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Run([string]$cmd) { Write-Host "  $cmd" -ForegroundColor DarkGray; Invoke-Expression $cmd; if ($LASTEXITCODE -ne 0) { throw "Failed: $cmd" } }
$db = if ($env:ECHO_DB_NAME) { $env:ECHO_DB_NAME } else { "echo_final" }

if (-not (Test-Path .env)) { throw "Copy .env.example to .env and set GROQ_API_KEY and ECHO_REVIEW_TOKENS first." }
if (-not (Test-Path dataset/artifacts/_manifest.jsonl)) { throw "dataset/ is missing (artifacts/, seeds/, answer_key/)." }

Step "Starting PostgreSQL and MongoDB"
Run "docker compose up -d --wait postgres mongo"
$exists = docker compose exec -T postgres psql -U echo -d postgres -tAc "select 1 from pg_database where datname='$db'"
if ("$exists".Trim() -ne "1") { Run "docker compose exec -T postgres psql -U echo -d postgres -c 'create database $db'" }

Step "Starting backend, frontend and workers (MongoDB sync, GitHub)"
Run "docker compose up -d --build backend frontend mongo-sync github-worker github-sync"
for ($i = 0; $i -lt 60; $i++) {
  try { Invoke-RestMethod http://localhost:8000/health -TimeoutSec 3 | Out-Null; break } catch { Start-Sleep 2 }
}

Step "Migrations"
Run "docker compose exec -T backend alembic upgrade head"

Step "Workspace"
$ws = (docker compose exec -T backend python -m app.ingest ensure-workspace Northwind | ConvertFrom-Json).workspace_id
Write-Host "  Northwind workspace: $ws"

Step "Import (skipped when already imported)"
$count = docker compose exec -T postgres psql -U echo -d $db -tAc "select count(*) from artifacts where workspace_id='$ws'"
if ([int]"$count".Trim() -eq 0) {
  Run "docker compose exec -T backend python -m app.ingest folder /dataset/artifacts --workspace $ws"
  Run "docker compose exec -T backend python -m app.ingest folder /dataset/seeds/mongo --mongo-seeds --workspace $ws"
} else { Write-Host "  $("$count".Trim()) artifacts already imported" }

Step "Seeding MongoDB from dataset/seeds/mongo"
Get-ChildItem dataset/seeds/mongo -Filter *.json | Where-Object { $_.Name -ne "README.json" } | ForEach-Object {
  $parts = $_.BaseName.Split(".", 2)
  Get-Content $_.FullName -Raw | docker compose exec -T mongo mongoimport --quiet --uri "mongodb://localhost:27017/?directConnection=true" --db $parts[0] --collection $parts[1] --jsonArray --drop
  Write-Host "  $($parts[0]).$($parts[1])"
}

Step "Extraction (resumable; answered from the LLM cache)"
Run "docker compose exec -T backend python -m app.ingest extract --workspace $ws"

Step "Premise monitor (bounded pass; full scan is persisted)"
Run "docker compose exec -T backend python -m app.ingest monitor --workspace $ws --max-batches 5"

if ($RunEval) {
  Step "Benchmark: dev split, Echo vs plain RAG"
  Run "docker compose exec -T backend python -m app.eval run --dataset /dataset --workspace $ws --split dev --allow-model-calls groq --label Northwind --group platform --group product-eng --group cs-team --group leads --group proj-kestrel --group incidents --group random --group announcements"
}

Step "Ready"
Write-Host "  Dashboard   http://localhost:3000"
Write-Host "  Decisions   http://localhost:3000/decisions"
Write-Host "  Ask         http://localhost:3000/ask"
Write-Host "  Scoreboard  http://localhost:3000/scoreboard"
Write-Host "  API         http://localhost:8000/docs"
Write-Host "  Review token: ECHO_REVIEW_TOKENS in .env (keyed to workspace $ws). Paste the token key on any page."
Write-Host "  Fallback: docker compose exec -T postgres psql -U echo -d postgres -c 'drop database if exists $db' -c 'create database $db'; Get-Content demo/snapshot.sql | docker compose exec -T postgres psql -U echo -d $db"
