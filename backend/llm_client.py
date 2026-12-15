"""Unified streaming client for Ollama, OpenAI-compatible local servers, and Demo Preview."""

from __future__ import annotations

import base64
import json
import re
import threading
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


class ThinkTagSplitter:
    """Incrementally separate <think>...</think> blocks from visible assistant text."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False

    def feed(self, text: str) -> list[tuple[str, str]]:
        self._buf += text
        out: list[tuple[str, str]] = []
        while self._buf:
            if not self._in_think:
                idx = self._buf.find("<think>")
                if idx == -1:
                    # Keep short tail in case "<think>" spans across chunks
                    safe_len = max(0, len(self._buf) - 7)
                    if safe_len > 0:
                        out.append(("content", self._buf[:safe_len]))
                        self._buf = self._buf[safe_len:]
                    break
                if idx > 0:
                    out.append(("content", self._buf[:idx]))
                self._buf = self._buf[idx + len("<think>"):]
                self._in_think = True
            else:
                idx = self._buf.find("</think>")
                if idx == -1:
                    safe_len = max(0, len(self._buf) - 8)
                    if safe_len > 0:
                        out.append(("thinking", self._buf[:safe_len]))
                        self._buf = self._buf[safe_len:]
                    break
                if idx > 0:
                    out.append(("thinking", self._buf[:idx]))
                self._buf = self._buf[idx + len("</think>"):]
                self._in_think = False
        return out

    def flush(self) -> list[tuple[str, str]]:
        if not self._buf:
            return []
        kind = "thinking" if self._in_think else "content"
        rem = self._buf
        self._buf = ""
        return [(kind, rem)]


def preload_ollama_model(ollama_url: str, model_name: str) -> tuple[bool, str]:
    """Warm up an Ollama model into VRAM (respecting one-model-at-a-time budget)."""
    base = ollama_url.rstrip("/")
    payload = json.dumps({"model": model_name, "prompt": "", "stream": False, "keep_alive": "10m"}).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _open_url(req, timeout=60) as resp:
            resp.read()
        return True, f"Loaded {model_name} into Ollama"
    except Exception as exc:
        return False, str(exc)


def _encode_image_base64(path_str: str) -> str | None:
    try:
        raw = Path(path_str).read_bytes()
        return base64.b64encode(raw).decode("ascii")
    except Exception:
        return None


def stream_chat_completion(
    provider: str,
    endpoint: str,
    model_name: str,
    messages: list[dict[str, Any]],
    settings: dict[str, Any],
    image_paths: list[str],
    cancel_event: threading.Event,
    on_event: Callable[[dict[str, Any]], None],
    connector_context: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Stream tokens from Ollama, OpenAI-compatible servers, or Demo Preview.

    Returns (final_content, final_thinking).
    """
    if provider == "demo":
        return _stream_demo_preview(messages, connector_context or {}, cancel_event, on_event)

    if provider == "ollama":
        return _stream_ollama(
            endpoint=endpoint or str(settings.get("ollama_url") or "http://127.0.0.1:11434"),
            model_name=model_name,
            messages=messages,
            settings=settings,
            image_paths=image_paths,
            cancel_event=cancel_event,
            on_event=on_event,
        )

    if provider in ("llamacpp", "lmstudio", "vllm"):
        return _stream_openai_compat(
            endpoint=endpoint,
            model_name=model_name,
            messages=messages,
            settings=settings,
            image_paths=image_paths,
            cancel_event=cancel_event,
            on_event=on_event,
        )

    raise RuntimeError(
        f"Provider '{provider}' cannot run directly in browser chat. "
        "Please select a running Ollama, llama.cpp, or LM Studio model."
    )


