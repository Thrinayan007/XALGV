"""Flask page routes for XALGV web workspace."""

from __future__ import annotations

from flask import Blueprint, current_app, render_template, request

pages_bp = Blueprint("pages", __name__)


def _common_context(active_nav: str, page_title: str) -> dict[str, object]:
    ollama_state = current_app.extensions["xalgv"]["ollama"].get_models_state()
    return {
        "active_nav": active_nav,
        "page_title": page_title,
        "initial_models_state": ollama_state,
    }


@pages_bp.get("/")
def index():
    ctx = _common_context("chats", "XALGV")
    ctx["initial_conv_id"] = request.args.get("c", "")
    ctx["initial_specialist"] = request.args.get("specialist", "general")
    return render_template("index.html", **ctx)


@pages_bp.get("/browser")
def browser_view():
    return render_template("browser.html", **_common_context("browser", "Browser — XALGV"))


@pages_bp.get("/research")
def research_view():
    return render_template("research.html", **_common_context("research", "Research — XALGV"))


@pages_bp.get("/coding")
def coding_view():
    return render_template("coding.html", **_common_context("coding", "Coding — XALGV"))


@pages_bp.get("/documents")
def documents_view():
    return render_template("documents.html", **_common_context("documents", "Documents — XALGV"))


@pages_bp.get("/settings")
def settings_view():
    return render_template("settings.html", **_common_context("settings", "Settings — XALGV"))
