"""Flask JSON & SSE API routes for XALGV."""

from __future__ import annotations

import json
import time

from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context

from web.services import OllamaUnavailableError

api_bp = Blueprint("api", __name__, url_prefix="/api")


def _services():
    return current_app.extensions["xalgv"]


@api_bp.get("/health")
def get_health():
    return jsonify(_services()["specialists"].health())


# ── Models ───────────────────────────────────────────────────────────────

@api_bp.get("/models")
def get_models():
    return jsonify(_services()["ollama"].get_models_state())


@api_bp.route("/models/refresh", methods=["GET", "POST"])
def refresh_models():
    return jsonify(_services()["ollama"].get_models_state())


@api_bp.post("/models/select")
def select_model():
    data = request.get_json(silent=True) or {}
    model = data.get("model")
    if not isinstance(model, str) or not model.strip():
        return jsonify({"error": "Provide a valid model name."}), 400
    try:
        state = _services()["ollama"].select_model(model)
        return jsonify(state)
    except OllamaUnavailableError as exc:
        return jsonify({"error": str(exc)}), 503
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


# ── Conversations ────────────────────────────────────────────────────────

@api_bp.get("/conversations")
def list_conversations():
    query = request.args.get("q", "")
    svcs = _services()
    cfg = svcs["config_factory"]()
    cfg.ensure_dirs()
    convs = svcs["runs"]._conversations(cfg).list_conversations(query=query)
    return jsonify({"conversations": convs})


@api_bp.post("/conversations")
def create_conversation():
    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "New chat")
    specialist = str(data.get("specialist") or "general")
    model = data.get("model")
    svcs = _services()
    cfg = svcs["config_factory"]()
    cfg.ensure_dirs()
    conv = svcs["runs"]._conversations(cfg).create_conversation(
        title=title,
        specialist=specialist,
        model=model if isinstance(model, str) and model.strip() else None,
    )
    return jsonify({"conversation": conv}), 201


@api_bp.get("/conversations/<conv_id>")
def get_conversation(conv_id: str):
    svcs = _services()
    cfg = svcs["config_factory"]()
    from local_agent.memory.store import MemoryStore

    conv = svcs["runs"]._conversations(cfg).get_conversation(
        conv_id,
        memory_store=MemoryStore(cfg.db_path),
    )
    if conv is None:
        return jsonify({"error": "Conversation not found."}), 404
    return jsonify({"conversation": conv})


@api_bp.patch("/conversations/<conv_id>")
def rename_conversation(conv_id: str):
    data = request.get_json(silent=True) or {}
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        return jsonify({"error": "Conversation title is required."}), 400
    svcs = _services()
    cfg = svcs["config_factory"]()
    try:
        updated = svcs["runs"]._conversations(cfg).rename_conversation(conv_id, title)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if updated is None:
        return jsonify({"error": "Conversation not found."}), 404
    return jsonify({"conversation": updated})


@api_bp.delete("/conversations/<conv_id>")
def delete_conversation(conv_id: str):
    svcs = _services()
    cfg = svcs["config_factory"]()
    deleted = svcs["runs"]._conversations(cfg).delete_conversation(conv_id)
    if not deleted:
        return jsonify({"error": "Conversation not found."}), 404
    return jsonify({"deleted": True})


# ── Chat & Execution Runs ────────────────────────────────────────────────

@api_bp.post("/chat")
def submit_chat():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON payload."}), 400
    prompt = data.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return jsonify({"error": "Enter a message or task first."}), 422
    if len(prompt) > 12000:
        return jsonify({"error": "Message exceeds 12,000 characters."}), 422

    conv_id = data.get("conversation_id")
    model = data.get("model")
    specialist = str(data.get("specialist") or "general")
    image_base64 = data.get("image_base64")
    if image_base64 is not None and (not isinstance(image_base64, str) or len(image_base64) > 11_200_000):
        return jsonify({"error": "Invalid image attachment."}), 400

    try:
        result = _services()["runs"].submit_chat(
            prompt=prompt,
            conversation_id=conv_id if isinstance(conv_id, str) and conv_id.strip() else None,
            model=model if isinstance(model, str) and model.strip() else None,
            specialist=specialist,
            image_base64=image_base64,
        )
        return jsonify(result), 202
    except OllamaUnavailableError as exc:
        return jsonify({"error": str(exc)}), 503
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@api_bp.get("/runs/<run_id>")
def get_run(run_id: str):
    snapshot = _services()["runs"].get_run_snapshot(run_id)
    if snapshot is None:
        return jsonify({"error": "Run not found."}), 404
    return jsonify(snapshot)


