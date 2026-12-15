"""Discover local LLM models across Ollama, llama.cpp, LM Studio, vLLM, and local disk."""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_get_json(url: str, timeout: float = 1.0) -> tuple[bool, Any, str]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        host = urllib.request.urlparse(url).hostname or ""
        opener = _DIRECT_OPENER if host in ("127.0.0.1", "localhost", "::1") else None
        resp_ctx = opener.open(req, timeout=timeout) if opener else urllib.request.urlopen(req, timeout=timeout)
        with resp_ctx as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return True, json.loads(raw), ""
    except urllib.error.URLError as exc:
        return False, None, str(exc.reason)
    except Exception as exc:
        return False, None, str(exc)


def _format_bytes(num_bytes: int | float) -> str:
    if not num_bytes or num_bytes <= 0:
        return "—"
    gb = num_bytes / (1024 ** 3)
    if gb >= 1.0:
        return f"{gb:.1f} GB"
    mb = num_bytes / (1024 ** 2)
    return f"{mb:.0f} MB"


def _infer_capabilities(name: str, family: str = "", families: list[str] | None = None) -> list[str]:
    lower = f"{name} {family} {' '.join(families or [])}".lower()
    caps = ["chat"]
    if any(k in lower for k in ("embed", "bge-", "nomic-embed", "mxbai-embed", "minilm")):
        return ["embed"]
    if any(k in lower for k in ("vl", "vision", "llava", "minicpm-v", "moondream", "pixtral", "ui-tars", "mllama")):
        caps.append("vision")
    if any(k in lower for k in ("qwen3", "deepseek-r1", "qwq", "thinking", "r1", "gpt-oss")):
        caps.append("thinking")
    if any(k in lower for k in ("qwen", "llama3", "llama-3", "mistral", "mixtral", "deepseek", "gemma", "phi", "gpt-oss", "command-r")):
        caps.append("tools")
    if any(k in lower for k in ("coder", "code", "starcoder", "codellama", "qwen2.5-coder", "qwen3-coder")):
        caps.append("code")
    return caps


def _infer_project_role(name: str, caps: list[str], param_size: str) -> str:
    lower = name.lower()
    if "embed" in caps:
        return "Embeddings & RAG"
    if "vision" in caps:
        return "Vision-Language"
    if any(k in lower for k in ("1.7b", "1.5b", "0.6b", "3b", "4b", "mini", "nano")):
        return "Router / Fast"
    if any(k in lower for k in ("8b", "7b", "9b", "14b", "30b", "20b", "70b")):
        return "Orchestrator"
    if param_size:
        m = re.search(r"(\d+(?:\.\d+)?)\s*b", param_size.lower())
        if m and float(m.group(1)) <= 4.5:
            return "Router / Fast"
    return "General LLM"


def _estimate_param_and_quant(name: str, details: dict[str, Any] | None = None) -> tuple[str, str]:
    details = details or {}
    param_size = str(details.get("parameter_size") or "").strip()
    quant = str(details.get("quantization_level") or "").strip()
    if not param_size:
        m = re.search(r"[:\-_](\d+(?:\.\d+)?[bBmM](?:-a\d+b)?)", name, re.IGNORECASE)
        if m:
            param_size = m.group(1).upper()
    if not quant:
        m = re.search(r"(Q\d+_[A-Z0-9_]+|FP16|BF16|INT4|INT8)", name, re.IGNORECASE)
        if m:
            quant = m.group(1).upper()
    return param_size, quant


def find_ollama_binary() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    candidates = [
        Path.home() / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe",
        Path("C:/Program Files/Ollama/ollama.exe"),
        Path("/usr/local/bin/ollama"),
        Path("/usr/bin/ollama"),
    ]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.insert(0, Path(local_app) / "Programs" / "Ollama" / "ollama.exe")
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return str(cand)
    return None


def start_ollama_server(ollama_url: str = "http://127.0.0.1:11434") -> tuple[bool, str]:
    """Start local Ollama daemon if installed and wait briefly for HTTP readiness."""
    ok, _, _ = _http_get_json(f"{ollama_url.rstrip('/')}/api/tags", timeout=0.6)
    if ok:
        return True, "Ollama server is already running."

    binary = find_ollama_binary()
    if not binary:
        return False, "Ollama binary was not found on this machine."

    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
            subprocess, "DETACHED_PROCESS", 0x00000008
        )
    else:
        kwargs["start_new_session"] = True

    try:
        subprocess.Popen([binary, "serve"], **kwargs)
    except Exception as exc:
        return False, f"Could not start Ollama: {exc}"

    deadline = time.time() + 4.0
    while time.time() < deadline:
        ok, _, _ = _http_get_json(f"{ollama_url.rstrip('/')}/api/tags", timeout=0.5)
        if ok:
            return True, "Ollama server started."
        time.sleep(0.25)
    return False, "Ollama process launched but did not respond on port 11434 yet. Click Rescan in a few seconds."


