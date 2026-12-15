"""Non-invasive adapter/bridge connecting the ChatGPT UI to the XALGV GitHub backend.

All interactions use XALGV's existing HTTP endpoints (/api/models, /api/run, /api/artifact),
Docker service ports (sandbox :9000, SearXNG :8080, noVNC :6080), and read-only SQLite/workspace
inspection—without modifying any files inside XALGV/.
"""

from __future__ import annotations

import base64
import concurrent.futures
import io
import json
import mimetypes
import os
import shutil
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _open_url(req: urllib.request.Request, timeout: float):
    host = urllib.parse.urlparse(req.full_url).hostname or ""
    if host in ("127.0.0.1", "localhost", "::1"):
        return _DIRECT_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _probe_http(url: str, timeout: float = 0.8) -> tuple[bool, int, bytes, str]:
    req = urllib.request.Request(url, headers={"Accept": "application/json,text/html,*/*"})
    urls = [url]
    parsed = urllib.parse.urlparse(url)
    if parsed.hostname == "127.0.0.1":
        urls.append(url.replace("127.0.0.1", "localhost", 1))
    last_err = ""
    for candidate in urls:
        try:
            r = urllib.request.Request(candidate, headers={"Accept": "application/json,text/html,*/*"})
            with _open_url(r, timeout=timeout) as resp:
                return True, int(resp.status), resp.read(250_000), ""
        except urllib.error.HTTPError as exc:
            return False, exc.code, b"", str(exc)
        except Exception as exc:
            last_err = str(exc)
    return False, 0, b"", last_err


def find_xalgv_root(workspace_dir: Path, settings: dict[str, Any] | None = None) -> Path | None:
    """Locate the XALGV checkout directory."""
    candidates: list[Path] = []
    if settings and settings.get("xalgv_root"):
        candidates.append(Path(str(settings["xalgv_root"])).expanduser())
    candidates.extend([workspace_dir / "XALGV", workspace_dir.parent / "XALGV"])
    for cand in candidates:
        if (cand / "local_agent" / "ui.py").is_file():
            return cand.resolve()
    return None


def find_xalgv_python(xalgv_root: Path | None) -> str | None:
    """Find a Python interpreter that can run `python -m local_agent.ui`."""
    if not xalgv_root:
        return None
    venv_cands = [
        xalgv_root / ".venv" / "Scripts" / "python.exe",
        xalgv_root / ".venv" / "bin" / "python",
        xalgv_root / "venv" / "Scripts" / "python.exe",
        xalgv_root / "venv" / "bin" / "python",
    ]
    for p in venv_cands:
        if p.is_file():
            return str(p)
    # Check current interpreter only if fastapi + uvicorn + pydantic are installed
    try:
        import importlib.util

        if all(importlib.util.find_spec(m) for m in ("fastapi", "uvicorn", "pydantic", "httpx")):
            import sys

            return sys.executable
    except Exception:
        pass
    return None


