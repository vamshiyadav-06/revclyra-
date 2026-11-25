# One command for the daily start: PostgreSQL (Docker), backend and frontend, each backend/frontend in its own window.
#   powershell -ExecutionPolicy Bypass -File scripts\dev\start-all.ps1
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $root

# 1. Database. COMPOSE_FILE in .env points at the production compose file, so select the dev one explicitly.
$env:COMPOSE_FILE = 'docker-compose.yml'
docker compose up -d postgres
if ($LASTEXITCODE -ne 0) { throw 'docker compose up failed - is Docker Desktop running?' }

# 2. Backend and 3. frontend in separate windows (Ctrl+C in a window stops that service).
Start-Process powershell -ArgumentList '-NoExit', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $PSScriptRoot 'start-backend.ps1')
Start-Process powershell -ArgumentList '-NoExit', '-Command', "Set-Location '$root\frontend'; npm run dev"

Write-Host ''
Write-Host 'Frontend  http://localhost:5173'
Write-Host 'Admin     http://localhost:5173/admin/login'
Write-Host 'API docs  http://127.0.0.1:8000/docs'
Write-Host 'Health    http://127.0.0.1:8000/health'
