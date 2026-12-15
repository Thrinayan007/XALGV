"""SQLite persistence layer for chats, messages, files, runs, skills, and settings."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any


DEFAULT_SETTINGS: dict[str, Any] = {
    "theme": "dark",
    "execution_mode": "auto",
    "xalgv_url": "http://127.0.0.1:7860",
    "xalgv_sandbox_url": "http://127.0.0.1:9000",
    "xalgv_searxng_url": "http://127.0.0.1:8080",
    "xalgv_novnc_url": "http://127.0.0.1:6080",
    "xalgv_root": "",
    "xalgv_sandbox_token": "",
    "ollama_url": "http://127.0.0.1:11434",
    "llamacpp_url": "http://127.0.0.1:8081",
    "lmstudio_url": "http://127.0.0.1:1234",
    "vllm_url": "http://127.0.0.1:8000",
    "searxng_url": "",
    "sandbox_url": "",
    "models_dir": "",
    "vram_budget_gb": 8.0,
    "num_ctx": 8192,
    "temperature": 0.4,
    "thinking_mode": True,
    "permission_mode": "ask_sensitive",
    "system_prompt": (
        "You are a local-first autonomous assistant running inside the user's private workstation. "
        "Be accurate, concise, and transparent. When connectors (Web Search, Files/RAG, Sandbox Terminal, "
        "Browser, Vision, Translation, Office) provide retrieved context or tool outputs, ground your response "
        "strictly in those sources with clear citations, and explicitly state when information is not found."
    ),
    "selected_model": "",
    "selected_provider": "",
    "demo_mode": False,
}

DEFAULT_CONNECTORS: list[dict[str, Any]] = [
    {
        "id": "web_search",
        "name": "Web search",
        "description": "Search the web via local SearXNG or DuckDuckGo and cite live sources",
        "category": "Search & Research",
        "icon": "globe",
        "enabled": False,
        "requires_approval": False,
        "permission_tier": "network",
        "config": {"max_results": 5, "engine": "auto"},
    },
    {
        "id": "files_rag",
        "name": "Files & Knowledge",
        "description": "Search uploaded documents, PDFs, code, and workspace files with citations",
        "category": "Documents & RAG",
        "icon": "files",
        "enabled": True,
        "requires_approval": False,
        "permission_tier": "read-only",
        "config": {"top_k": 5, "workspace_search": True},
    },
    {
        "id": "sandbox_terminal",
        "name": "Sandbox terminal",
        "description": "Run shell or Python commands inside an isolated sandbox with approval",
        "category": "Computer Use",
        "icon": "terminal",
        "enabled": False,
        "requires_approval": True,
        "permission_tier": "workspace-write",
        "config": {"timeout_sec": 20},
    },
    {
        "id": "browser_agent",
        "name": "Browser automation",
        "description": "Read webpage DOM/text via Playwright or fetch URLs with human handoff on logins",
        "category": "Computer Use",
        "icon": "compass",
        "enabled": False,
        "requires_approval": True,
        "permission_tier": "network",
        "config": {"mode": "structure_first"},
    },
    {
        "id": "vision",
        "name": "Vision & screen",
        "description": "Analyze attached screenshots, charts, and images using local VLM models",
        "category": "Multimodal",
        "icon": "eye",
        "enabled": False,
        "requires_approval": False,
        "permission_tier": "read-only",
        "config": {"auto_attach_images": True},
    },
    {
        "id": "translation",
        "name": "Paper translation",
        "description": "Translate documents while preserving equations, numbers, and structure",
        "category": "Multimodal",
        "icon": "languages",
        "enabled": False,
        "requires_approval": False,
        "permission_tier": "read-only",
        "config": {"target_language": "English", "preserve_math": True},
    },
    {
        "id": "office_artifacts",
        "name": "Create document / canvas",
        "description": "Generate downloadable reports, spreadsheets, code files, and artifacts",
        "category": "Creation",
        "icon": "sparkles",
        "enabled": False,
        "requires_approval": False,
        "permission_tier": "workspace-write",
        "config": {"output_dir": "artifacts"},
    },
    {
        "id": "mcp_tools",
        "name": "MCP connectors",
        "description": "Connect external tools and local MCP servers without changing core code",
        "category": "Extensions",
        "icon": "plug",
        "enabled": False,
        "requires_approval": True,
        "permission_tier": "workspace-write",
        "config": {"servers": []},
    },
]

DEFAULT_SKILLS: list[dict[str, Any]] = [
    {
        "id": "skill-paper-review",
        "name": "Cited Literature Summary",
        "description": "Analyze uploaded papers or web search results and summarize with inline citations.",
        "prompt": "Using the attached documents and search results, produce a structured summary with exact source citations, key metrics, and limitations. Explicitly mark anything not found in the sources.",
        "connectors": ["files_rag", "web_search"],
    },
    {
        "id": "skill-sandbox-check",
        "name": "Workspace Diagnostic Run",
        "description": "Inspect project files and run safe diagnostics inside the sandbox.",
        "prompt": "Check the current workspace structure, inspect key configuration or Python files, and summarize the environment health and next steps.",
        "connectors": ["files_rag", "sandbox_terminal"],
    },
    {
        "id": "skill-translate-paper",
        "name": "Structure-Preserving Translation",
        "description": "Translate foreign-language technical prose while keeping equations and numbers intact.",
        "prompt": "Translate the provided technical text into clear English. Keep every equation, variable symbol, unit, and citation marker unchanged, and add a short simplified summary at the end.",
        "connectors": ["translation", "files_rag"],
    },
]


class Database:
    """Thread-safe SQLite store for the application."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS connectors (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    category TEXT NOT NULL,
                    icon TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    requires_approval INTEGER NOT NULL DEFAULT 0,
                    permission_tier TEXT NOT NULL DEFAULT 'read-only',
                    config_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS chats (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    model TEXT DEFAULT '',
                    provider TEXT DEFAULT '',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    connectors_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    thinking TEXT DEFAULT '',
                    model TEXT DEFAULT '',
                    provider TEXT DEFAULT '',
                    attachments_json TEXT NOT NULL DEFAULT '[]',
                    tool_events_json TEXT NOT NULL DEFAULT '[]',
                    citations_json TEXT NOT NULL DEFAULT '[]',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS files (
                    id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    storage_path TEXT NOT NULL,
                    extracted_text TEXT NOT NULL DEFAULT '',
                    is_image INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agent_runs (
                    id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    model TEXT DEFAULT '',
                    steps_json TEXT NOT NULL DEFAULT '[]',
                    pending_approval_json TEXT DEFAULT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS skills (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    connectors_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL
                );
                """
            )
            for key, value in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, json.dumps(value)),
                )
            for c in DEFAULT_CONNECTORS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO connectors
                    (id, name, description, category, icon, enabled, requires_approval, permission_tier, config_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        c["id"],
                        c["name"],
                        c["description"],
                        c["category"],
                        c["icon"],
                        1 if c["enabled"] else 0,
                        1 if c["requires_approval"] else 0,
                        c["permission_tier"],
                        json.dumps(c["config"]),
                    ),
                )
            now = time.time()
            for s in DEFAULT_SKILLS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO skills (id, name, description, prompt, connectors_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (s["id"], s["name"], s["description"], s["prompt"], json.dumps(s["connectors"]), now),
                )

    # --- Settings ---
    def get_settings(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
            result = dict(DEFAULT_SETTINGS)
            for r in rows:
                try:
                    result[r["key"]] = json.loads(r["value"])
                except json.JSONDecodeError:
                    result[r["key"]] = r["value"]
            return result

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            for key, value in patch.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, json.dumps(value)),
                )
        return self.get_settings()

    # --- Connectors ---
    def list_connectors(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM connectors").fetchall()
            return [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "description": r["description"],
                    "category": r["category"],
                    "icon": r["icon"],
                    "enabled": bool(r["enabled"]),
                    "requires_approval": bool(r["requires_approval"]),
                    "permission_tier": r["permission_tier"],
                    "config": json.loads(r["config_json"] or "{}"),
                }
                for r in rows
            ]

    def update_connector(self, connector_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM connectors WHERE id = ?", (connector_id,)).fetchone()
            if not row:
                return None
            enabled = patch["enabled"] if "enabled" in patch else bool(row["enabled"])
            requires_approval = (
                patch["requires_approval"] if "requires_approval" in patch else bool(row["requires_approval"])
            )
            config = json.loads(row["config_json"] or "{}")
            if isinstance(patch.get("config"), dict):
                config.update(patch["config"])
            conn.execute(
                """
                UPDATE connectors
                SET enabled = ?, requires_approval = ?, config_json = ?
                WHERE id = ?
                """,
                (1 if enabled else 0, 1 if requires_approval else 0, json.dumps(config), connector_id),
            )
        for c in self.list_connectors():
            if c["id"] == connector_id:
                return c
        return None

    # --- Chats & Messages ---
    def list_chats(self, query: str = "") -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if query.strip():
                like = f"%{query.strip()}%"
                rows = conn.execute(
                    """
                    SELECT DISTINCT c.* FROM chats c
                    LEFT JOIN messages m ON m.chat_id = c.id
                    WHERE c.title LIKE ? OR m.content LIKE ?
                    ORDER BY c.pinned DESC, c.updated_at DESC
                    """,
                    (like, like),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM chats ORDER BY pinned DESC, updated_at DESC"
                ).fetchall()
            return [self._chat_row(r) for r in rows]

    def create_chat(
        self,
        title: str = "New chat",
        model: str = "",
        provider: str = "",
        connectors: list[str] | None = None,
    ) -> dict[str, Any]:
        chat_id = str(uuid.uuid4())
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO chats (id, title, model, provider, pinned, connectors_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (chat_id, title, model, provider, json.dumps(connectors or []), now, now),
            )
        return self.get_chat(chat_id)  # type: ignore[return-value]

    def get_chat(self, chat_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
            if not row:
                return None
            chat = self._chat_row(row)
            msg_rows = conn.execute(
                "SELECT * FROM messages WHERE chat_id = ? ORDER BY created_at ASC",
                (chat_id,),
            ).fetchall()
            chat["messages"] = [self._message_row(m) for m in msg_rows]
            return chat

    def update_chat(self, chat_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
            if not row:
                return None
            title = patch.get("title", row["title"])
            model = patch.get("model", row["model"])
            provider = patch.get("provider", row["provider"])
            pinned = patch.get("pinned", bool(row["pinned"]))
            connectors = patch.get("connectors", json.loads(row["connectors_json"] or "[]"))
            conn.execute(
                """
                UPDATE chats
                SET title = ?, model = ?, provider = ?, pinned = ?, connectors_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (title, model, provider, 1 if pinned else 0, json.dumps(connectors), time.time(), chat_id),
            )
        return self.get_chat(chat_id)

    def delete_chat(self, chat_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
            return cur.rowcount > 0

    def add_message(
        self,
        chat_id: str,
        role: str,
        content: str,
        thinking: str = "",
        model: str = "",
        provider: str = "",
        attachments: list[dict[str, Any]] | None = None,
        tool_events: list[dict[str, Any]] | None = None,
        citations: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        msg_id = str(uuid.uuid4())
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO messages (
                    id, chat_id, role, content, thinking, model, provider,
                    attachments_json, tool_events_json, citations_json, metadata_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    chat_id,
                    role,
                    content,
                    thinking,
                    model,
                    provider,
                    json.dumps(attachments or []),
                    json.dumps(tool_events or []),
                    json.dumps(citations or []),
                    json.dumps(metadata or {}),
                    now,
                ),
            )
            conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now, chat_id))
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
            return self._message_row(row)

    def delete_messages_after(self, chat_id: str, message_id: str) -> None:
        with self._lock, self._connect() as conn:
            target = conn.execute(
                "SELECT created_at FROM messages WHERE id = ? AND chat_id = ?",
                (message_id, chat_id),
            ).fetchone()
            if not target:
                return
            conn.execute(
                "DELETE FROM messages WHERE chat_id = ? AND created_at >= ?",
                (chat_id, target["created_at"]),
            )

    # --- Files ---
    def save_file_record(
        self,
        file_id: str,
        filename: str,
        mime_type: str,
        size_bytes: int,
        storage_path: str,
        extracted_text: str,
        is_image: bool,
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO files (id, filename, mime_type, size_bytes, storage_path, extracted_text, is_image, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (file_id, filename, mime_type, size_bytes, storage_path, extracted_text, 1 if is_image else 0, now),
            )
            row = conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
            return self._file_row(row)

    def list_files(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM files ORDER BY created_at DESC").fetchall()
            return [self._file_row(r) for r in rows]

    def get_files_by_ids(self, file_ids: list[str]) -> list[dict[str, Any]]:
        if not file_ids:
            return []
        placeholders = ",".join("?" for _ in file_ids)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM files WHERE id IN ({placeholders})",
                tuple(file_ids),
            ).fetchall()
            return [self._file_row(r) for r in rows]

    def delete_file(self, file_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
            if not row:
                return None
            conn.execute("DELETE FROM files WHERE id = ?", (file_id,))
            return self._file_row(row)

    # --- Agent Runs ---
    def upsert_run(
        self,
        run_id: str,
        chat_id: str,
        status: str,
        model: str,
        steps: list[dict[str, Any]],
        pending_approval: dict[str, Any] | None = None,
    ) -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO agent_runs (id, chat_id, status, model, steps_json, pending_approval_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    status=excluded.status,
                    model=excluded.model,
                    steps_json=excluded.steps_json,
                    pending_approval_json=excluded.pending_approval_json,
                    updated_at=excluded.updated_at
                """,
                (
                    run_id,
                    chat_id,
                    status,
                    model,
                    json.dumps(steps),
                    json.dumps(pending_approval) if pending_approval else None,
                    now,
                    now,
                ),
            )

    def list_runs(self, chat_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if chat_id:
                rows = conn.execute(
                    "SELECT * FROM agent_runs WHERE chat_id = ? ORDER BY updated_at DESC LIMIT 20",
                    (chat_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM agent_runs ORDER BY updated_at DESC LIMIT 20"
                ).fetchall()
            return [
                {
                    "id": r["id"],
                    "chat_id": r["chat_id"],
                    "status": r["status"],
                    "model": r["model"],
                    "steps": json.loads(r["steps_json"] or "[]"),
                    "pending_approval": json.loads(r["pending_approval_json"])
                    if r["pending_approval_json"]
                    else None,
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
                for r in rows
            ]

    # --- Skills ---
    def list_skills(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM skills ORDER BY created_at DESC").fetchall()
            return [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "description": r["description"],
                    "prompt": r["prompt"],
                    "connectors": json.loads(r["connectors_json"] or "[]"),
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def create_skill(self, name: str, description: str, prompt: str, connectors: list[str]) -> dict[str, Any]:
        skill_id = f"skill-{uuid.uuid4().hex[:8]}"
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO skills (id, name, description, prompt, connectors_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (skill_id, name, description, prompt, json.dumps(connectors), now),
            )
            row = conn.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()
            return {
                "id": row["id"],
                "name": row["name"],
                "description": row["description"],
                "prompt": row["prompt"],
                "connectors": json.loads(row["connectors_json"] or "[]"),
                "created_at": row["created_at"],
            }

    @staticmethod
    def _chat_row(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": r["id"],
            "title": r["title"],
            "model": r["model"],
            "provider": r["provider"],
            "pinned": bool(r["pinned"]),
            "connectors": json.loads(r["connectors_json"] or "[]"),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    @staticmethod
    def _message_row(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": r["id"],
            "chat_id": r["chat_id"],
            "role": r["role"],
            "content": r["content"],
            "thinking": r["thinking"] or "",
            "model": r["model"] or "",
            "provider": r["provider"] or "",
            "attachments": json.loads(r["attachments_json"] or "[]"),
            "tool_events": json.loads(r["tool_events_json"] or "[]"),
            "citations": json.loads(r["citations_json"] or "[]"),
            "metadata": json.loads(r["metadata_json"] or "{}"),
            "created_at": r["created_at"],
        }

    @staticmethod
    def _file_row(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": r["id"],
            "filename": r["filename"],
            "mime_type": r["mime_type"],
            "size_bytes": r["size_bytes"],
            "storage_path": r["storage_path"],
            "extracted_text": r["extracted_text"],
            "is_image": bool(r["is_image"]),
            "created_at": r["created_at"],
        }