def get_xalgv_status(workspace_dir: Path, settings: dict[str, Any]) -> dict[str, Any]:
    """Check health of XALGV UI (:7860), Sandbox (:9000), SearXNG (:8080), noVNC (:6080), Ollama (:11434)."""
    xalgv_root = find_xalgv_root(workspace_dir, settings)
    xalgv_url = str(settings.get("xalgv_url") or "http://127.0.0.1:7860").rstrip("/")
    sandbox_url = str(settings.get("xalgv_sandbox_url") or "http://127.0.0.1:9000").rstrip("/")
    searxng_url = str(settings.get("xalgv_searxng_url") or settings.get("searxng_url") or "http://127.0.0.1:8080").rstrip("/")
    novnc_url = str(settings.get("xalgv_novnc_url") or "http://127.0.0.1:6080").rstrip("/")
    ollama_url = str(settings.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        f_ui = pool.submit(_probe_http, f"{xalgv_url}/api/models", 0.9)
        f_sb = pool.submit(_probe_http, f"{sandbox_url}/health", 0.8)
        f_sx = pool.submit(_probe_http, f"{searxng_url}/", 0.8)
        f_vnc = pool.submit(_probe_http, f"{novnc_url}/vnc.html", 0.8)
        f_ol = pool.submit(_probe_http, f"{ollama_url}/api/tags", 0.8)

        ui_ok, _, ui_raw, ui_err = f_ui.result()
        sb_ok, _, sb_raw, sb_err = f_sb.result()
        sx_ok, _, sx_raw, sx_err = f_sx.result()
        vnc_ok, _, _, vnc_err = f_vnc.result()
        ol_ok, _, ol_raw, ol_err = f_ol.result()

    ui_models: dict[str, Any] = {}
    if ui_ok and ui_raw:
        try:
            ui_models = json.loads(ui_raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            ui_ok = False

    sb_healthy = False
    if sb_ok and sb_raw:
        try:
            sb_healthy = json.loads(sb_raw.decode("utf-8", errors="replace")).get("status") == "ok"
        except Exception:
            sb_healthy = True

    sx_healthy = sx_ok and (b"searx" in sx_raw.lower() or b"search" in sx_raw.lower() or sx_raw.strip().startswith(b"{"))
    ol_count = 0
    if ol_ok and ol_raw:
        try:
            ol_count = len(json.loads(ol_raw.decode("utf-8", errors="replace")).get("models") or [])
        except Exception:
            pass

    xalgv_python = find_xalgv_python(xalgv_root)

    return {
        "repo_found": xalgv_root is not None,
        "xalgv_root": str(xalgv_root) if xalgv_root else "",
        "can_auto_start": xalgv_python is not None,
        "ui": {
            "online": ui_ok,
            "url": xalgv_url,
            "models": ui_models.get("models") or [],
            "default_model": ui_models.get("default_model") or "",
            "suggested_model": ui_models.get("suggested_model") or "",
            "error": ui_models.get("error") or ui_err,
        },
        "sandbox": {"online": sb_healthy, "url": sandbox_url, "error": sb_err},
        "searxng": {"online": sx_healthy, "url": searxng_url, "error": sx_err},
        "novnc": {
            "online": vnc_ok,
            "url": f"{novnc_url}/vnc.html?autoconnect=true&path=websockify",
            "error": vnc_err,
        },
        "ollama": {"online": ol_ok, "url": ollama_url, "model_count": ol_count, "error": ol_err},
    }


def start_xalgv_ui_server(workspace_dir: Path, settings: dict[str, Any]) -> tuple[bool, str]:
    """Attempt to launch `python -m local_agent.ui` if an environment with its dependencies exists."""
    xalgv_root = find_xalgv_root(workspace_dir, settings)
    if not xalgv_root:
        return False, "XALGV directory not found."

    xalgv_url = str(settings.get("xalgv_url") or "http://127.0.0.1:7860").rstrip("/")
    ok, _, _, _ = _probe_http(f"{xalgv_url}/api/models", timeout=0.6)
    if ok:
        return True, "XALGV UI backend is already running."

    py_exe = find_xalgv_python(xalgv_root)
    if not py_exe:
        return (
            False,
            "XALGV Python dependencies (fastapi, uvicorn, pydantic) are not installed in the active Python environment. "
            "Run `py -3 -m venv .venv` and `pip install -r requirements.txt` inside XALGV, then run `python -m local_agent.ui`.",
        )

    parsed = urllib.parse.urlparse(xalgv_url)
    host = parsed.hostname or "127.0.0.1"
    port = str(parsed.port or 7860)

    kwargs: dict[str, Any] = {
        "cwd": str(xalgv_root),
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
        subprocess.Popen([py_exe, "-m", "local_agent.ui", "--host", host, "--port", port], **kwargs)
    except Exception as exc:
        return False, f"Failed to launch XALGV UI backend: {exc}"

    deadline = time.time() + 6.0
    while time.time() < deadline:
        ok, _, _, _ = _probe_http(f"{xalgv_url}/api/models", timeout=0.5)
        if ok:
            return True, f"XALGV backend started at {xalgv_url}"
        time.sleep(0.3)

    return False, f"XALGV process launched but did not respond at {xalgv_url} yet."


def fetch_xalgv_models(xalgv_url: str) -> dict[str, Any]:
    """Query XALGV's GET /api/models."""
    base = xalgv_url.rstrip("/")
    ok, _, raw, err = _probe_http(f"{base}/api/models", timeout=0.9)
    if not ok or not raw:
        return {"online": False, "models": [], "default_model": "", "suggested_model": "", "error": err}
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
        return {
            "online": True,
            "models": data.get("models") or [],
            "default_model": data.get("default_model") or "",
            "suggested_model": data.get("suggested_model") or "",
            "error": data.get("error") or "",
        }
    except Exception as exc:
        return {"online": False, "models": [], "default_model": "", "suggested_model": "", "error": str(exc)}


def _prepare_image_base64_for_xalgv(image_path: str) -> str | None:
    """Encode image as PNG/JPEG base64 <= 8 MiB matching XALGV/local_agent/ui.py validation."""
    p = Path(image_path)
    if not p.is_file():
        return None
    raw = p.read_bytes()
    is_png_or_jpg = raw.startswith(b"\x89PNG\r\n\x1a\n") or raw.startswith(b"\xff\xd8\xff")
    if is_png_or_jpg and len(raw) <= 7_900_000:
        return base64.b64encode(raw).decode("ascii")

    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGB")
            img.thumbnail((1920, 1920))
            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            out_bytes = buf.getvalue()
            if len(out_bytes) > 7_900_000:
                buf = io.BytesIO()
                img.convert("RGB").save(buf, format="JPEG", quality=85)
                out_bytes = buf.getvalue()
            return base64.b64encode(out_bytes).decode("ascii")
    except Exception:
        return None


def _stage_file_in_xalgv_workspace(xalgv_root: Path | None, file_rec: dict[str, Any]) -> str | None:
    """Copy non-image uploaded files into XALGV/workspace/uploads/ so XALGV tools can read them."""
    if not xalgv_root:
        return None
    src = Path(file_rec["storage_path"])
    if not src.is_file():
        return None
    dest_dir = xalgv_root / "workspace" / "uploads"
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file_rec["filename"]).name
    dest = dest_dir / safe_name
    try:
        shutil.copy2(src, dest)
        return f"uploads/{safe_name}"
    except Exception:
        return None


def build_xalgv_prompt(
    prompt: str,
    history: list[dict[str, Any]],
    enabled_connectors: list[str],
    attached_files: list[dict[str, Any]],
    xalgv_root: Path | None,
) -> str:
    """Build a bounded (<= 11,800 char) task prompt enriched with conversation history, files, and connectors."""
    parts: list[str] = []

    # Compact recent conversation context (last 4 turns) so XALGV retains chat continuity
    recent = [m for m in history[-6:] if m.get("role") in ("user", "assistant")]
    # Exclude the current trailing user message if already present at end
    if recent and recent[-1].get("role") == "user" and str(recent[-1].get("content") or "").strip() == prompt.strip():
        recent = recent[:-1]
    if recent:
        hist_lines = []
        for m in recent[-4:]:
            role = "User" if m["role"] == "user" else "Assistant"
            txt = " ".join(str(m.get("content") or "").split())[:350]
            if txt:
                hist_lines.append(f"{role}: {txt}")
        if hist_lines:
            parts.append("Conversation context:\n" + "\n".join(hist_lines))

    # Connector / tool preference hints aligned with XALGV's registered tools
    connector_hints: list[str] = []
    if "web_search" in enabled_connectors:
        connector_hints.append("Use web_search for live information with citations.")
    if "files_rag" in enabled_connectors:
        connector_hints.append("Use read_file / query_documents / ingest_document for file & document questions.")
    if "browser_agent" in enabled_connectors:
        connector_hints.append("Use browser_* tools (structure-first observe/click/screenshot) for websites.")
    if "sandbox_terminal" in enabled_connectors:
        connector_hints.append("Use sandbox shell/python/file tools inside /workspace as needed.")
    if "office_artifacts" in enabled_connectors:
        connector_hints.append("Use office_* or write_file tools to generate deliverables in /workspace.")
    if "translation" in enabled_connectors:
        connector_hints.append("Preserve all equations, numbers, units, and structure when translating.")
    if connector_hints:
        parts.append("Active UI connector preferences: " + " ".join(connector_hints))

    # Stage non-image files and include excerpt
    non_images = [f for f in attached_files if not f.get("is_image")]
    for f in non_images[:3]:
        staged_rel = _stage_file_in_xalgv_workspace(xalgv_root, f)
        excerpt = (f.get("extracted_text") or "").strip()[:1800]
        header = f"Attached file `{f['filename']}`"
        if staged_rel:
            header += f" (also placed in XALGV workspace at `/workspace/{staged_rel}`)"
        parts.append(f"{header}:\n{excerpt}" if excerpt else header)

    parts.append(prompt.strip())
    combined = "\n\n".join(p for p in parts if p)
    # XALGV RunRequest enforces max_length=12000
    if len(combined) > 11_800:
        combined = combined[:11_750] + "\n...[truncated]"
    return combined


def read_xalgv_runs(xalgv_root: Path | None, limit: int = 20) -> list[dict[str, Any]]:
    """Read recent runs and steps from XALGV/data/agent.db (read-only)."""
    if not xalgv_root:
        return []
    db_path = xalgv_root / "data" / "agent.db"
    if not db_path.is_file():
        return []
    try:
        uri = db_path.as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=1.0) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT run_id, goal, status, plan, summary, created_at, completed_at, metadata "
                "FROM runs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                step_rows = conn.execute(
                    "SELECT step_index, action_type, tool_name, observation, decision, result_output, "
                    "result_success, verification_status, verification_message, error, timestamp "
                    "FROM steps WHERE run_id = ? ORDER BY step_index ASC, id ASC",
                    (r["run_id"],),
                ).fetchall()
                out.append(
                    {
                        "run_id": r["run_id"],
                        "goal": r["goal"],
                        "status": r["status"],
                        "plan": json.loads(r["plan"] or "[]"),
                        "summary": r["summary"],
                        "created_at": r["created_at"],
                        "completed_at": r["completed_at"],
                        "metadata": json.loads(r["metadata"] or "{}"),
                        "steps": [dict(s) for s in step_rows],
                    }
                )
            return out
    except Exception:
        return []


