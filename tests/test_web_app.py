"""Tests for the XALGV Flask web frontend, dynamic Ollama discovery, and conversation store."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from local_agent.config import AgentConfig
from local_agent.model_discovery import InstalledModel
from web import create_app
from web.services import OllamaUnavailableError


def _test_config_factory(tmp_path: Path):
    def factory() -> AgentConfig:
        cfg = AgentConfig(
            project_root=tmp_path,
            workspace_dir=tmp_path / "workspace",
            data_dir=tmp_path / "data",
            db_path=tmp_path / "data" / "agent.db",
            trace_dir=tmp_path / "traces",
        )
        cfg.ensure_dirs()
        return cfg

    return factory


def test_pages_render_without_hardcoded_models(tmp_path, monkeypatch):
    app = create_app(config_factory=_test_config_factory(tmp_path))
    ollama = app.extensions["xalgv"]["ollama"]

    def fake_query(_base_url):
        return (
            [InstalledModel("llama3.1:8b"), InstalledModel("bge-m3:latest")],
            set(),
            {},
        )

    monkeypatch.setattr(ollama, "_query_ollama_sync", fake_query)
    client = app.test_client()

    for route in ("/", "/browser", "/research", "/coding", "/documents", "/settings"):
        resp = client.get(route)
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "XALGV" in html
        assert "llama3.1:8b" in html
        assert "qwen3.5:9b" not in html


def test_dynamic_model_refresh_and_selection_preserves_embed(tmp_path, monkeypatch):
    app = create_app(config_factory=_test_config_factory(tmp_path))
    ollama = app.extensions["xalgv"]["ollama"]
    current_models = [InstalledModel("qwen3.5:9b-q4_K_M"), InstalledModel("bge-m3:latest")]

    def fake_query(_base_url):
        return list(current_models), set(), {}

    monkeypatch.setattr(ollama, "_query_ollama_sync", fake_query)
    client = app.test_client()

    # Initial load picks installed chat model.
    res1 = client.get("/api/models")
    assert res1.status_code == 200
    d1 = res1.get_json()
    assert d1["status"] == "connected"
    assert d1["active_model"] == "qwen3.5:9b-q4_K_M"
    assert d1["embed_model"] == "bge-m3"

    # Pull a new model and refresh without restarting app.
    current_models.append(InstalledModel("llama3.1:8b"))
    res2 = client.post("/api/models/refresh")
    names = [m["name"] for m in res2.get_json()["models"]]
    assert "llama3.1:8b" in names

    # Select newly pulled model and verify runtime config updates generation roles while keeping embed.
    sel = client.post("/api/models/select", json={"model": "llama3.1:8b"})
    assert sel.status_code == 200
    assert sel.get_json()["active_model"] == "llama3.1:8b"

    runtime_cfg, chosen = ollama.build_runtime_config()
    assert chosen == "llama3.1:8b"
    assert runtime_cfg.model_roles["planner"].model == "llama3.1:8b"
    assert runtime_cfg.model_roles["executor"].model == "llama3.1:8b"
    assert runtime_cfg.model_roles["embed"].model == "bge-m3"

    # Reject embedding model and uninstalled model.
    assert client.post("/api/models/select", json={"model": "bge-m3:latest"}).status_code == 400
    assert client.post("/api/models/select", json={"model": "nonexistent:7b"}).status_code == 400

    # Simulate uninstalling llama3.1:8b and refreshing.
    current_models[:] = [InstalledModel("qwen3.5:9b-q4_K_M"), InstalledModel("bge-m3:latest")]
    res3 = client.post("/api/models/refresh")
    assert res3.get_json()["active_model"] == "qwen3.5:9b-q4_K_M"


def test_ollama_disconnected_handled_gracefully(tmp_path, monkeypatch):
    app = create_app(config_factory=_test_config_factory(tmp_path))
    ollama = app.extensions["xalgv"]["ollama"]

    def fail_query(_base_url):
        raise httpx.ConnectError("Connection refused")

    monkeypatch.setattr(ollama, "_query_ollama_sync", fail_query)
    client = app.test_client()

    res = client.get("/api/models")
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "disconnected"
    assert data["models"] == []
    assert data["active_model"] is None

    with pytest.raises(OllamaUnavailableError):
        ollama.build_runtime_config()


def test_conversation_crud_and_search(tmp_path, monkeypatch):
    app = create_app(config_factory=_test_config_factory(tmp_path))
    client = app.test_client()

    created = client.post("/api/conversations", json={"title": "Research Ollama", "specialist": "research"})
    assert created.status_code == 201
    conv_id = created.get_json()["conversation"]["id"]

    listed = client.get("/api/conversations?q=ollama")
    assert len(listed.get_json()["conversations"]) == 1

    renamed = client.patch(f"/api/conversations/{conv_id}", json={"title": "Ollama Release Notes"})
    assert renamed.status_code == 200
    assert renamed.get_json()["conversation"]["title"] == "Ollama Release Notes"

    fetched = client.get(f"/api/conversations/{conv_id}")
    assert fetched.status_code == 200
    assert fetched.get_json()["conversation"]["title"] == "Ollama Release Notes"

    deleted = client.delete(f"/api/conversations/{conv_id}")
    assert deleted.status_code == 200
    assert client.get(f"/api/conversations/{conv_id}").status_code == 404


def test_artifact_path_traversal_blocked_and_settings_safe(tmp_path, monkeypatch):
    app = create_app(config_factory=_test_config_factory(tmp_path))
    ollama = app.extensions["xalgv"]["ollama"]
    monkeypatch.setattr(ollama, "_query_ollama_sync", lambda _u: ([], set(), {}))
    monkeypatch.setenv("XALGV_SANDBOX_ADMIN_TOKEN", "super-secret-token")

    client = app.test_client()
    assert client.get("/api/artifacts/file?path=../../etc/passwd").status_code == 404
    assert client.get("/api/coding/file?path=../data/agent.db").status_code == 404

    settings_resp = client.get("/api/settings")
    assert settings_resp.status_code == 200
    raw = settings_resp.get_data(as_text=True)
    assert "super-secret-token" not in raw
