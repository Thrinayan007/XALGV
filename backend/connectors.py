"""Connector execution engine: Web Search, Files/RAG, Sandbox Terminal, Browser, Vision, Translation, Office, MCP."""

from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover
    BeautifulSoup = None


TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".jsonl",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".csv", ".tsv", ".html", ".htm", ".xml",
    ".css", ".sql", ".sh", ".bat", ".ps1", ".c", ".cpp", ".h", ".rs", ".go", ".java", ".log",
}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def extract_file_content(file_path: Path, mime_type: str) -> tuple[str, bool]:
    """Extract searchable text or identify image attachment."""
    ext = file_path.suffix.lower()
    if ext in IMAGE_EXTENSIONS or mime_type.startswith("image/"):
        return f"[Image file: {file_path.name}]", True

    if ext in TEXT_EXTENSIONS or mime_type.startswith("text/"):
        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
            return text[:200_000], False
        except Exception as exc:
            return f"[Could not read text file: {exc}]", False

    if ext == ".pdf" or mime_type == "application/pdf":
        # Try optional PDF readers if installed; otherwise safe readable ASCII/UTF-8 extraction
        for mod_name in ("pypdf", "PyPDF2"):
            try:
                mod = __import__(mod_name)
                reader = mod.PdfReader(str(file_path))
                pages = []
                for idx, page in enumerate(reader.pages[:60], 1):
                    txt = (page.extract_text() or "").strip()
                    if txt:
                        pages.append(f"[Page {idx}]\n{txt}")
                if pages:
                    return "\n\n".join(pages)[:200_000], False
            except Exception:
                pass
        try:
            fitz = __import__("fitz")
            doc = fitz.open(str(file_path))
            pages = []
            for idx, page in enumerate(doc[:60], 1):
                txt = page.get_text("text").strip()
                if txt:
                    pages.append(f"[Page {idx}]\n{txt}")
            if pages:
                return "\n\n".join(pages)[:200_000], False
        except Exception:
            pass
        return (
            f"[PDF uploaded: {file_path.name} ({file_path.stat().st_size} bytes). "
            "Install pypdf or PyMuPDF/Docling for full text extraction.]",
            False,
        )

    return f"[Binary file attached: {file_path.name}, {mime_type}]", False


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _open_url(req: urllib.request.Request, timeout: float):
    host = urllib.parse.urlparse(req.full_url).hostname or ""
    if host in ("127.0.0.1", "localhost", "::1"):
        return _DIRECT_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def run_web_search(query: str, settings: dict[str, Any], max_results: int = 5) -> dict[str, Any]:
    """Execute live web search via SearXNG (configured or XALGV :8080) or DuckDuckGo HTML."""
    searxng = str(settings.get("searxng_url") or "").strip().rstrip("/")
    if not searxng:
        x_sx = str(settings.get("xalgv_searxng_url") or "http://127.0.0.1:8080").strip().rstrip("/")
        if x_sx:
            try:
                probe_req = urllib.request.Request(f"{x_sx}/search?q=test&format=json", headers={"User-Agent": "LocalAgentUI/1.0"})
                with _open_url(probe_req, timeout=1.0) as resp:
                    if resp.status == 200 and b"results" in resp.read(2048):
                        searxng = x_sx
            except Exception:
                pass
    results: list[dict[str, Any]] = []

    if searxng:
        try:
            url = f"{searxng}/search?q={urllib.parse.quote_plus(query)}&format=json"
            req = urllib.request.Request(url, headers={"User-Agent": "LocalAgentUI/1.0"})
            with _open_url(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            for item in (data.get("results") or [])[:max_results]:
                results.append(
                    {
                        "title": item.get("title") or item.get("url") or "Result",
                        "url": item.get("url") or "",
                        "snippet": item.get("content") or "",
                        "source": "SearXNG",
                    }
                )
            return {"ok": True, "engine": "SearXNG", "results": results}
        except Exception as exc:
            return {"ok": False, "engine": "SearXNG", "error": str(exc), "results": []}

    try:
        ddg_url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote_plus(query)}"
        req = urllib.request.Request(
            ddg_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            html_body = resp.read().decode("utf-8", errors="replace")

        if BeautifulSoup is not None:
            soup = BeautifulSoup(html_body, "html.parser")
            for res in soup.select(".result")[:max_results]:
                a_tag = res.select_one(".result__a")
                snip_tag = res.select_one(".result__snippet")
                if not a_tag:
                    continue
                href = str(a_tag.get("href") or "")
                if "uddg=" in href:
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                    href = qs.get("uddg", [href])[0]
                results.append(
                    {
                        "title": a_tag.get_text(" ", strip=True),
                        "url": href,
                        "snippet": snip_tag.get_text(" ", strip=True) if snip_tag else "",
                        "source": "DuckDuckGo",
                    }
                )
        return {"ok": True, "engine": "DuckDuckGo", "results": results}
    except Exception as exc:
        return {"ok": False, "engine": "DuckDuckGo", "error": str(exc), "results": []}


def run_files_rag(
    query: str,
    attached_files: list[dict[str, Any]],
    all_uploaded_files: list[dict[str, Any]],
    workspace_dir: Path,
    top_k: int = 5,
) -> list[dict[str, Any]]:
    """Retrieve relevant chunks from attached files, uploaded library, and workspace docs."""
    tokens = [t for t in re.findall(r"[a-zA-Z0-9_]{2,}", query.lower()) if len(t) > 1]
    scored_chunks: list[tuple[float, dict[str, Any]]] = []
    seen_ids = {f["id"] for f in attached_files}

    def score_text(text: str, filename: str, priority_boost: float) -> list[tuple[float, dict[str, Any]]]:
        if not text:
            return []
        chunk_size = 1100
        overlap = 150
        out: list[tuple[float, dict[str, Any]]] = []
        pos = 0
        chunk_idx = 0
        while pos < len(text):
            chunk = text[pos : pos + chunk_size].strip()
            chunk_idx += 1
            if chunk:
                low = chunk.lower()
                hits = sum(low.count(tok) for tok in tokens) if tokens else 1
                unique_hits = sum(1 for tok in set(tokens) if tok in low) if tokens else 1
                score = priority_boost + unique_hits * 3.0 + min(hits, 10) * 0.5
                if priority_boost > 0 or unique_hits > 0:
                    out.append(
                        (
                            score,
                            {
                                "title": f"{filename} (chunk {chunk_idx})",
                                "url": "",
                                "snippet": chunk[:900],
                                "source": "Files & Knowledge",
                            },
                        )
                    )
            pos += chunk_size - overlap
        return out

    for f in attached_files:
        if not f.get("is_image"):
            scored_chunks.extend(score_text(f.get("extracted_text", ""), f["filename"], priority_boost=20.0))

    for f in all_uploaded_files:
        if f["id"] in seen_ids or f.get("is_image"):
            continue
        scored_chunks.extend(score_text(f.get("extracted_text", ""), f["filename"], priority_boost=0.0))

    # Also inspect small markdown/txt/py files in sandbox_workspace and XALGV/workspace
    for extra_dir in (workspace_dir / "sandbox_workspace", workspace_dir / "XALGV" / "workspace"):
        if extra_dir.exists():
            for p in list(extra_dir.rglob("*"))[:50]:
                if ".xbrowser" in p.parts:
                    continue
                if p.is_file() and p.suffix.lower() in TEXT_EXTENSIONS and p.stat().st_size < 150_000:
                    try:
                        txt = p.read_text(encoding="utf-8", errors="replace")
                        rel = str(p.relative_to(workspace_dir))
                        scored_chunks.extend(score_text(txt, rel, priority_boost=0.0))
                    except Exception:
                        pass

    scored_chunks.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in scored_chunks[:top_k]]


