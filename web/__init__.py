"""Flask application factory for the XALGV host-side web workspace."""

from __future__ import annotations

from pathlib import Path

from flask import Flask

from local_agent.config import AgentConfig
from web.api import api_bp
from web.routes import pages_bp
from web.services import OllamaService, RunManager, SpecialistDataService

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _resolve_asset_dir(name: str) -> str:
    candidate = _PROJECT_ROOT / name
    if candidate.is_dir():
        return str(candidate)
    cwd_candidate = Path.cwd() / name
    if cwd_candidate.is_dir():
        return str(cwd_candidate)
    return str(candidate)


def create_app(config_factory=AgentConfig.from_env) -> Flask:
    """Create and configure the XALGV Flask application."""
    app = Flask(
        __name__,
        template_folder=_resolve_asset_dir("templates"),
        static_folder=_resolve_asset_dir("static"),
    )
    app.config["JSON_SORT_KEYS"] = False
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024

    ollama_service = OllamaService(config_factory=config_factory)
    run_manager = RunManager(ollama_service=ollama_service, config_factory=config_factory)
    specialists_service = SpecialistDataService(ollama_service=ollama_service, config_factory=config_factory)

    app.extensions["xalgv"] = {
        "config_factory": config_factory,
        "ollama": ollama_service,
        "runs": run_manager,
        "specialists": specialists_service,
    }

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)
    return app