def read_xalgv_skills(xalgv_root: Path | None) -> list[dict[str, Any]]:
    """Read saved procedural skills from XALGV/data/agent.db (read-only)."""
    if not xalgv_root:
        return []
    db_path = xalgv_root / "data" / "agent.db"
    if not db_path.is_file():
        return []
    try:
        uri = db_path.as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=1.0) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT skill_id, name, description, procedure, source_run_id, success_count, tags "
                "FROM skills ORDER BY success_count DESC, created_at DESC LIMIT 30"
            ).fetchall()
            out = []
            for r in rows:
                proc = r["procedure"] or "[]"
                out.append(
                    {
                        "id": f"xalgv-{r['skill_id']}",
                        "name": r["name"],
                        "description": r["description"] or f"Saved XALGV skill (used {r['success_count']}x)",
                        "prompt": f"Run saved XALGV skill '{r['name']}': {r['description']}",
                        "connectors": ["sandbox_terminal"],
                        "source": "XALGV",
                        "procedure": json.loads(proc) if isinstance(proc, str) else proc,
                    }
                )
            return out
    except Exception:
        return []


def list_xalgv_workspace_files(xalgv_root: Path | None, limit: int = 80) -> list[dict[str, Any]]:
    """List workspace outputs and artifacts inside XALGV/workspace/."""
    if not xalgv_root:
        return []
    ws = xalgv_root / "workspace"
    if not ws.is_dir():
        return []
    items: list[dict[str, Any]] = []
    try:
        all_files = [
            p
            for p in ws.rglob("*")
            if p.is_file() and ".xbrowser" not in p.parts and not p.name.startswith(".~lock.")
        ]
        all_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for p in all_files[:limit]:
            rel = p.relative_to(ws).as_posix()
            ext = p.suffix.lower()
            items.append(
                {
                    "name": p.name,
                    "path": rel,
                    "size_bytes": p.stat().st_size,
                    "updated_at": p.stat().st_mtime,
                    "is_image": ext in {".png", ".jpg", ".jpeg", ".webp", ".gif"},
                    "url": f"/api/xalgv/artifact?path={urllib.parse.quote(rel)}",
                    "source": "XALGV Workspace",
                }
            )
    except Exception:
        return []
    return items


