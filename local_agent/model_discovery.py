"""Permission-gated discovery of the Ollama models installed on this machine.

Listing a person's installed models reveals what is on their computer, so the agent only does it
after the user has granted consent (``xalgv models --grant``). The consent is a small file in the
data directory and can be withdrawn at any time (``--revoke``). Without consent nothing is queried
and the configured model names are used unchanged.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

import httpx

from local_agent.config import AgentConfig

EMBED_HINTS = ("embed", "bge", "nomic", "minilm", "e5-", "gte-")
VISION_HINTS = ("vl", "vision", "llava", "minicpm-v", "gemma3", "moondream", "qwen3.5", "pixtral", "mistral-small3")
CHAT_PREFERENCE = ("qwen3.5", "qwen3", "qwen2.5", "llama3.3", "llama3.2", "llama3.1", "gemma3", "mistral", "phi4", "deepseek")


class ConsentRequired(PermissionError):
    """Raised when model discovery is attempted without the user's consent."""


@dataclass(frozen=True)
class InstalledModel:
    name: str
    size_bytes: int = 0
    parameter_size: str = ""
    quantization: str = ""
    family: str = ""

    @property
    def is_embedding(self) -> bool:
        return any(hint in self.name.lower() for hint in EMBED_HINTS) or self.family in {"bert", "nomic-bert"}

    @property
    def is_vision(self) -> bool:
        return not self.is_embedding and any(hint in self.name.lower() for hint in VISION_HINTS)

    @property
    def size_gb(self) -> float:
        return round(self.size_bytes / 1e9, 1)


class ModelConsent:
    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / "consent.json"

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @property
    def granted(self) -> bool:
        return bool(self._read().get("model_discovery"))

    def grant(self) -> None:
        self._write({"model_discovery": True, "granted_at": datetime.now(timezone.utc).isoformat()})

    def revoke(self) -> None:
        self._write({"model_discovery": False, "revoked_at": datetime.now(timezone.utc).isoformat()})

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
        temporary.replace(self.path)


async def installed_models(config: AgentConfig, *, client: httpx.AsyncClient | None = None) -> list[InstalledModel]:
    """Ask Ollama which models are installed. Requires prior consent."""
    if not ModelConsent(config.data_dir).granted:
        raise ConsentRequired("Listing installed models needs your permission: run `xalgv models --grant`.")
    owns = client is None
    client = client or httpx.AsyncClient(base_url=config.ollama_base_url, timeout=10)
    try:
        response = await client.get("/api/tags")
        response.raise_for_status()
        models = []
        for item in response.json().get("models", []):
            details = item.get("details") or {}
            models.append(InstalledModel(
                name=item.get("name") or item.get("model", ""), size_bytes=int(item.get("size") or 0),
                parameter_size=details.get("parameter_size", ""), quantization=details.get("quantization_level", ""),
                family=details.get("family", "")))
        return sorted((m for m in models if m.name), key=lambda m: m.name)
    finally:
        if owns:
            await client.aclose()


def _has(installed: list[InstalledModel], tag: str) -> bool:
    names = {m.name for m in installed}
    return tag in names or (":" not in tag and f"{tag}:latest" in names)


def _rank(model: InstalledModel) -> tuple[int, float]:
    lowered = model.name.lower()
    order = next((i for i, prefix in enumerate(CHAT_PREFERENCE) if lowered.startswith(prefix)), len(CHAT_PREFERENCE))
    return order, -model.size_bytes  # Within a family prefer the larger model that is installed.


def choose_for_role(role: str, installed: list[InstalledModel]) -> InstalledModel | None:
    if role == "embed":
        pool = [m for m in installed if m.is_embedding]
    elif role == "vision":
        pool = [m for m in installed if m.is_vision] or [m for m in installed if not m.is_embedding]
    else:
        pool = [m for m in installed if not m.is_embedding]
    return min(pool, key=_rank) if pool else None


def resolve_roles(config: AgentConfig, installed: list[InstalledModel]) -> dict[str, tuple[str, str]]:
    """Point every role whose model is missing at an installed one. Returns {role: (old, new)}."""
    changes: dict[str, tuple[str, str]] = {}
    for role, role_config in list(config.model_roles.items()):
        if _has(installed, role_config.model):
            continue
        choice = choose_for_role(role, installed)
        if choice is not None:
            config.model_roles[role] = replace(role_config, model=choice.name)
            changes[role] = (role_config.model, choice.name)
    return changes