@api_bp.post("/runs/<run_id>/stop")
def stop_run(run_id: str):
    stopped = _services()["runs"].stop_run(run_id)
    return jsonify({"stopped": stopped, "run_id": run_id})


@api_bp.get("/runs/<run_id>/events")
def stream_run_events(run_id: str):
    runs_svc = _services()["runs"]
    if runs_svc.get_run_snapshot(run_id) is None:
        return jsonify({"error": "Run not found."}), 404

    terminal = {"completed", "failed", "killed", "awaiting_human"}

    def generate():
        last_signature = None
        deadline = time.monotonic() + 660.0
        while time.monotonic() < deadline:
            snapshot = runs_svc.get_run_snapshot(run_id)
            if snapshot is None:
                yield f"event: error\ndata: {json.dumps({'error': 'Run disappeared.'})}\n\n"
                return
            signature = (
                snapshot["status"],
                len(snapshot["steps"]),
                len(snapshot["plan"]),
                snapshot["summary"],
            )
            if signature != last_signature:
                last_signature = signature
                yield f"event: snapshot\ndata: {json.dumps(snapshot)}\n\n"
            if snapshot["status"] in terminal:
                yield f"event: done\ndata: {json.dumps(snapshot)}\n\n"
                return
            time.sleep(0.35)
        yield f"event: timeout\ndata: {json.dumps({'run_id': run_id})}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# ── Artifacts ────────────────────────────────────────────────────────────

@api_bp.get("/artifacts")
def list_artifacts():
    files = _services()["specialists"].list_workspace_files()
    return jsonify({"artifacts": files})


@api_bp.get("/artifacts/file")
def get_artifact_file():
    path = request.args.get("path", "").strip()
    if not path:
        return jsonify({"error": "Missing path parameter."}), 400
    download = request.args.get("download") == "1"
    try:
        raw, mimetype, filename = _services()["specialists"].read_artifact_bytes(path)
    except FileNotFoundError:
        return jsonify({"error": "Artifact not found."}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 413

    headers = {}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return Response(raw, mimetype=mimetype, headers=headers)


# ── Specialist Views ─────────────────────────────────────────────────────

@api_bp.get("/browser/overview")
def browser_overview():
    return jsonify(_services()["specialists"].browser_overview())


@api_bp.post("/browser/session")
def browser_session_action():
    data = request.get_json(silent=True) or {}
    action = str(data.get("action") or "health")
    try:
        return jsonify(_services()["specialists"].browser_session_action(action))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502


@api_bp.post("/research/search")
def research_search():
    data = request.get_json(silent=True) or {}
    query = data.get("query")
    if not isinstance(query, str) or not query.strip():
        return jsonify({"error": "Enter a search query."}), 400
    max_results = data.get("max_results", 6)
    try:
        max_results_int = max(1, min(int(max_results), 10))
        return jsonify(_services()["specialists"].research_search(query, max_results=max_results_int))
    except (ValueError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 400


@api_bp.get("/research/history")
def research_history():
    return jsonify({"history": _services()["specialists"].research_history()})


@api_bp.get("/coding/overview")
def coding_overview():
    return jsonify(_services()["specialists"].coding_overview())


@api_bp.get("/coding/file")
def coding_file():
    path = request.args.get("path", "").strip()
    if not path:
        return jsonify({"error": "Missing path parameter."}), 400
    try:
        return jsonify(_services()["specialists"].read_workspace_text_file(path))
    except FileNotFoundError:
        return jsonify({"error": "File not found."}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@api_bp.get("/documents/overview")
def documents_overview():
    return jsonify(_services()["specialists"].documents_overview())


@api_bp.post("/documents/convert")
def documents_convert():
    data = request.get_json(silent=True) or {}
    source_path = str(data.get("source_path") or "").strip()
    target_format = str(data.get("target_format") or "pdf").strip().lower()
    if not source_path:
        return jsonify({"error": "Select a source document."}), 400
    try:
        return jsonify(_services()["specialists"].convert_document(source_path, target_format))
    except FileNotFoundError:
        return jsonify({"error": "Source document not found in workspace."}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@api_bp.post("/documents/preview")
def documents_preview():
    data = request.get_json(silent=True) or {}
    source_path = str(data.get("source_path") or "").strip()
    pages = int(data.get("pages") or 3)
    if not source_path:
        return jsonify({"error": "Select a document to preview."}), 400
    try:
        return jsonify(_services()["specialists"].preview_document(source_path, pages=pages))
    except FileNotFoundError:
        return jsonify({"error": "Document not found in workspace."}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


# ── Settings ─────────────────────────────────────────────────────────────

@api_bp.get("/settings")
def get_settings():
    return jsonify(_services()["specialists"].settings_info())