def fetch_xalgv_artifact(xalgv_root: Path | None, xalgv_url: str, rel_path: str) -> tuple[bytes, str] | None:
    """Fetch an artifact via XALGV's /api/artifact or directly from XALGV/workspace/."""
    clean = rel_path.replace("\\", "/").lstrip("/")
    if clean.startswith("workspace/"):
        clean = clean[len("workspace/") :]

    # First check local XALGV/workspace/ cleanly (handles images AND .docx/.xlsx/.md/.json)
    if xalgv_root:
        ws = (xalgv_root / "workspace").resolve()
        try:
            target = (ws / clean).resolve()
            if target.is_relative_to(ws) and target.is_file() and ".xbrowser" not in target.parts:
                mime, _ = mimetypes.guess_type(str(target))
                return target.read_bytes(), mime or "application/octet-stream"
        except Exception:
            pass

    # Fallback: proxy XALGV's /api/artifact?path=... (which can also fetch from Docker sandbox)
    base = xalgv_url.rstrip("/")
    req = urllib.request.Request(f"{base}/api/artifact?path={urllib.parse.quote(rel_path)}")
    try:
        with _open_url(req, timeout=8) as resp:
            ctype = resp.headers.get("Content-Type") or "application/octet-stream"
            return resp.read(), ctype
    except Exception:
        return None