def _probe_local_json(base_url: str, suffix: str, timeout: float = 0.9) -> tuple[bool, Any, str, str]:
    """Try base_url, and if 127.0.0.1 fails also try localhost (handles IPv6 binds)."""
    base = base_url.rstrip("/")
    ok, data, err = _http_get_json(f"{base}{suffix}", timeout=timeout)
    if ok:
        return True, data, "", base
    if "127.0.0.1" in base:
        alt = base.replace("127.0.0.1", "localhost", 1)
        ok2, data2, _ = _http_get_json(f"{alt}{suffix}", timeout=0.5)
        if ok2:
            return True, data2, "", alt
    return False, None, err, base


def _scan_ollama_manifests_on_disk(base: str, vram_budget_gb: float) -> list[dict[str, Any]]:
    """Scan ~/.ollama/models/manifests directly when Ollama HTTP daemon is stopped."""
    manifests_root = Path.home() / ".ollama" / "models" / "manifests" / "registry.ollama.ai"
    if not manifests_root.exists():
        return []
    found: list[dict[str, Any]] = []
    try:
        for file_path in manifests_root.rglob("*"):
            if not file_path.is_file():
                continue
            rel_parts = file_path.relative_to(manifests_root).parts
            if len(rel_parts) == 3 and rel_parts[0] == "library":
                name = f"{rel_parts[1]}:{rel_parts[2]}"
            elif len(rel_parts) >= 2:
                name = f"{'/'.join(rel_parts[:-1])}:{rel_parts[-1]}"
            else:
                continue
            size_bytes = 0
            try:
                manifest = json.loads(file_path.read_text(encoding="utf-8", errors="replace"))
                cfg = manifest.get("config") or {}
                size_bytes += int(cfg.get("size") or 0)
                for layer in manifest.get("layers") or []:
                    size_bytes += int(layer.get("size") or 0)
            except Exception:
                pass
            param_size, quant = _estimate_param_and_quant(name)
            caps = _infer_capabilities(name)
            est_vram_gb = round(size_bytes / (1024 ** 3), 2) if size_bytes else None
            found.append(
                {
                    "id": f"ollama-disk::{name}",
                    "name": name,
                    "display_name": name,
                    "provider": "ollama",
                    "provider_label": "Ollama (Stopped)",
                    "endpoint": base,
                    "parameter_size": param_size or "—",
                    "quantization": quant or "—",
                    "family": "",
                    "size_bytes": size_bytes,
                    "size_label": _format_bytes(size_bytes),
                    "vram_gb": est_vram_gb,
                    "fits_vram": (est_vram_gb is None) or (est_vram_gb <= vram_budget_gb),
                    "loaded_in_vram": False,
                    "vram_used_label": "",
                    "capabilities": caps,
                    "project_role": _infer_project_role(name, caps, param_size),
                    "runnable": False,
                    "stopped_ollama": True,
                }
            )
    except Exception:
        return []
    return found


