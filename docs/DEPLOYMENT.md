# Deploying XALGV

XALGV has three parts: the **agent** (planner, tools, web UI/CLI), the **sandbox** (a Debian container with
Chromium, LibreOffice, a virtual desktop and the tool API) and **SearXNG** (private web search). Ollama
supplies the models and normally runs on the host so it can use the GPU.

You can ship it two ways. Both start the same stack.

## Option A — Docker Hub images (recommended for other people)

Publish once:

```bash
docker login
scripts/build_release.sh push <your-dockerhub-name>      # builds and pushes xalgv-sandbox and xalgv-agent
```

Tags: the version from `pyproject.toml` plus `latest`. A GitHub Actions workflow
(`.github/workflows/docker-publish.yml`) does the same on every `v*` tag; add the repository secrets
`DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`.

Anyone can then run it with only `compose.yaml`, `.env` and the `searxng/` folder:

```bash
echo "XALGV_REGISTRY=<your-dockerhub-name>" >> .env
docker compose pull
docker compose --profile agent up -d
```

## Option B — release zip

```bash
scripts/build_release.sh zip        # dist/xalgv-<version>.zip, without browser profiles, data, traces or .env
```

The receiver unzips it and runs `scripts/install.sh` (Linux/macOS) or `scripts/install.ps1` (Windows). Images are
built on their machine (first build takes 10 to 20 minutes and downloads about 2.5 GB).

## What the receiver needs

| Requirement | Notes |
| --- | --- |
| Docker Desktop or Docker Engine with Compose v2 | 4 GB RAM free for the sandbox |
| Ollama with a model | `ollama pull qwen3.5:9b` (default). Run `xalgv models --grant` then `xalgv models` to use whatever is installed instead |
| ~8 GB disk | images plus the model |

## Ports

| Port | Service | Bound to |
| --- | --- | --- |
| 7860 | Agent web UI | 127.0.0.1 |
| 9000 | Sandbox tool API | 127.0.0.1 |
| 6080 | noVNC: `http://localhost:6080/vnc.html` shows the agent's desktop live | 127.0.0.1 |
| 8080 | SearXNG | 127.0.0.1 |
| 11434 | Ollama (host, or `--profile ollama`) | host |

Nothing is published on external interfaces. Do not change the bindings to `0.0.0.0` without adding authentication.

## Configuration

Copy `.env.example` to `.env`. The most useful settings:

| Variable | Default | Effect |
| --- | --- | --- |
| `XALGV_OLLAMA_URL` | `http://host.docker.internal:11434` | Where Ollama is |
| `XBROWSER_BACKGROUND_WRITES` | `same-site` | `deny`, `same-site` or `any`; see `docs/xbrowser-security.md` |
| `XBROWSER_CURSOR` | `1` | Draw the red agent cursor (visible in noVNC and screenshots) |
| `XBROWSER_ALLOWED_DOMAINS` / `XBROWSER_DENIED_DOMAINS` | empty | Domain allow/deny lists |
| `SANDBOX_ADMIN_TOKEN` | empty | Enables shell/Python tools when set on both sides |
| `XALGV_LO_TIMEOUT` | `120` | LibreOffice conversion timeout in seconds |

## Verify an installation

```bash
docker compose ps                                          # sandbox should be "healthy"
curl http://127.0.0.1:9000/tools/office/status?smoke=true  # LibreOffice: version + a real PDF conversion
docker compose run --rm agent health                       # Ollama + sandbox reachable
docker compose run --rm agent models --grant               # allow model discovery, then:
docker compose run --rm agent models                       # list installed models and role mapping
```

## Updating and backups

`docker compose pull && docker compose --profile agent up -d` updates. Your files live in `workspace/`, memory and
monitor watches in `data/`, run traces in `traces/`; back those up. The browser profile (cookies and sign-ins) is
under `workspace/.xbrowser/`; treat it as a credential store and never include it in a zip you share.

## Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| A site loads, then says "You're offline" | Scripted POSTs blocked. Check `XBROWSER_BACKGROUND_WRITES` is not `deny`; look for `background_write_blocked` events |
| `DNS_FAILED` | Docker DNS. The compose file pins 1.1.1.1 and 8.8.8.8; on campus networks that block them, set your network's DNS in `compose.yaml` |
| `NETWORK_ERROR` after 3 attempts | The site is unreachable from the container (firewall, VPN). Test with `docker exec xalgv_sandbox curl -I https://example.com` |
| `NAVIGATION_DENIED` | Address is private/loopback, or the domain is on the deny list or not on the allow list |
| Chromium crashes on heavy pages | Needs `shm_size: 1g` (already set) and 4 GB memory |
| Office conversion produces nothing | `curl .../tools/office/status?smoke=true`; the response names the failure |
| Cannot find Ollama from the container | Linux: `extra_hosts: host.docker.internal:host-gateway` (already set); make sure Ollama listens on `0.0.0.0` (`OLLAMA_HOST=0.0.0.0`) |