def inspect_urls_for_browser_connector(prompt: str, settings: dict[str, Any]) -> dict[str, Any]:
    """Fetch URL content structure-first and detect login/CAPTCHA handoff requirements."""
    urls = re.findall(r"https?://[^\s<>\"'\)]+", prompt)
    if not urls:
        return {"ok": True, "pages": [], "note": "No URL found in prompt."}

    pages: list[dict[str, Any]] = []
    for url in urls[:2]:
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            )
            with _open_url(req, timeout=8) as resp:
                html_text = resp.read(250_000).decode("utf-8", errors="replace")
            title = url
            body_text = html_text[:3000]
            if BeautifulSoup is not None:
                soup = BeautifulSoup(html_text, "html.parser")
                if soup.title and soup.title.string:
                    title = soup.title.string.strip()
                for tag in soup(["script", "style", "noscript"]):
                    tag.decompose()
                body_text = soup.get_text("\n", strip=True)[:3500]
            lower = html_text.lower()
            handoff = any(
                marker in lower
                for marker in ("captcha", "g-recaptcha", "cf-turnstile", "verify you are human", "type=\"password\"")
            )
            pages.append(
                {
                    "title": title,
                    "url": url,
                    "snippet": body_text[:1500],
                    "human_handoff_required": handoff,
                    "source": "Browser Connector",
                }
            )
        except Exception as exc:
            pages.append(
                {
                    "title": url,
                    "url": url,
                    "snippet": f"Could not fetch page: {exc}",
                    "human_handoff_required": False,
                    "source": "Browser Connector",
                }
            )
    return {"ok": True, "pages": pages}