def _stream_ollama(
    endpoint: str,
    model_name: str,
    messages: list[dict[str, Any]],
    settings: dict[str, Any],
    image_paths: list[str],
    cancel_event: threading.Event,
    on_event: Callable[[dict[str, Any]], None],
) -> tuple[str, str]:
    base = endpoint.rstrip("/")
    ollama_msgs: list[dict[str, Any]] = []
    for i, m in enumerate(messages):
        item: dict[str, Any] = {"role": m["role"], "content": m["content"]}
        if i == len(messages) - 1 and m["role"] == "user" and image_paths:
            imgs = [b for p in image_paths if (b := _encode_image_base64(p))]
            if imgs:
                item["images"] = imgs
        ollama_msgs.append(item)

    thinking_mode = bool(settings.get("thinking_mode", True))
    body: dict[str, Any] = {
        "model": model_name,
        "messages": ollama_msgs,
        "stream": True,
        "options": {
            "num_ctx": int(settings.get("num_ctx") or 8192),
            "temperature": float(settings.get("temperature") if settings.get("temperature") is not None else 0.4),
        },
    }
    if any(k in model_name.lower() for k in ("qwen3", "deepseek-r1", "qwq", "gpt-oss")):
        body["think"] = thinking_mode

    def open_stream(payload_dict: dict[str, Any]):
        req = urllib.request.Request(
            f"{base}/api/chat",
            data=json.dumps(payload_dict).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return _open_url(req, timeout=180)

    try:
        resp = open_stream(body)
    except urllib.error.HTTPError as exc:
        if exc.code == 400 and "think" in body:
            body.pop("think", None)
            resp = open_stream(body)
        else:
            err_txt = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Ollama HTTP {exc.code}: {err_txt}") from exc

    splitter = ThinkTagSplitter()
    content_acc: list[str] = []
    thinking_acc: list[str] = []

    with resp:
        for raw_line in resp:
            if cancel_event.is_set():
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                chunk = json.loads(line)
            except json.JSONDecodeError:
                continue

            if chunk.get("error"):
                raise RuntimeError(str(chunk["error"]))

            msg = chunk.get("message") or {}
            think_part = msg.get("thinking") or ""
            if think_part:
                thinking_acc.append(think_part)
                on_event({"type": "thinking_delta", "delta": think_part})

            text_part = msg.get("content") or ""
            if text_part:
                for kind, seg in splitter.feed(text_part):
                    if kind == "thinking":
                        thinking_acc.append(seg)
                        on_event({"type": "thinking_delta", "delta": seg})
                    else:
                        content_acc.append(seg)
                        on_event({"type": "content_delta", "delta": seg})

            if chunk.get("done"):
                break

    for kind, seg in splitter.flush():
        if kind == "thinking":
            thinking_acc.append(seg)
            on_event({"type": "thinking_delta", "delta": seg})
        else:
            content_acc.append(seg)
            on_event({"type": "content_delta", "delta": seg})

    return "".join(content_acc), "".join(thinking_acc)


def _stream_openai_compat(
    endpoint: str,
    model_name: str,
    messages: list[dict[str, Any]],
    settings: dict[str, Any],
    image_paths: list[str],
    cancel_event: threading.Event,
    on_event: Callable[[dict[str, Any]], None],
) -> tuple[str, str]:
    base = endpoint.rstrip("/")
    oai_msgs: list[dict[str, Any]] = []
    for i, m in enumerate(messages):
        if i == len(messages) - 1 and m["role"] == "user" and image_paths:
            parts: list[dict[str, Any]] = [{"type": "text", "text": m["content"]}]
            for p in image_paths:
                b64 = _encode_image_base64(p)
                if b64:
                    ext = Path(p).suffix.lstrip(".").lower() or "png"
                    parts.append(
                        {"type": "image_url", "image_url": {"url": f"data:image/{ext};base64,{b64}"}}
                    )
            oai_msgs.append({"role": m["role"], "content": parts})
        else:
            oai_msgs.append({"role": m["role"], "content": m["content"]})

    body = {
        "model": model_name,
        "messages": oai_msgs,
        "stream": True,
        "temperature": float(settings.get("temperature") if settings.get("temperature") is not None else 0.4),
    }
    req = urllib.request.Request(
        f"{base}/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    splitter = ThinkTagSplitter()
    content_acc: list[str] = []
    thinking_acc: list[str] = []

    with _open_url(req, timeout=180) as resp:
        for raw_line in resp:
            if cancel_event.is_set():
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            reason = delta.get("reasoning_content") or delta.get("reasoning") or ""
            if reason:
                thinking_acc.append(reason)
                on_event({"type": "thinking_delta", "delta": reason})
            txt = delta.get("content") or ""
            if txt:
                for kind, seg in splitter.feed(txt):
                    if kind == "thinking":
                        thinking_acc.append(seg)
                        on_event({"type": "thinking_delta", "delta": seg})
                    else:
                        content_acc.append(seg)
                        on_event({"type": "content_delta", "delta": seg})

    for kind, seg in splitter.flush():
        if kind == "thinking":
            thinking_acc.append(seg)
            on_event({"type": "thinking_delta", "delta": seg})
        else:
            content_acc.append(seg)
            on_event({"type": "content_delta", "delta": seg})

    return "".join(content_acc), "".join(thinking_acc)


def _stream_demo_preview(
    messages: list[dict[str, Any]],
    connector_context: dict[str, Any],
    cancel_event: threading.Event,
    on_event: Callable[[dict[str, Any]], None],
) -> tuple[str, str]:
    """Optional offline UI preview responder when no local LLM server is started yet."""
    user_msg = ""
    for m in reversed(messages):
        if m["role"] == "user":
            user_msg = m["content"]
            break

    enabled = connector_context.get("enabled_connectors") or []
    citations = connector_context.get("citations") or []

    think_text = (
        f"Running in UI Preview Mode (no live Ollama/llama.cpp server connected yet).\n"
        f"Active connectors: {', '.join(enabled) if enabled else 'none'}.\n"
        f"Retrieved {len(citations)} grounded source(s) to reference."
    )
    for token in re.findall(r"\S+\s*", think_text):
        if cancel_event.is_set():
            break
        on_event({"type": "thinking_delta", "delta": token})
        time.sleep(0.012)

    lines = [
        "**Preview Mode Active** *(connect Ollama or llama.cpp in the model selector to run real local inference)*\n\n",
        f"You asked: *{user_msg[:180]}*\n\n",
    ]
    if enabled:
        lines.append("**Enabled connectors for this turn:** " + ", ".join(f"`{c}`" for c in enabled) + "\n\n")
    if citations:
        lines.append("**Grounded sources retrieved:**\n")
        for idx, cit in enumerate(citations[:5], 1):
            title = cit.get("title") or cit.get("source") or f"Source {idx}"
            snippet = (cit.get("snippet") or "").replace("\n", " ")[:140]
            lines.append(f"{idx}. **{title}** — {snippet}...\n")
        lines.append("\n")
    lines.append(
        "To switch to live local inference:\n"
        "```bash\n"
        "ollama serve\n"
        "ollama pull qwen3:8b\n"
        "```\n"
        "Then click the **Model Selector** at the top-left and hit **Rescan**."
    )

    full_text = "".join(lines)
    for token in re.findall(r"\S+\s*", full_text):
        if cancel_event.is_set():
            break
        on_event({"type": "content_delta", "delta": token})
        time.sleep(0.012)

    return full_text, think_text
