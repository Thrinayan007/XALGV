# One-command setup for Windows (PowerShell). Requires Docker Desktop; Ollama is optional on the host.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw "Docker Desktop is not installed: https://docs.docker.com/desktop/" }
docker info *> $null
if ($LASTEXITCODE -ne 0) { throw "Docker Desktop is not running. Start it and retry." }

if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "Created .env from .env.example" }
New-Item -ItemType Directory -Force workspace, data, traces | Out-Null

$registry = (Select-String -Path .env -Pattern '^XALGV_REGISTRY=(.+)$' -ErrorAction SilentlyContinue)
if ($registry) { docker compose pull } else { docker compose build }
docker compose --profile agent up -d

if (Get-Command ollama -ErrorAction SilentlyContinue) {
  Write-Host "Ollama found. Installed models:"; ollama list
  Write-Host "Pull the default model if needed:  ollama pull qwen3.5:9b"
} else {
  Write-Host "Ollama not found. Install it from https://ollama.com (or: docker compose --profile ollama up -d)"
}
Write-Host ""
Write-Host "Agent UI:     http://localhost:7860"
Write-Host "Watch the VM: http://localhost:6080/vnc.html"
