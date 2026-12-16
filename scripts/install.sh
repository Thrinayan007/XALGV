#!/usr/bin/env bash
# One-command setup for Linux/macOS: checks Docker + Ollama, builds or pulls images, starts the stack.
set -euo pipefail
cd "$(dirname "$0")/.."

need() { command -v "$1" >/dev/null 2>&1 || { echo "Missing: $1. $2" >&2; exit 1; }; }
need docker "Install Docker: https://docs.docker.com/get-docker/"
docker compose version >/dev/null 2>&1 || { echo "Docker Compose v2 is required." >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "The Docker daemon is not running. Start Docker and retry." >&2; exit 1; }

[ -f .env ] || { cp .env.example .env; echo "Created .env from .env.example"; }
mkdir -p workspace data traces
chmod 777 workspace 2>/dev/null || true   # the sandbox runs as uid 1000

if [ -n "${XALGV_REGISTRY:-$(grep -E '^XALGV_REGISTRY=' .env | cut -d= -f2-)}" ]; then
  docker compose pull
else
  docker compose build
fi
docker compose --profile agent up -d

if command -v ollama >/dev/null 2>&1; then
  echo "Ollama found. Installed models:"; ollama list || true
  echo "Pull the default model if needed:  ollama pull qwen3.5:9b"
else
  echo "Ollama not found on this machine. Install it from https://ollama.com or run: docker compose --profile ollama up -d"
fi
echo
echo "Agent UI:     http://localhost:7860"
echo "Watch the VM: http://localhost:6080/vnc.html"
echo "Health check: docker compose run --rm agent health"
