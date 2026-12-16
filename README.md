# XALGV

XALGV is a local computer-use agent powered by Ollama. It can browse with Chromium, capture evidence, and run verified workflows with Browser, Coding, Research, and Document specialists. The Python agent runs on the host. Docker supplies the browser sandbox and SearXNG search service.

## Setup on Windows

Install Python 3.11 or newer, Docker Desktop with Compose, and [Ollama](https://ollama.com/). Start Docker Desktop and Ollama. If Ollama is not already running, run `ollama serve` in a separate terminal.

From the repository root in PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
ollama pull qwen3.5:9b
docker compose up -d --build
docker compose ps
.\.venv\Scripts\python -m local_agent.main health
```

On Linux or macOS, create the virtual environment with `python3 -m venv .venv` and use `./.venv/bin/python` in place of the Windows Python path.

The full requirements install includes runtime, development, browser test, RAG, and sandbox Python dependencies. Host dependency versions are maintained in `pyproject.toml`. The Docker image installs its own Python and system packages. To install just the host runtime, use `python -m pip install -e .` with the virtual environment active.

## Quick start with Docker only

```bash
cp .env.example .env
docker compose --profile agent up -d --build   # sandbox + search + web UI at http://localhost:7860
```

`scripts/install.sh` and `scripts/install.ps1` do the same with checks. See [Deploying XALGV](docs/DEPLOYMENT.md) for
Docker Hub images, release zips, ports, configuration and troubleshooting.

## Run a single agent

```powershell
$shot = "browser-$(Get-Date -Format yyyyMMdd-HHmmss).png"
.\.venv\Scripts\python -m local_agent.main run "Open https://example.com, save a viewport screenshot to /workspace/evidence/$shot, and describe the page using browser_screenshot with describe=true."
```

The sandbox's `/workspace` maps to this checkout's `workspace/` directory. Look for the screenshot under `workspace/evidence/` and watch the browser through [noVNC](http://127.0.0.1:6080/vnc.html?autoconnect=true&path=websockify).

Use `run --acceptance checks.json` when completion must pass deterministic checks. Shell and Python execution require `--allow-execution` and matching host and sandbox admin tokens. Keep credentials out of the workspace. See the [security guide](docs/xbrowser-security.md) for configuration.

## Run a multi-agent workflow

The caller supplies the trusted tasks, output paths, permissions, and verification criteria in a JSON contract. The bundled form example needs the local fixture setup in the [workflow guide](docs/multi-agent-workflows.md).

```powershell
.\.venv\Scripts\python -m local_agent.main multi-run "Inspect the form and generate a verified Python schema" --contract examples/form-schema-workflow.json
.\.venv\Scripts\python -m local_agent.main multi-inspect form_demo
```

Use a fresh run ID and matching artifact paths for a new execution. To continue an interrupted run within its original deadline, use `multi-resume <run_id>`. Review uncertain effects before confirming them. Workflow outputs are under `workspace/artifacts/<run_id>/`, and the journal is under `data/agent-runs/`.

## Configure models and services

- Change the model tags and context lengths in `DEFAULT_MODEL_ROLES` in [local_agent/config.py](local_agent/config.py). Pull any new Ollama tag before running. The planner and executor use the same tag by default to reduce reloads.
- The default local endpoints are Ollama on port **11434**, the sandbox API on **9000**, noVNC on **6080**, and SearXNG on **8080**. Set `XALGV_OLLAMA_URL`, `XALGV_SANDBOX_URL`, or `XALGV_SEARXNG_URL` to use different endpoints.
- If `ollama serve` reports that port 11434 is already in use, check whether the existing instance is healthy with `ollama list`.

## Features added in the final review

- **Models on this machine.** `xalgv models --grant` lets XALGV list the Ollama models you have installed (nothing is queried without that permission). `xalgv models` shows them and how each role maps; runs then fall back to an installed model when the configured one is missing. `--revoke` withdraws consent.
- **Web monitoring.** `xalgv monitor add --query "ollama release" --every 60`, `monitor add --url https://...`, then `monitor run` (or `check`). Changes are diffed and logged to `data/monitor_events.jsonl`. URL watches go through the sandbox browser and its network policy.
- **Office.** `office_create_presentation` (.pptx), `office_convert` (pdf, docx, odt, xlsx, csv, pptx, png ...), `office_preview` (PNG pages for the vision model), Markdown input for documents and decks, spreadsheet formulas recalculated by LibreOffice.
- **Browser.** Scripted same-site POSTs allowed (fixes "You're offline" on YouTube/Flipkart), DNS cache, IPv4-first connections, retries on transient network errors, wheel-based scrolling of the pane under the pointer, hover-then-click with recovery, and a visible red agent cursor.

## Test and benchmark

Install local headless Chromium for the fixture tests. The Docker sandbox already ships with Chromium.

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path (Get-Location) '.cache\playwright'
.\.venv\Scripts\python -m playwright install --only-shell chromium
.\.venv\Scripts\python -m pytest tests -q
.\.venv\Scripts\python -m eval.multi_agent --repeats 3
```

The last command runs the paired live Qwen evaluation and writes its report under `.cache/multi-agent-release/`. See the [release guide](docs/multi-agent-release.md) for the fixture, measurements, and qualification criteria.

## Repository map

| Path | Purpose |
| --- | --- |
| `local_agent/core/` | Single-agent planning, execution, and verification |
| `local_agent/agents/` | Specialist runtime, orchestration, resource leases, and recovery |
| `sandbox/xbrowser/` | Chromium sessions, browser actions, network policy, and evidence |
| `examples/` | Trusted workflow contracts |
| `eval/` and `tests/` | Benchmarks and regression tests |
| `local_agent/model_discovery.py`, `local_agent/monitor.py` | Consent-gated model discovery; web monitoring |
| `sandbox/office_server.py`, `sandbox/libreoffice.py` | Word/Excel/PowerPoint creation and the LibreOffice runner |
| `docs/` | [Deployment](docs/DEPLOYMENT.md), [browser architecture](docs/xbrowser-architecture.md) and [multi-agent design](docs/multi-agent-architecture.md) |

## Web UI Dashboard

Start the agent web interface locally:

```powershell
.\.venv\Scripts\python run_web.py
# or: .\.venv\Scripts\python -m local_agent.main ui
```

Open [http://localhost:7860](http://localhost:7860) to interact with the agent through a web interface, attach images, and monitor runs.

Stop the Docker services with `docker compose down`.
