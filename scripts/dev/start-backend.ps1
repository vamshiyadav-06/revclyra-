# Local development backend (FastAPI, http://127.0.0.1:8000).
#
# The root .env in this checkout is a PRODUCTION-style file (ENVIRONMENT=production, DATABASE_URL pointing at the
# Docker host "postgres", COMPOSE_FILE=docker-compose.prod.yml). Real environment variables take precedence over
# .env, so this script overrides only what local development needs, for this process only. .env is never edited.
#
<#
Local development defaults to the separate sap_brim_dev database on 127.0.0.1:5434. Override that default without
editing this script with -DatabaseUrl, or with SAP_BRIM_DEV_DATABASE_{NAME,USER,HOST,PORT}. This is intentionally a
per-process override: production .env settings and its database are never modified.
#>
param(
    [string]$DatabaseUrl = $env:SAP_BRIM_DEV_DATABASE_URL,
    [string]$DatabaseName = $env:SAP_BRIM_DEV_DATABASE_NAME,
    [string]$DatabaseUser = $env:SAP_BRIM_DEV_DATABASE_USER,
    [string]$DatabaseHost = $env:SAP_BRIM_DEV_DATABASE_HOST,
    [int]$DatabasePort = $(if ($env:SAP_BRIM_DEV_DATABASE_PORT) { [int]$env:SAP_BRIM_DEV_DATABASE_PORT } else { 5434 })
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $root

if (-not $DatabaseUrl) {
    $envMap = @{}
    Get-Content (Join-Path $root '.env') | ForEach-Object {
        if ($_ -match '^([A-Za-z_][A-Za-z0-9_]*)=(.*)$') { $envMap[$Matches[1]] = $Matches[2].Trim().Trim('"', "'") }
    }
    if (-not $envMap['SAP_BRIM_DB_PASSWORD']) { throw 'SAP_BRIM_DB_PASSWORD is required to construct the local development database URL.' }
    if (-not $DatabaseName) { $DatabaseName = 'sap_brim_dev' }
    if (-not $DatabaseUser) { $DatabaseUser = 'sap_brim_dev' }
    if (-not $DatabaseHost) { $DatabaseHost = '127.0.0.1' }
    $pw = [uri]::EscapeDataString($envMap['SAP_BRIM_DB_PASSWORD'])
    $DatabaseUrl = "postgresql://$DatabaseUser`:$pw@$DatabaseHost`:$DatabasePort/$DatabaseName"
}

$env:DATABASE_URL = $DatabaseUrl
$env:ENVIRONMENT = 'development'
$env:ALLOWED_ORIGINS = 'http://localhost:5173,http://127.0.0.1:5173'

& (Join-Path $root '.venv\Scripts\python.exe') -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