def execute_xalgv_run_streaming(
    xalgv_url: str,
    xalgv_root: Path | None,
    prompt: str,
    model_name: str,
    history: list[dict[str, Any]],
    enabled_connectors: list[str],
    attached_files: list[dict[str, Any]],
    cancel_event: Any,
    on_event: Callable[[str, Any], None],
) -> dict[str, Any]:
    """Execute POST /api/run on XALGV while tailing live steps from XALGV/data/agent.db."""
    base = xalgv_url.rstrip("/")

    # Handle image attachment (first image -> image_base64 as required by XALGV RunRequest)
    image_b64: str | None = None
    for f in attached_files:
        if f.get("is_image"):
            image_b64 = _prepare_image_base64_for_xalgv(f["storage_path"])
            if image_b64:
                break

    full_prompt = build_xalgv_prompt(prompt, history, enabled_connectors, attached_files, xalgv_root)
    payload: dict[str, Any] = {
        "prompt": full_prompt,
        "model": model_name or None,
        "image_base64": image_b64,
    }

    result_box: dict[str, Any] = {}
    err_box: dict[str, Any] = {}
    done_flag = concurrent.futures.Future()  # lightweight signal
    started_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 2))

    def _post_run() -> None:
        req = urllib.request.Request(
            f"{base}/api/run",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with _open_url(req, timeout=620) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                result_box["data"] = json.loads(raw)
        except urllib.error.HTTPError as exc:
            err_raw = exc.read().decode("utf-8", errors="replace")
            try:
                detail = json.loads(err_raw).get("detail") or err_raw
            except Exception:
                detail = err_raw
            err_box["error"] = f"XALGV HTTP {exc.code}: {detail}"
        except Exception as exc:
            err_box["error"] = f"XALGV request failed: {exc}"
        finally:
            if not done_flag.done():
                done_flag.set_result(True)

    import threading

    t = threading.Thread(target=_post_run, daemon=True)
    t.start()

    seen_step_ids: set[int] = set()
    db_path = (xalgv_root / "data" / "agent.db") if xalgv_root else None
    active_xalgv_run_id: str | None = None

    on_event(
        "connector_status",
        {"connector": "xalgv", "status": "running", "label": "Running XALGV Autonomous Agent…"},
    )

    ticks = 0
    while not done_flag.done():
        if cancel_event.is_set():
            break
        ticks += 1
        if ticks % 15 == 0:
            on_event("ping", {"ts": time.time()})
        # Poll XALGV/data/agent.db read-only for live step progress
        if db_path and db_path.is_file():
            try:
                uri = db_path.as_uri() + "?mode=ro"
                with sqlite3.connect(uri, uri=True, timeout=0.5) as conn:
                    conn.row_factory = sqlite3.Row
                    if not active_xalgv_run_id:
                        row = conn.execute(
                            "SELECT run_id, status FROM runs WHERE created_at >= ? ORDER BY created_at DESC LIMIT 1",
                            (started_iso,),
                        ).fetchone()
                        if row:
                            active_xalgv_run_id = row["run_id"]
                    if active_xalgv_run_id:
                        step_rows = conn.execute(
                            "SELECT id, step_index, action_type, tool_name, decision, observation, result_output, result_success, error "
                            "FROM steps WHERE run_id = ? ORDER BY step_index ASC, id ASC",
                            (active_xalgv_run_id,),
                        ).fetchall()
                        for sr in step_rows:
                            sid = int(sr["id"])
                            if sid in seen_step_ids:
                                continue
                            seen_step_ids.add(sid)
                            tool_lbl = sr["tool_name"] or sr["action_type"]
                            detail = sr["decision"] or sr["observation"] or sr["result_output"] or sr["error"] or ""
                            status = "failed" if sr["result_success"] == 0 else "done"
                            on_event("step", {"phase": f"XALGV · {tool_lbl}", "detail": detail[:240], "status": status, "ts": time.time()})
                            on_event(
                                "connector_status",
                                {"connector": "xalgv", "status": "running", "label": f"Step {sr['step_index']}: {tool_lbl}"},
                            )
            except Exception:
                pass
        time.sleep(0.6)

    if cancel_event.is_set():
        return {"cancelled": True}

    if "error" in err_box:
        raise RuntimeError(err_box["error"])

    return result_box.get("data") or {}