def classify_command_tier(command: str) -> str:
    """Classify shell command into Section 11 permission tiers."""
    cmd = command.strip().lower()
    if any(k in cmd for k in ("rm ", "del ", "remove-item", "rmdir", "format ", "git reset --hard", "shutdown")):
        return "destructive"
    if any(k in cmd for k in ("curl ", "wget ", "invoke-webrequest", "pip install", "npm install", "git clone")):
        return "network"
    if cmd in ("python --version", "python -v", "node --version", "node -v", "pwd", "ls", "dir") or (
        cmd.startswith(("echo ", "cat ", "type ", "ls ", "dir ", "git status", "git log", "git diff"))
        and ">" not in cmd
    ):
        return "read-only"
    if any(k in cmd for k in (">", ">>", "mkdir", "touch", "python ", "node ", "mv ", "cp ", "copy ", "move ")):
        return "workspace-write"
    return "read-only"


def detect_sandbox_command_in_prompt(prompt: str) -> str | None:
    """Detect explicit command intent when Sandbox Terminal connector is enabled."""
    m = re.search(r"^(?:/run|/cmd|/sh|run command:|execute:)\s*(.+)$", prompt.strip(), re.IGNORECASE | re.DOTALL)
    if m:
        return m.group(1).strip()
    m_code = re.search(r"```(?:bash|sh|powershell|ps1|cmd)\s*\n(.*?)```", prompt, re.IGNORECASE | re.DOTALL)
    if m_code and any(w in prompt.lower() for w in ("run", "execute", "test", "check")):
        return m_code.group(1).strip()
    return None


def execute_sandbox_command(
    command: str,
    workspace_dir: Path,
    settings: dict[str, Any],
    timeout_sec: int = 20,
) -> dict[str, Any]:
    """Run command in XALGV/remote sandbox FastAPI server if configured, else isolated ./sandbox_workspace."""
    sandbox_url = str(settings.get("sandbox_url") or "").strip().rstrip("/")
    if sandbox_url:
        try:
            payload = json.dumps({"command": command, "timeout": timeout_sec}).encode("utf-8")
            req = urllib.request.Request(
                f"{sandbox_url}/exec",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _open_url(req, timeout=timeout_sec + 5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return {
                "ok": data.get("exit_code", 0) == 0,
                "exit_code": data.get("exit_code", 0),
                "stdout": str(data.get("stdout") or "")[:8000],
                "stderr": str(data.get("stderr") or "")[:4000],
                "target": f"Linux Sandbox ({sandbox_url})",
            }
        except Exception as exc:
            return {
                "ok": False,
                "exit_code": -1,
                "stdout": "",
                "stderr": f"Sandbox server unreachable ({sandbox_url}): {exc}",
                "target": sandbox_url,
            }

    xalgv_sandbox_url = str(settings.get("xalgv_sandbox_url") or "").strip().rstrip("/")
    xalgv_token = str(settings.get("xalgv_sandbox_token") or "").strip()
    if xalgv_sandbox_url and xalgv_token:
        try:
            payload = json.dumps({"command": command, "working_dir": "/workspace", "timeout": timeout_sec}).encode("utf-8")
            req = urllib.request.Request(
                f"{xalgv_sandbox_url}/tools/shell",
                data=payload,
                headers={"Content-Type": "application/json", "X-Sandbox-Admin": xalgv_token},
                method="POST",
            )
            with _open_url(req, timeout=timeout_sec + 5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return {
                "ok": bool(data.get("success")),
                "exit_code": data.get("exit_code", 0 if data.get("success") else 1),
                "stdout": str(data.get("output") or "")[:8000],
                "stderr": str(data.get("error") or "")[:4000],
                "target": f"XALGV Sandbox ({xalgv_sandbox_url})",
            }
        except Exception:
            pass

    sandbox_root = workspace_dir / "sandbox_workspace"
    sandbox_root.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(sandbox_root),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "stdout": (proc.stdout or "")[:8000],
            "stderr": (proc.stderr or "")[:4000],
            "target": str(sandbox_root),
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": f"Command timed out after {timeout_sec}s.",
            "target": str(sandbox_root),
        }
    except Exception as exc:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": str(exc),
            "target": str(sandbox_root),
        }
