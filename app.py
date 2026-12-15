"""Local Autonomous Computer-Using Agent — ChatGPT Clone HTTP & SSE Server."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import queue
import sys
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from backend.connectors import (
    classify_command_tier,
    detect_sandbox_command_in_prompt,
    execute_sandbox_command,
    extract_file_content,
    inspect_urls_for_browser_connector,
    run_files_rag,
    run_web_search,
)
from backend.db import Database
from backend.llm_client import preload_ollama_model, stream_chat_completion
from backend.model_discovery import discover_local_models, start_ollama_server
from backend.xalgv_bridge import (
    execute_xalgv_run_streaming,
    fetch_xalgv_artifact,
    fetch_xalgv_models,
    find_xalgv_root,
    get_xalgv_status,
    list_xalgv_workspace_files,
    read_xalgv_runs,
    read_xalgv_skills,
    start_xalgv_ui_server,
)


ROOT_DIR = Path(__file__).resolve().parent
STATIC_DIR = ROOT_DIR / "static"
DATA_DIR = ROOT_DIR / "data"
UPLOADS_DIR = DATA_DIR / "uploads"
ARTIFACTS_DIR = ROOT_DIR / "artifacts"
SANDBOX_DIR = ROOT_DIR / "sandbox_workspace"

for _d in (DATA_DIR, UPLOADS_DIR, ARTIFACTS_DIR, SANDBOX_DIR):
    _d.mkdir(parents=True, exist_ok=True)

DB = Database(DATA_DIR / "agent_ui.db")

# Active runs registry for kill-switch & permission approvals
ACTIVE_RUNS_LOCK = threading.Lock()
ACTIVE_RUNS: dict[str, dict[str, Any]] = {}


def _json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def _sse_line(event_name: str, data: Any) -> bytes:
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event_name}\ndata: {payload}\n\n".encode("utf-8")


def _parse_multipart_upload(content_type: str, body: bytes) -> tuple[str, str, bytes] | None:
    """Minimal stdlib multipart/form-data file parser (Python 3.14 compatible)."""
    m = re_boundary(content_type)
    if not m:
        return None
    boundary = m.encode("latin-1")
    parts = body.split(b"--" + boundary)
    for part in parts:
        if b"Content-Disposition:" not in part:
            continue
        header_end = part.find(b"\r\n\r\n")
        if header_end == -1:
            continue
        headers_raw = part[:header_end].decode("utf-8", errors="replace")
        file_bytes = part[header_end + 4 :]
        if file_bytes.endswith(b"\r\n"):
            file_bytes = file_bytes[:-2]
        filename = "uploaded_file"
        mime_type = "application/octet-stream"
        for line in headers_raw.splitlines():
            low = line.lower()
            if "filename=" in low:
                idx = line.find("filename=")
                val = line[idx + 9 :].strip().strip('"').strip("'")
                if ";" in val:
                    val = val.split(";")[0].strip().strip('"')
                if val:
                    filename = Path(val).name
            elif low.startswith("content-type:"):
                mime_type = line.split(":", 1)[1].strip()
        return filename, mime_type, file_bytes
    return None


def re_boundary(content_type: str) -> str | None:
    for segment in content_type.split(";"):
        seg = segment.strip()
        if seg.lower().startswith("boundary="):
            return seg.split("=", 1)[1].strip().strip('"')
    return None


def _auto_title(text: str) -> str:
    clean = " ".join(text.strip().split())
    if not clean:
        return "New chat"
    return clean[:44] + ("…" if len(clean) > 44 else "")


class ChatGPTCloneHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy static access logs; errors still print cleanly
        pass

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        raw = _json_bytes(data)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _serve_static(self, rel_path: str) -> None:
        if rel_path in ("", "/"):
            target = STATIC_DIR / "index.html"
        else:
            clean = urllib.parse.unquote(rel_path).lstrip("/")
            if clean.startswith("static/"):
                clean = clean[len("static/") :]
            target = (STATIC_DIR / clean).resolve()
            if not str(target).startswith(str(STATIC_DIR.resolve())):
                self._send_json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
                return

        if not target.exists() or not target.is_file():
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            return

        mime, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".js":
            mime = "application/javascript; charset=utf-8"
        elif target.suffix == ".css":
            mime = "text/css; charset=utf-8"
        elif target.suffix == ".html":
            mime = "text/html; charset=utf-8"
        raw = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(raw)

    # --- Routing ---
    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/" or path.startswith("/static/"):
            self._serve_static(path)
            return

        if path == "/api/health":
            settings = DB.get_settings()
            self._send_json(
                {
                    "ok": True,
                    "app": "Local Autonomous Computer-Using Agent UI",
                    "version": "1.0.0",
                    "workspace": str(ROOT_DIR),
                    "vram_budget_gb": settings.get("vram_budget_gb", 8.0),
                    "time": time.time(),
                }
            )
            return

        if path == "/api/settings":
            self._send_json(DB.get_settings())
            return

        if path == "/api/models":
            settings = DB.get_settings()
            result = discover_local_models(settings, ROOT_DIR)
            result["selected_model"] = settings.get("selected_model", "")
            result["selected_provider"] = settings.get("selected_provider", "")
            result["demo_mode"] = bool(settings.get("demo_mode", False))
            self._send_json(result)
            return

        if path == "/api/connectors":
            self._send_json({"connectors": DB.list_connectors()})
            return

        if path == "/api/chats":
            query = qs.get("q", [""])[0]
            self._send_json({"chats": DB.list_chats(query)})
            return

        if path.startswith("/api/chats/") and path.endswith("/export"):
            chat_id = path[len("/api/chats/") : -len("/export")].strip("/")
            fmt = qs.get("format", ["json"])[0]
            chat = DB.get_chat(chat_id)
            if not chat:
                self._send_json({"error": "Chat not found"}, HTTPStatus.NOT_FOUND)
                return
            if fmt == "md":
                lines = [f"# {chat['title']}\n", f"Model: `{chat.get('model') or 'N/A'}`\n\n"]
                for m in chat.get("messages", []):
                    role = "User" if m["role"] == "user" else "Assistant"
                    lines.append(f"## {role}\n\n{m['content']}\n\n")
                raw = "".join(lines).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/markdown; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="chat-{chat_id[:8]}.md"')
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            else:
                self._send_json(chat)
            return

        if path.startswith("/api/chats/"):
            chat_id = path[len("/api/chats/") :].strip("/")
            chat = DB.get_chat(chat_id)
            if not chat:
                self._send_json({"error": "Chat not found"}, HTTPStatus.NOT_FOUND)
                return
            self._send_json(chat)
            return

        if path == "/api/files":
            self._send_json({"files": DB.list_files()})
            return

        if path.startswith("/api/files/") and path.endswith("/raw"):
            file_id = path[len("/api/files/") : -len("/raw")].strip("/")
            files = DB.get_files_by_ids([file_id])
            if not files:
                self._send_json({"error": "File not found"}, HTTPStatus.NOT_FOUND)
                return
            f = files[0]
            fp = Path(f["storage_path"])
            if not fp.exists():
                self._send_json({"error": "File missing on disk"}, HTTPStatus.NOT_FOUND)
                return
            raw = fp.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f["mime_type"] or "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if path == "/api/runs":
            chat_id = qs.get("chat_id", [None])[0]
            self._send_json({"runs": DB.list_runs(chat_id)})
            return

        if path == "/api/skills":
            settings = DB.get_settings()
            x_root = find_xalgv_root(ROOT_DIR, settings)
            combined = DB.list_skills() + read_xalgv_skills(x_root)
            self._send_json({"skills": combined})
            return

        if path == "/api/xalgv/status":
            settings = DB.get_settings()
            self._send_json(get_xalgv_status(ROOT_DIR, settings))
            return

        if path == "/api/xalgv/runs":
            settings = DB.get_settings()
            x_root = find_xalgv_root(ROOT_DIR, settings)
            self._send_json({"runs": read_xalgv_runs(x_root)})
            return

        if path == "/api/xalgv/workspace":
            settings = DB.get_settings()
            x_root = find_xalgv_root(ROOT_DIR, settings)
            self._send_json({"files": list_xalgv_workspace_files(x_root)})
            return

        if path == "/api/xalgv/artifact":
            rel = qs.get("path", [""])[0]
            if not rel:
                self._send_json({"error": "path query parameter is required"}, HTTPStatus.BAD_REQUEST)
                return
            settings = DB.get_settings()
            x_root = find_xalgv_root(ROOT_DIR, settings)
            x_url = str(settings.get("xalgv_url") or "http://127.0.0.1:7860")
            fetched = fetch_xalgv_artifact(x_root, x_url, rel)
            if not fetched:
                self._send_json({"error": "Artifact not found"}, HTTPStatus.NOT_FOUND)
                return
            raw, ctype = fetched
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if path == "/api/artifacts":
            items = []
            for p in sorted(ARTIFACTS_DIR.glob("*"), key=lambda x: x.stat().st_mtime, reverse=True):
                if p.is_file():
                    items.append(
                        {
                            "name": p.name,
                            "size_bytes": p.stat().st_size,
                            "updated_at": p.stat().st_mtime,
                            "url": f"/api/artifacts/{urllib.parse.quote(p.name)}",
                        }
                    )
            self._send_json({"artifacts": items})
            return

        if path.startswith("/api/artifacts/"):
            name = urllib.parse.unquote(path[len("/api/artifacts/") :]).strip("/")
            target = (ARTIFACTS_DIR / name).resolve()
            if not str(target).startswith(str(ARTIFACTS_DIR.resolve())) or not target.is_file():
                self._send_json({"error": "Artifact not found"}, HTTPStatus.NOT_FOUND)
                return
            raw = target.read_bytes()
            mime, _ = mimetypes.guess_type(str(target))
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/providers/ollama/start":
            settings = DB.get_settings()
            ok, msg = start_ollama_server(str(settings.get("ollama_url") or "http://127.0.0.1:11434"))
            result = discover_local_models(settings, ROOT_DIR)
            result["ok"] = ok
            result["message"] = msg
            self._send_json(result)
            return

        if path == "/api/xalgv/start":
            settings = DB.get_settings()
            ok, msg = start_xalgv_ui_server(ROOT_DIR, settings)
            status_payload = get_xalgv_status(ROOT_DIR, settings)
            status_payload["ok"] = ok
            status_payload["message"] = msg
            self._send_json(status_payload)
            return

        if path == "/api/models/load":
            body = self._read_json_body()
            model_name = str(body.get("model") or "")
            provider = str(body.get("provider") or "ollama")
            if not model_name:
                self._send_json({"error": "model is required"}, HTTPStatus.BAD_REQUEST)
                return
            DB.update_settings({"selected_model": model_name, "selected_provider": provider})
            if provider == "ollama" and body.get("warmup"):
                settings = DB.get_settings()
                ok, msg = preload_ollama_model(settings["ollama_url"], model_name)
                self._send_json({"ok": ok, "message": msg, "selected_model": model_name, "selected_provider": provider})
                return
            self._send_json({"ok": True, "selected_model": model_name, "selected_provider": provider})
            return

        if path == "/api/chats":
            body = self._read_json_body()
            settings = DB.get_settings()
            chat = DB.create_chat(
                title=str(body.get("title") or "New chat"),
                model=str(body.get("model") or settings.get("selected_model") or ""),
                provider=str(body.get("provider") or settings.get("selected_provider") or ""),
                connectors=body.get("connectors") if isinstance(body.get("connectors"), list) else [],
            )
            self._send_json(chat, HTTPStatus.CREATED)
            return

        if path == "/api/files/upload":
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > 25 * 1024 * 1024:
                self._send_json({"error": "File empty or exceeds 25 MB limit"}, HTTPStatus.BAD_REQUEST)
                return
            raw_body = self.rfile.read(length)
            ctype = self.headers.get("Content-Type") or ""
            if "multipart/form-data" in ctype:
                parsed_file = _parse_multipart_upload(ctype, raw_body)
                if not parsed_file:
                    self._send_json({"error": "Invalid multipart upload"}, HTTPStatus.BAD_REQUEST)
                    return
                filename, mime_type, file_bytes = parsed_file
            else:
                try:
                    payload = json.loads(raw_body.decode("utf-8"))
                    import base64

                    filename = Path(str(payload.get("filename") or "upload.txt")).name
                    mime_type = str(payload.get("mime_type") or "text/plain")
                    if "content_base64" in payload:
                        file_bytes = base64.b64decode(payload["content_base64"])
                    else:
                        file_bytes = str(payload.get("content") or "").encode("utf-8")
                except Exception as exc:
                    self._send_json({"error": f"Upload error: {exc}"}, HTTPStatus.BAD_REQUEST)
                    return

            file_id = str(uuid.uuid4())
            safe_name = f"{file_id[:8]}_{filename}"
            dest = UPLOADS_DIR / safe_name
            dest.write_bytes(file_bytes)
            guessed_mime, _ = mimetypes.guess_type(filename)
            if mime_type == "application/octet-stream" and guessed_mime:
                mime_type = guessed_mime
            extracted_text, is_image = extract_file_content(dest, mime_type)
            rec = DB.save_file_record(
                file_id=file_id,
                filename=filename,
                mime_type=mime_type,
                size_bytes=len(file_bytes),
                storage_path=str(dest),
                extracted_text=extracted_text,
                is_image=is_image,
            )
            self._send_json(rec, HTTPStatus.CREATED)
            return

        if path == "/api/skills":
            body = self._read_json_body()
            name = str(body.get("name") or "").strip()
            prompt = str(body.get("prompt") or "").strip()
            if not name or not prompt:
                self._send_json({"error": "name and prompt are required"}, HTTPStatus.BAD_REQUEST)
                return
            skill = DB.create_skill(
                name=name,
                description=str(body.get("description") or ""),
                prompt=prompt,
                connectors=body.get("connectors") if isinstance(body.get("connectors"), list) else [],
            )
            self._send_json(skill, HTTPStatus.CREATED)
            return

        if path.startswith("/api/runs/") and path.endswith("/stop"):
            run_id = path[len("/api/runs/") : -len("/stop")].strip("/")
            with ACTIVE_RUNS_LOCK:
                run = ACTIVE_RUNS.get(run_id)
                if run:
                    run["cancel_event"].set()
                    if run.get("approval_event"):
                        run["approval_decision"] = "denied"
                        run["approval_event"].set()
            self._send_json({"ok": True, "run_id": run_id})
            return

        if path.startswith("/api/runs/") and path.endswith("/approve"):
            run_id = path[len("/api/runs/") : -len("/approve")].strip("/")
            body = self._read_json_body()
            decision = "approved" if body.get("approved") else "denied"
            with ACTIVE_RUNS_LOCK:
                run = ACTIVE_RUNS.get(run_id)
                if not run:
                    self._send_json({"error": "Run is no longer active"}, HTTPStatus.NOT_FOUND)
                    return
                run["approval_decision"] = decision
                if run.get("approval_event"):
                    run["approval_event"].set()
            self._send_json({"ok": True, "decision": decision})
            return

        if path == "/api/chat/stream":
            self._handle_chat_stream()
            return

        self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def do_PATCH(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()

        if path == "/api/settings":
            updated = DB.update_settings(body)
            self._send_json(updated)
            return

        if path.startswith("/api/connectors/"):
            cid = path[len("/api/connectors/") :].strip("/")
            updated = DB.update_connector(cid, body)
            if not updated:
                self._send_json({"error": "Connector not found"}, HTTPStatus.NOT_FOUND)
                return
            self._send_json(updated)
            return

        if path.startswith("/api/chats/"):
            chat_id = path[len("/api/chats/") :].strip("/")
            updated = DB.update_chat(chat_id, body)
            if not updated:
                self._send_json({"error": "Chat not found"}, HTTPStatus.NOT_FOUND)
                return
            self._send_json(updated)
            return

        self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path.startswith("/api/chats/"):
            chat_id = path[len("/api/chats/") :].strip("/")
            ok = DB.delete_chat(chat_id)
            if not ok:
                self._send_json({"error": "Chat not found"}, HTTPStatus.NOT_FOUND)
                return
            self._send_json({"ok": True})
            return

        if path.startswith("/api/files/"):
            file_id = path[len("/api/files/") :].strip("/")
            rec = DB.delete_file(file_id)
            if not rec:
                self._send_json({"error": "File not found"}, HTTPStatus.NOT_FOUND)
                return
            try:
                Path(rec["storage_path"]).unlink(missing_ok=True)
            except Exception:
                pass
            self._send_json({"ok": True})
            return

        self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    # --- Streaming Chat & Agent Control Loop ---
    def _handle_chat_stream(self) -> None:
        body = self._read_json_body()
        prompt = str(body.get("prompt") or "").strip()
        chat_id = str(body.get("chat_id") or "").strip()
        temporary = bool(body.get("temporary", False))
        file_ids = body.get("file_ids") if isinstance(body.get("file_ids"), list) else []
        req_connectors = body.get("connectors") if isinstance(body.get("connectors"), list) else None
        regenerate_from_id = str(body.get("regenerate_from_id") or "").strip()
        edit_message_id = str(body.get("edit_message_id") or "").strip()

        settings = DB.get_settings()
        exec_mode = str(body.get("execution_mode") or settings.get("execution_mode") or "auto").strip().lower()
        xalgv_url = str(settings.get("xalgv_url") or "http://127.0.0.1:7860").strip()
        xalgv_root = find_xalgv_root(ROOT_DIR, settings)
        model_name = str(body.get("model") or settings.get("selected_model") or "").strip()
        provider = str(body.get("provider") or settings.get("selected_provider") or "").strip()
        endpoint = str(body.get("endpoint") or "").strip()

        if not prompt and not regenerate_from_id:
            self._send_json({"error": "prompt is required"}, HTTPStatus.BAD_REQUEST)
            return

        xalgv_probe = fetch_xalgv_models(xalgv_url) if exec_mode in ("auto", "xalgv") and provider != "demo" else {"online": False}
        use_xalgv = provider != "demo" and (
            exec_mode == "xalgv" or (exec_mode == "auto" and bool(xalgv_probe.get("online")))
        )

        if exec_mode == "xalgv" and not xalgv_probe.get("online"):
            self._send_json(
                {
                    "error": (
                        f"XALGV backend at {xalgv_url} is offline. "
                        "Start it with `python -m local_agent.ui` inside XALGV/ or switch Execution Mode to Auto / Direct Local LLM."
                    )
                },
                HTTPStatus.BAD_GATEWAY,
            )
            return

        if use_xalgv and (not model_name or not provider):
            model_name = str(xalgv_probe.get("suggested_model") or xalgv_probe.get("default_model") or "qwen3.5:9b")
            provider = "xalgv"

        # Resolve model & endpoint dynamically if omitted
        if not model_name or not provider:
            if settings.get("demo_mode"):
                model_name = "local-ui-preview"
                provider = "demo"
            else:
                disc = discover_local_models(settings, ROOT_DIR)
                runnable = [m for m in disc["models"] if m["runnable"]]
                if runnable:
                    model_name = runnable[0]["name"]
                    provider = runnable[0]["provider"]
                    endpoint = runnable[0]["endpoint"]
        elif provider not in ("demo", "xalgv") and not endpoint:
            endpoint_map = {
                "ollama": settings.get("ollama_url", "http://127.0.0.1:11434"),
                "llamacpp": settings.get("llamacpp_url", "http://127.0.0.1:8081"),
                "lmstudio": settings.get("lmstudio_url", "http://127.0.0.1:1234"),
                "vllm": settings.get("vllm_url", "http://127.0.0.1:8000"),
            }
            endpoint = str(endpoint_map.get(provider, ""))

        if not model_name or not provider:
            self._send_json(
                {
                    "error": (
                        "No active local LLM model selected or running. "
                        "Start Ollama (`ollama serve`) or the XALGV backend, or toggle Preview Mode in the Model Selector."
                    )
                },
                HTTPStatus.BAD_REQUEST,
            )
            return

        all_connectors = {c["id"]: c for c in DB.list_connectors()}
        enabled_connectors = (
            [c for c in req_connectors if c in all_connectors]
            if req_connectors is not None
            else [cid for cid, c in all_connectors.items() if c["enabled"]]
        )

        attached_files = DB.get_files_by_ids(file_ids)
        attachment_meta = [
            {
                "id": f["id"],
                "filename": f["filename"],
                "mime_type": f["mime_type"],
                "size_bytes": f["size_bytes"],
                "is_image": f["is_image"],
            }
            for f in attached_files
        ]

        # Prepare or load chat
        chat: dict[str, Any]
        if temporary:
            chat = {"id": f"temp-{uuid.uuid4().hex[:8]}", "title": "Temporary chat", "messages": body.get("history") or []}
        else:
            if not chat_id:
                chat = DB.create_chat(
                    title=_auto_title(prompt),
                    model=model_name,
                    provider=provider,
                    connectors=enabled_connectors,
                )
                chat_id = chat["id"]
            else:
                existing = DB.get_chat(chat_id)
                if not existing:
                    chat = DB.create_chat(
                        title=_auto_title(prompt),
                        model=model_name,
                        provider=provider,
                        connectors=enabled_connectors,
                    )
                    chat_id = chat["id"]
                else:
                    chat = existing
                    DB.update_chat(chat_id, {"model": model_name, "provider": provider, "connectors": enabled_connectors})

            if edit_message_id:
                DB.delete_messages_after(chat_id, edit_message_id)
                chat = DB.get_chat(chat_id) or chat

            if regenerate_from_id:
                DB.delete_messages_after(chat_id, regenerate_from_id)
                chat = DB.get_chat(chat_id) or chat
                # Recover last user prompt
                for m in reversed(chat.get("messages", [])):
                    if m["role"] == "user":
                        prompt = m["content"]
                        break
            else:
                if len(chat.get("messages", [])) == 0 and chat.get("title") == "New chat":
                    DB.update_chat(chat_id, {"title": _auto_title(prompt)})
                DB.add_message(
                    chat_id=chat_id,
                    role="user",
                    content=prompt,
                    attachments=attachment_meta,
                )
                chat = DB.get_chat(chat_id) or chat

        run_id = f"run-{uuid.uuid4().hex[:10]}"
        cancel_event = threading.Event()
        approval_event = threading.Event()
        run_state = {
            "id": run_id,
            "chat_id": chat_id,
            "cancel_event": cancel_event,
            "approval_event": approval_event,
            "approval_decision": None,
        }
        with ACTIVE_RUNS_LOCK:
            ACTIVE_RUNS[run_id] = run_state

        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        ev_queue: queue.Queue[tuple[str, Any] | None] = queue.Queue()

        def emit(event_name: str, payload: Any) -> None:
            ev_queue.put((event_name, payload))

        def worker() -> None:
            steps: list[dict[str, Any]] = []
            tool_events: list[dict[str, Any]] = []
            citations: list[dict[str, Any]] = []
            context_blocks: list[str] = []
            image_paths: list[str] = []

            def push_step(phase: str, detail: str, status: str = "done") -> None:
                step = {"phase": phase, "detail": detail, "status": status, "ts": time.time()}
                steps.append(step)
                emit("step", step)
                if not temporary:
                    DB.upsert_run(run_id, chat_id, "running", model_name, steps)

            try:
                emit(
                    "meta",
                    {
                        "run_id": run_id,
                        "chat_id": chat_id,
                        "model": model_name,
                        "provider": "xalgv" if use_xalgv else provider,
                        "temporary": temporary,
                        "backend": "xalgv" if use_xalgv else "direct",
                    },
                )
                push_step(
                    "Observe",
                    f"Backend={'XALGV (' + xalgv_url + ')' if use_xalgv else provider} | Model={model_name} | Connectors={', '.join(enabled_connectors) or 'none'}",
                )

                if use_xalgv:
                    def on_xalgv_event(ev_name: str, ev_payload: Any) -> None:
                        if ev_name == "step":
                            steps.append(ev_payload)
                            emit("step", ev_payload)
                            if not temporary:
                                DB.upsert_run(run_id, chat_id, "running", model_name, steps)
                        else:
                            emit(ev_name, ev_payload)

                    x_res = execute_xalgv_run_streaming(
                        xalgv_url=xalgv_url,
                        xalgv_root=xalgv_root,
                        prompt=prompt,
                        model_name=model_name,
                        history=chat.get("messages") or [],
                        enabled_connectors=enabled_connectors,
                        attached_files=attached_files,
                        cancel_event=cancel_event,
                        on_event=on_xalgv_event,
                    )

                    if x_res.get("cancelled") or cancel_event.is_set():
                        status = "cancelled"
                        final_content = "Run cancelled by user."
                        final_thinking = ""
                        x_meta: dict[str, Any] = {"run_id": run_id, "status": status, "backend": "xalgv"}
                    else:
                        x_status = str(x_res.get("status") or "completed")
                        x_verif = str(x_res.get("task_verification") or "not_evaluated")
                        x_plan = x_res.get("plan") or []
                        x_steps = x_res.get("steps") or []
                        x_artifacts = x_res.get("artifacts") or []
                        x_run_id = str(x_res.get("run_id") or "")
                        x_model = str(x_res.get("model") or model_name)

                        if x_plan:
                            final_thinking = "Plan:\n" + "\n".join(f"- {p}" for p in x_plan)
                            emit("thinking_delta", {"delta": final_thinking})
                        else:
                            final_thinking = ""

                        # Merge XALGV tool steps cleanly into tool_events & steps
                        for xs in x_steps:
                            t_name = str(xs.get("tool") or xs.get("type") or "step")
                            ok_step = xs.get("success") is not False
                            out_txt = str(xs.get("output") or xs.get("error") or "")
                            tool_events.append(
                                {
                                    "connector": "xalgv",
                                    "label": f"{t_name}" + (" (failed)" if not ok_step else ""),
                                    "status": "done" if ok_step else "failed",
                                    "output": out_txt[:1000],
                                }
                            )
                            steps.append(
                                {
                                    "phase": f"XALGV Step {xs.get('index', '')}: {t_name}",
                                    "detail": (out_txt or t_name)[:240],
                                    "status": "done" if ok_step else "failed",
                                    "ts": time.time(),
                                }
                            )

                        summary_text = str(x_res.get("summary") or "").strip() or "XALGV run completed."
                        artifact_links: list[dict[str, str]] = []
                        image_md_blocks: list[str] = []
                        for art_path in x_artifacts:
                            art_url = f"/api/xalgv/artifact?path={urllib.parse.quote(art_path)}"
                            ext = Path(art_path).suffix.lower()
                            is_img = ext in {".png", ".jpg", ".jpeg", ".webp"}
                            artifact_links.append({"path": art_path, "url": art_url, "is_image": str(is_img).lower()})
                            citations.append(
                                {
                                    "title": Path(art_path).name or art_path,
                                    "url": art_url,
                                    "snippet": f"XALGV artifact ({art_path})",
                                    "source": "XALGV Artifact",
                                }
                            )
                            if is_img:
                                image_md_blocks.append(f"![{Path(art_path).name}]({art_url})")

                        final_content = summary_text
                        if image_md_blocks:
                            final_content += "\n\n" + "\n\n".join(image_md_blocks)

                        emit("connector_status", {"connector": "xalgv", "status": "done", "label": f"XALGV {x_status} ({len(x_steps)} steps)"})
                        emit("content_delta", {"delta": final_content})

                        status = x_status
                        x_meta = {
                            "run_id": run_id,
                            "backend": "xalgv",
                            "xalgv_run_id": x_run_id,
                            "task_verification": x_verif,
                            "plan": x_plan,
                            "artifacts": artifact_links,
                            "status": x_status,
                            "connectors": enabled_connectors,
                        }
                        used_model = x_model

                    if x_res.get("cancelled") or cancel_event.is_set():
                        used_model = model_name

                    push_step("Verify & Save", f"XALGV {status}", "done")
                    saved_msg = None
                    if not temporary:
                        saved_msg = DB.add_message(
                            chat_id=chat_id,
                            role="assistant",
                            content=final_content,
                            thinking=final_thinking,
                            model=used_model,
                            provider="xalgv",
                            tool_events=tool_events,
                            citations=citations,
                            metadata=x_meta,
                        )
                        DB.upsert_run(run_id, chat_id, status, used_model, steps, None)

                    emit(
                        "done",
                        {
                            "run_id": run_id,
                            "chat_id": chat_id,
                            "status": status,
                            "message": saved_msg,
                            "citations": citations,
                            "tool_events": tool_events,
                            "steps": steps,
                            "metadata": x_meta,
                        },
                    )
                    return

                # 1. Images attached (for Vision models or automatic attachment)
                for f in attached_files:
                    if f["is_image"]:
                        image_paths.append(f["storage_path"])
                    elif "files_rag" not in enabled_connectors:
                        excerpt = (f.get("extracted_text") or "")[:4000]
                        if excerpt:
                            context_blocks.append(f"### Attached File: {f['filename']}\n{excerpt}")
                            citations.append(
                                {"title": f["filename"], "url": "", "snippet": excerpt[:300], "source": "Attachment"}
                            )

                # 2. Files & RAG Connector
                if "files_rag" in enabled_connectors and not cancel_event.is_set():
                    emit("connector_status", {"connector": "files_rag", "status": "running", "label": "Searching files & documents..."})
                    all_files = DB.list_files()
                    hits = run_files_rag(prompt, attached_files, all_files, ROOT_DIR, top_k=5)
                    if hits:
                        chunks_txt = "\n\n".join(f"[{h['title']}]\n{h['snippet']}" for h in hits)
                        context_blocks.append(f"### Retrieved Local Document Excerpts\n{chunks_txt}")
                        citations.extend(hits)
                    tool_events.append({"connector": "files_rag", "label": f"Checked local documents ({len(hits)} matches)"})
                    emit("connector_status", {"connector": "files_rag", "status": "done", "label": f"Read {len(hits)} document excerpt(s)"})
                    push_step("Retrieve (Files/RAG)", f"Found {len(hits)} matching chunk(s)")

                # 3. Web Search Connector
                if "web_search" in enabled_connectors and not cancel_event.is_set():
                    emit("connector_status", {"connector": "web_search", "status": "running", "label": "Searching the web..."})
                    ws = run_web_search(prompt, settings, max_results=5)
                    res_list = ws.get("results") or []
                    if res_list:
                        ws_txt = "\n\n".join(
                            f"[{idx}] {r['title']}\nURL: {r['url']}\nSnippet: {r['snippet']}"
                            for idx, r in enumerate(res_list, 1)
                        )
                        context_blocks.append(f"### Live Web Search Results ({ws.get('engine')})\n{ws_txt}")
                        citations.extend(res_list)
                        label = f"Searched {ws.get('engine')} ({len(res_list)} sources)"
                    else:
                        note = ws.get("error") or "No live results returned"
                        context_blocks.append(f"### Web Search Note\nSearch attempted via {ws.get('engine')}: {note}")
                        label = f"Web search ({note[:60]})"
                    tool_events.append({"connector": "web_search", "label": label})
                    emit("connector_status", {"connector": "web_search", "status": "done", "label": label})
                    push_step("Act (Web Search)", label)

                # 4. Browser Automation Connector
                if "browser_agent" in enabled_connectors and not cancel_event.is_set():
                    emit("connector_status", {"connector": "browser_agent", "status": "running", "label": "Inspecting web page DOM..."})
                    br = inspect_urls_for_browser_connector(prompt, settings)
                    pages = br.get("pages") or []
                    if pages:
                        for pg in pages:
                            if pg.get("human_handoff_required"):
                                push_step("Safety Gate", f"CAPTCHA/Login detected on {pg['url']} — handing back to human", "blocked")
                            context_blocks.append(f"### Browser DOM Extract: {pg['title']} ({pg['url']})\n{pg['snippet']}")
                            citations.append(pg)
                        label = f"Extracted DOM from {len(pages)} URL(s)"
                    else:
                        label = "Browser ready (provide a URL to inspect)"
                    tool_events.append({"connector": "browser_agent", "label": label})
                    emit("connector_status", {"connector": "browser_agent", "status": "done", "label": label})
                    push_step("Act (Browser)", label)

                # 5. Sandbox Terminal Connector (with Section 11 Permission Gate)
                if "sandbox_terminal" in enabled_connectors and not cancel_event.is_set():
                    cmd = detect_sandbox_command_in_prompt(prompt)
                    if cmd:
                        tier = classify_command_tier(cmd)
                        perm_mode = str(settings.get("permission_mode") or "ask_sensitive")
                        needs_approval = perm_mode == "ask_all" or (perm_mode == "ask_sensitive" and tier != "read-only")
                        approved = True
                        if needs_approval:
                            push_step("Permission Check", f"Awaiting approval for {tier} command: {cmd}", "pending")
                            approval_payload = {
                                "run_id": run_id,
                                "command": cmd,
                                "tier": tier,
                                "target": str(settings.get("sandbox_url") or SANDBOX_DIR),
                            }
                            if not temporary:
                                DB.upsert_run(run_id, chat_id, "awaiting_approval", model_name, steps, approval_payload)
                            emit("approval_request", approval_payload)
                            approval_event.wait(timeout=120)
                            approved = run_state.get("approval_decision") == "approved"

                        if cancel_event.is_set():
                            approved = False

                        if approved:
                            emit("connector_status", {"connector": "sandbox_terminal", "status": "running", "label": f"Running `{cmd[:40]}`..."})
                            res = execute_sandbox_command(cmd, ROOT_DIR, settings)
                            out_txt = (
                                f"Command: `{cmd}`\nTarget: {res['target']}\nExit code: {res['exit_code']}\n"
                                f"STDOUT:\n{res['stdout']}\nSTDERR:\n{res['stderr']}"
                            )
                            context_blocks.append(f"### Sandbox Command Execution\n{out_txt}")
                            label = f"Executed `{cmd[:36]}` (exit {res['exit_code']})"
                            tool_events.append({"connector": "sandbox_terminal", "label": label, "output": out_txt})
                            emit("connector_status", {"connector": "sandbox_terminal", "status": "done", "label": label})
                            push_step("Verify (Sandbox)", label)
                        else:
                            label = f"Command denied or cancelled: `{cmd[:36]}`"
                            context_blocks.append(f"### Sandbox Permission Denied\nThe user denied execution of `{cmd}`.")
                            tool_events.append({"connector": "sandbox_terminal", "label": label})
                            emit("connector_status", {"connector": "sandbox_terminal", "status": "done", "label": label})
                            push_step("Permission Denied", label, "blocked")

                # 6. Extra connector system instructions
                extra_instructions: list[str] = []
                if "translation" in enabled_connectors:
                    extra_instructions.append(
                        "TRANSLATION CONNECTOR ACTIVE: Preserve all equations, LaTeX math, numbers, units, headings, "
                        "and table structure verbatim while translating prose clearly, and append a brief simplified summary."
                    )
                if "office_artifacts" in enabled_connectors:
                    extra_instructions.append(
                        "CREATE DOCUMENT / CANVAS CONNECTOR ACTIVE: Format structured deliverables cleanly with clear sections, "
                        "tables, or ready-to-save code blocks."
                    )
                if "vision" in enabled_connectors and image_paths:
                    extra_instructions.append(
                        "VISION CONNECTOR ACTIVE: Inspect the attached image(s) carefully and describe only directly observed details."
                    )
                if "mcp_tools" in enabled_connectors:
                    extra_instructions.append(
                        "MCP CONNECTORS ENABLED: Report tool requirements clearly using structured JSON parameters when proposing MCP actions."
                    )

                system_parts = [str(settings.get("system_prompt") or "").strip()]
                if extra_instructions:
                    system_parts.append("\n".join(extra_instructions))
                if context_blocks:
                    system_parts.append(
                        "Below is retrieved context from active connectors for this turn. "
                        "Cite sources naturally (e.g. [Source Title](url) or filename) and state explicitly if something is not found.\n\n"
                        + "\n\n---\n\n".join(context_blocks)
                    )

                llm_messages: list[dict[str, str]] = [
                    {"role": "system", "content": "\n\n".join(p for p in system_parts if p)}
                ]
                history = chat.get("messages") or []
                for m in history[-16:]:
                    if m.get("role") in ("user", "assistant"):
                        llm_messages.append({"role": m["role"], "content": str(m.get("content") or "")})

                push_step("Decide & Generate", f"Streaming from {model_name} ({provider})", "running")

                def on_llm_event(ev: dict[str, Any]) -> None:
                    if ev["type"] == "thinking_delta":
                        emit("thinking_delta", {"delta": ev["delta"]})
                    elif ev["type"] == "content_delta":
                        emit("content_delta", {"delta": ev["delta"]})

                final_content, final_thinking = stream_chat_completion(
                    provider=provider,
                    endpoint=endpoint,
                    model_name=model_name,
                    messages=llm_messages,
                    settings=settings,
                    image_paths=image_paths,
                    cancel_event=cancel_event,
                    on_event=on_llm_event,
                    connector_context={
                        "enabled_connectors": enabled_connectors,
                        "citations": citations,
                    },
                )

                status = "cancelled" if cancel_event.is_set() else "completed"
                push_step("Verify & Save", f"Run {status} ({len(final_content)} chars)", "done")

                saved_msg = None
                if not temporary:
                    saved_msg = DB.add_message(
                        chat_id=chat_id,
                        role="assistant",
                        content=final_content,
                        thinking=final_thinking,
                        model=model_name,
                        provider=provider,
                        tool_events=tool_events,
                        citations=citations,
                        metadata={"run_id": run_id, "status": status, "connectors": enabled_connectors},
                    )
                    DB.upsert_run(run_id, chat_id, status, model_name, steps, None)

                emit(
                    "done",
                    {
                        "run_id": run_id,
                        "chat_id": chat_id,
                        "status": status,
                        "message": saved_msg,
                        "citations": citations,
                        "tool_events": tool_events,
                        "steps": steps,
                    },
                )
            except Exception as exc:
                push_step("Error", str(exc), "failed")
                if not temporary:
                    DB.upsert_run(run_id, chat_id, "error", model_name, steps, None)
                emit("error", {"message": str(exc), "run_id": run_id})
            finally:
                with ACTIVE_RUNS_LOCK:
                    ACTIVE_RUNS.pop(run_id, None)
                ev_queue.put(None)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()

        try:
            while True:
                item = ev_queue.get()
                if item is None:
                    break
                ev_name, payload = item
                self.wfile.write(_sse_line(ev_name, payload))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            cancel_event.set()


def run_server(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False) -> None:
    server = ThreadingHTTPServer((host, port), ChatGPTCloneHandler)
    url = f"http://{host}:{port}"
    print(f"ChatGPT Clone UI running at {url}")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...")
        server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Local Autonomous Agent — ChatGPT Clone UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    parser.add_argument("--open", action="store_true", help="Open browser automatically")
    args = parser.parse_args()
    run_server(host=args.host, port=args.port, open_browser=args.open)
