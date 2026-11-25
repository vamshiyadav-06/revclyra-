# Local development backend (FastAPI, http://127.0.0.1:8000).
#
# The root .env in this checkout is a PRODUCTION-style file (ENVIRONMENT=production, DATABASE_URL pointing at the
# Docker host "postgres", COMPOSE_FILE=docker-compose.prod.yml). Real environment variables take precedence over
# .env, so this script overrides only what local development needs, for this process only. .env is never edited.
#
# Database: the separate dev database "sap_brim_dev" (role "sap_brim_dev", same password as SAP_BRIM_DB_PASSWORD)
# on the Docker Postgres at 127.0.0.1:5434. The older "sap_brim_ai" database in that server is not used or touched.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $root

$envMap = @{}
Get-Content (Join-Path $root '.env') | ForEach-Object {
    if ($_ -match '^([A-Za-z_][A-Za-z0-9_]*)=(.*)$') { $envMap[$Matches[1]] = $Matches[2].Trim().Trim('"', "'") }
}
$pw = [uri]::EscapeDataString($envMap['SAP_BRIM_DB_PASSWORD'])

$env:DATABASE_URL = "postgresql://sap_brim_dev:$pw@127.0.0.1:5434/sap_brim_dev"
$env:ENVIRONMENT = 'development'
$env:ALLOWED_ORIGINS = 'http://localhost:5173,http://127.0.0.1:5173'

& (Join-Path $root '.venv\Scripts\python.exe') -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