def _scan_ollama(ollama_url: str, vram_budget_gb: float) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    ok_tags, tags_data, err, base = _probe_local_json(ollama_url, "/api/tags", timeout=1.0)
    models: list[dict[str, Any]] = []
    running_map: dict[str, dict[str, Any]] = {}

    if ok_tags and isinstance(tags_data, dict):
        ok_ps, ps_data, _ = _http_get_json(f"{base}/api/ps", timeout=0.8)
        if ok_ps and isinstance(ps_data, dict):
            for rm in ps_data.get("models") or []:
                rname = rm.get("name") or rm.get("model")
                if rname:
                    running_map[rname] = rm

        for m in tags_data.get("models") or []:
            name = m.get("name") or m.get("model") or ""
            if not name:
                continue
            details = m.get("details") or {}
            size_bytes = int(m.get("size") or 0)
            param_size, quant = _estimate_param_and_quant(name, details)
            family = str(details.get("family") or "")
            families = details.get("families") or []
            caps = _infer_capabilities(name, family, families)
            running_info = running_map.get(name)
            vram_bytes = int(running_info.get("size_vram") or 0) if running_info else 0
            est_vram_gb = round((vram_bytes or size_bytes) / (1024 ** 3), 2) if (vram_bytes or size_bytes) else None
            models.append(
                {
                    "id": f"ollama::{name}",
                    "name": name,
                    "display_name": name,
                    "provider": "ollama",
                    "provider_label": "Ollama",
                    "endpoint": base,
                    "parameter_size": param_size or "—",
                    "quantization": quant or "—",
                    "family": family,
                    "size_bytes": size_bytes,
                    "size_label": _format_bytes(size_bytes),
                    "vram_gb": est_vram_gb,
                    "fits_vram": (est_vram_gb is None) or (est_vram_gb <= vram_budget_gb),
                    "loaded_in_vram": bool(running_info),
                    "vram_used_label": _format_bytes(vram_bytes) if vram_bytes else "",
                    "capabilities": caps,
                    "project_role": _infer_project_role(name, caps, param_size),
                    "runnable": "embed" not in caps,
                }
            )
        return {
            "id": "ollama",
            "name": "Ollama",
            "url": base,
            "status": "online",
            "model_count": len(models),
            "error": "",
        }, models

    # Fallback: check ollama binary (including Windows AppData path) & manifests on disk
    ollama_bin = find_ollama_binary()
    if ollama_bin:
        try:
            proc = subprocess.run(
                [ollama_bin, "list"],
                capture_output=True,
                text=True,
                timeout=2.5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
                for ln in lines[1:]:
                    parts = re.split(r"\s{2,}", ln)
                    if not parts:
                        continue
                    name = parts[0]
                    size_str = parts[2] if len(parts) > 2 else "—"
                    param_size, quant = _estimate_param_and_quant(name)
                    caps = _infer_capabilities(name)
                    models.append(
                        {
                            "id": f"ollama::{name}",
                            "name": name,
                            "display_name": name,
                            "provider": "ollama",
                            "provider_label": "Ollama (Stopped)",
                            "endpoint": base,
                            "parameter_size": param_size or "—",
                            "quantization": quant or "—",
                            "family": "",
                            "size_bytes": 0,
                            "size_label": size_str,
                            "vram_gb": None,
                            "fits_vram": True,
                            "loaded_in_vram": False,
                            "vram_used_label": "",
                            "capabilities": caps,
                            "project_role": _infer_project_role(name, caps, param_size),
                            "runnable": False,
                            "stopped_ollama": True,
                        }
                    )
        except Exception:
            pass

    if not models:
        models = _scan_ollama_manifests_on_disk(base, vram_budget_gb)

    return {
        "id": "ollama",
        "name": "Ollama",
        "url": base,
        "status": "cli_only" if models else "offline",
        "installed": bool(ollama_bin),
        "model_count": len(models),
        "error": err or ("Ollama server stopped" if models else "Not reachable"),
    }, models


def _scan_openai_compatible(
    provider_id: str,
    provider_label: str,
    url: str,
    vram_budget_gb: float,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    base = url.rstrip("/")
    if not base:
        return {
            "id": provider_id,
            "name": provider_label,
            "url": "",
            "status": "disabled",
            "model_count": 0,
            "error": "Not configured",
        }, []

    ok, data, err, base = _probe_local_json(base, "/v1/models", timeout=0.8)
    models: list[dict[str, Any]] = []
    if ok and isinstance(data, dict) and (isinstance(data.get("data"), list) or isinstance(data.get("models"), list)):
        items = data.get("data") or data.get("models") or []
        for item in items:
            mid = item.get("id") or item.get("model") or ""
            if not mid:
                continue
            param_size, quant = _estimate_param_and_quant(mid)
            caps = _infer_capabilities(mid)
            models.append(
                {
                    "id": f"{provider_id}::{mid}",
                    "name": mid,
                    "display_name": mid.split("/")[-1],
                    "provider": provider_id,
                    "provider_label": provider_label,
                    "endpoint": base,
                    "parameter_size": param_size or "—",
                    "quantization": quant or "—",
                    "family": str(item.get("owned_by") or ""),
                    "size_bytes": 0,
                    "size_label": "Loaded",
                    "vram_gb": None,
                    "fits_vram": True,
                    "loaded_in_vram": True,
                    "vram_used_label": "Active server",
                    "capabilities": caps,
                    "project_role": _infer_project_role(mid, caps, param_size),
                    "runnable": "embed" not in caps,
                }
            )
        return {
            "id": provider_id,
            "name": provider_label,
            "url": base,
            "status": "online",
            "model_count": len(models),
            "error": "",
        }, models

    return {
        "id": provider_id,
        "name": provider_label,
        "url": base,
        "status": "offline",
        "model_count": 0,
        "error": err or "Not reachable",
    }, []


def _scan_local_gguf_files(models_dir: str, workspace_dir: Path, vram_budget_gb: float) -> list[dict[str, Any]]:
    search_roots: list[Path] = []
    if models_dir:
        search_roots.append(Path(models_dir).expanduser())
    search_roots.append(workspace_dir / "models")
    for candidate in (
        Path.home() / ".lmstudio" / "models",
        Path.home() / ".cache" / "lm-studio" / "models",
        Path.home() / "models",
    ):
        if candidate.exists():
            search_roots.append(candidate)

    seen_paths: set[str] = set()
    found: list[dict[str, Any]] = []
    for root in search_roots:
        if not root.exists() or not root.is_dir():
            continue
        try:
            for path in root.rglob("*.gguf"):
                resolved = str(path.resolve())
                if resolved in seen_paths:
                    continue
                seen_paths.add(resolved)
                try:
                    size_bytes = path.stat().st_size
                except OSError:
                    size_bytes = 0
                name = path.stem
                param_size, quant = _estimate_param_and_quant(name)
                caps = _infer_capabilities(name)
                est_vram_gb = round(size_bytes / (1024 ** 3), 2) if size_bytes else None
                found.append(
                    {
                        "id": f"gguf::{resolved}",
                        "name": name,
                        "display_name": f"{name}.gguf",
                        "provider": "local_gguf",
                        "provider_label": "Local GGUF (Unserved)",
                        "endpoint": resolved,
                        "parameter_size": param_size or "—",
                        "quantization": quant or "—",
                        "family": "GGUF",
                        "size_bytes": size_bytes,
                        "size_label": _format_bytes(size_bytes),
                        "vram_gb": est_vram_gb,
                        "fits_vram": (est_vram_gb is None) or (est_vram_gb <= vram_budget_gb),
                        "loaded_in_vram": False,
                        "vram_used_label": "",
                        "capabilities": caps,
                        "project_role": _infer_project_role(name, caps, param_size),
                        "runnable": False,
                    }
                )
        except Exception:
            continue
    return found[:30]


def _scan_hf_cache(vram_budget_gb: float) -> list[dict[str, Any]]:
    """Fast top-level scan of ~/.cache/huggingface/hub for locally cached models."""
    hub_dir = Path.home() / ".cache" / "huggingface" / "hub"
    if not hub_dir.exists() or not hub_dir.is_dir():
        return []
    found: list[dict[str, Any]] = []
    try:
        for entry in sorted(hub_dir.iterdir()):
            if not entry.is_dir() or not entry.name.startswith("models--"):
                continue
            repo = entry.name[len("models--") :].replace("--", "/")
            param_size, quant = _estimate_param_and_quant(repo)
            caps = _infer_capabilities(repo)
            found.append(
                {
                    "id": f"hf::{repo}",
                    "name": repo,
                    "display_name": repo.split("/")[-1],
                    "provider": "hf_cache",
                    "provider_label": "HuggingFace Cache (Unserved)",
                    "endpoint": str(entry),
                    "parameter_size": param_size or "—",
                    "quantization": quant or "—",
                    "family": repo.split("/")[0] if "/" in repo else "",
                    "size_bytes": 0,
                    "size_label": "Cached",
                    "vram_gb": None,
                    "fits_vram": True,
                    "loaded_in_vram": False,
                    "vram_used_label": "",
                    "capabilities": caps,
                    "project_role": _infer_project_role(repo, caps, param_size),
                    "runnable": False,
                }
            )
            if len(found) >= 15:
                break
    except Exception:
        return []
    return found


def discover_local_models(settings: dict[str, Any], workspace_dir: Path) -> dict[str, Any]:
    """Probe all configured local LLM runtimes, XALGV /api/models, and local model files concurrently."""
    from backend.xalgv_bridge import fetch_xalgv_models

    vram_budget = float(settings.get("vram_budget_gb") or 8.0)
    xalgv_url = str(settings.get("xalgv_url") or "http://127.0.0.1:7860")
    ollama_url = str(settings.get("ollama_url") or "http://127.0.0.1:11434")
    llamacpp_url = str(settings.get("llamacpp_url") or "http://127.0.0.1:8081")
    lmstudio_url = str(settings.get("lmstudio_url") or "http://127.0.0.1:1234")
    vllm_url = str(settings.get("vllm_url") or "http://127.0.0.1:8000")
    models_dir = str(settings.get("models_dir") or "")

    providers: list[dict[str, Any]] = []
    all_models: list[dict[str, Any]] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=7) as pool:
        f_xalgv = pool.submit(fetch_xalgv_models, xalgv_url)
        f_ollama = pool.submit(_scan_ollama, ollama_url, vram_budget)
        f_llama = pool.submit(_scan_openai_compatible, "llamacpp", "llama.cpp", llamacpp_url, vram_budget)
        f_lms = pool.submit(_scan_openai_compatible, "lmstudio", "LM Studio", lmstudio_url, vram_budget)
        f_vllm = pool.submit(_scan_openai_compatible, "vllm", "vLLM", vllm_url, vram_budget)
        f_gguf = pool.submit(_scan_local_gguf_files, models_dir, workspace_dir, vram_budget)
        f_hf = pool.submit(_scan_hf_cache, vram_budget)

        xalgv_info = f_xalgv.result()
        providers.append(
            {
                "id": "xalgv",
                "name": "XALGV",
                "url": xalgv_url,
                "status": "online" if xalgv_info.get("online") else "offline",
                "model_count": len(xalgv_info.get("models") or []),
                "error": xalgv_info.get("error") or "",
            }
        )

        for fut in (f_ollama, f_llama, f_lms, f_vllm):
            prov, mods = fut.result()
            providers.append(prov)
            all_models.extend(mods)

        all_models.extend(f_gguf.result())
        all_models.extend(f_hf.result())

    # Enrich existing Ollama models & add any XALGV-reported models not already discovered
    xalgv_names = set(xalgv_info.get("models") or [])
    suggested_name = str(xalgv_info.get("suggested_model") or "")
    default_name = str(xalgv_info.get("default_model") or "")
    existing_names = {m["name"] for m in all_models if m["runnable"]}

    for m in all_models:
        if m["name"] in xalgv_names:
            m["xalgv_supported"] = True
        if suggested_name and m["name"] == suggested_name:
            m["xalgv_suggested"] = True
        if default_name and m["name"] == default_name:
            m["xalgv_default"] = True

    if xalgv_info.get("online"):
        for xname in xalgv_info.get("models") or []:
            if xname in existing_names:
                continue
            param_size, quant = _estimate_param_and_quant(xname)
            caps = _infer_capabilities(xname)
            all_models.append(
                {
                    "id": f"xalgv::{xname}",
                    "name": xname,
                    "display_name": xname,
                    "provider": "ollama",
                    "provider_label": "XALGV · Ollama",
                    "endpoint": ollama_url.rstrip("/"),
                    "parameter_size": param_size or "—",
                    "quantization": quant or "—",
                    "family": "",
                    "size_bytes": 0,
                    "size_label": "XALGV",
                    "vram_gb": None,
                    "fits_vram": True,
                    "loaded_in_vram": False,
                    "vram_used_label": "",
                    "capabilities": caps,
                    "project_role": _infer_project_role(xname, caps, param_size),
                    "runnable": "embed" not in caps,
                    "xalgv_supported": True,
                    "xalgv_suggested": (xname == suggested_name),
                    "xalgv_default": (xname == default_name),
                }
            )

    # Sort: loaded in VRAM first, then XALGV suggested, then runnable chat models, then local files
    all_models.sort(
        key=lambda m: (
            0 if m["loaded_in_vram"] else 1,
            0 if m.get("xalgv_suggested") else 1,
            0 if m["runnable"] else 1,
            0 if m.get("stopped_ollama") else 1,
            m["provider"],
            m["name"].lower(),
        )
    )

    return {
        "scanned_at": time.time(),
        "vram_budget_gb": vram_budget,
        "ollama_installed": bool(find_ollama_binary()),
        "xalgv_online": bool(xalgv_info.get("online")),
        "xalgv_suggested_model": suggested_name,
        "xalgv_default_model": default_name,
        "providers": providers,
        "models": all_models,
        "runnable_count": sum(1 for m in all_models if m["runnable"]),
        "recommended_pulls": [
            {"name": "qwen3.5:9b", "role": "XALGV Default Orchestrator & Vision (8 GB VRAM)"},
            {"name": "qwen3:8b", "role": "Orchestrator (8 GB VRAM, Q4_K_M ~5.2 GB)"},
            {"name": "qwen2.5-vl:7b", "role": "Vision-Language (GUI / Screenshot analysis)"},
            {"name": "bge-m3", "role": "Local Embeddings (Document RAG)"},
        ],
    }
