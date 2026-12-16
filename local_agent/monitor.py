"""Web monitoring: watch a web search or a page on a schedule and report what changed.

This is the "automated web search" mode. A watch is either a search query (answered by the local
SearXNG) or a URL (opened through the sandbox browser, so the same network policy applies). Each
check stores a normalised snapshot, compares it with the previous one and, when something changed,
produces a short unified diff and, optionally, a summary from the local model.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable

MAX_SNAPSHOT_CHARS = 30000
MIN_INTERVAL_MINUTES = 5

Fetcher = Callable[["Watch"], Awaitable[str]]
Summarizer = Callable[[str, str], Awaitable[str]]


def now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Watch:
    kind: str  # "url" or "search"
    target: str  # URL or search query
    interval_minutes: int = 60
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    created: str = field(default_factory=lambda: now().isoformat())
    last_checked: str | None = None
    last_hash: str | None = None
    snapshot: str = ""
    checks: int = 0
    changes: int = 0

    def due(self, moment: datetime | None = None) -> bool:
        if not self.last_checked:
            return True
        return (moment or now()) >= datetime.fromisoformat(self.last_checked) + timedelta(minutes=self.interval_minutes)


@dataclass
class ChangeReport:
    watch_id: str
    target: str
    changed: bool
    first_check: bool
    summary: str = ""
    diff: str = ""
    error: str | None = None
    checked_at: str = field(default_factory=lambda: now().isoformat())


def normalise(text: str) -> str:
    lines = (re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)[:MAX_SNAPSHOT_CHARS]


class WatchStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Watch]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {item["id"]: Watch(**item) for item in raw}

    def save(self, watches: dict[str, Watch]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps([asdict(w) for w in watches.values()], indent=2), encoding="utf-8")
        temporary.replace(self.path)


class WebMonitor:
    def __init__(self, store: WatchStore, fetcher: Fetcher, summarizer: Summarizer | None = None,
                 events_path: Path | None = None) -> None:
        self.store, self.fetcher, self.summarizer = store, fetcher, summarizer
        self.events_path = Path(events_path) if events_path else None

    def add(self, kind: str, target: str, interval_minutes: int = 60) -> Watch:
        if kind not in {"url", "search"}:
            raise ValueError("kind must be 'url' or 'search'")
        if not target.strip():
            raise ValueError("target must not be empty")
        if kind == "url" and not re.match(r"^https?://", target):
            raise ValueError("URL watches need an http(s) URL")
        watch = Watch(kind=kind, target=target.strip(), interval_minutes=max(interval_minutes, MIN_INTERVAL_MINUTES))
        watches = self.store.load()
        watches[watch.id] = watch
        self.store.save(watches)
        return watch

    def remove(self, watch_id: str) -> bool:
        watches = self.store.load()
        removed = watches.pop(watch_id, None) is not None
        self.store.save(watches)
        return removed

    def list(self) -> list[Watch]:
        return sorted(self.store.load().values(), key=lambda w: w.created)

    async def check(self, watch_id: str) -> ChangeReport:
        watches = self.store.load()
        watch = watches[watch_id]
        try:
            fresh = normalise(await self.fetcher(watch))
            if not fresh:
                raise ValueError("The fetch returned no content")
        except Exception as exc:  # A flaky site must not kill the monitor loop or erase the snapshot.
            watch.last_checked = now().isoformat()
            self.store.save(watches)
            return self._record(ChangeReport(watch.id, watch.target, False, False, error=f"{type(exc).__name__}: {exc}"))
        digest = hashlib.sha256(fresh.encode()).hexdigest()
        first = watch.last_hash is None
        changed = not first and digest != watch.last_hash
        diff = ""
        summary = ""
        if changed:
            diff = "\n".join(list(difflib.unified_diff(watch.snapshot.splitlines(), fresh.splitlines(),
                                                       "before", "after", lineterm="", n=1))[:80])
            summary = diff[:600]
            if self.summarizer:
                try:
                    summary = await self.summarizer(watch.target, diff)
                except Exception:
                    pass  # The diff is still reported.
            watch.changes += 1
        watch.checks += 1
        watch.last_checked = now().isoformat()
        watch.last_hash, watch.snapshot = digest, fresh
        self.store.save(watches)
        return self._record(ChangeReport(watch.id, watch.target, changed, first, summary=summary, diff=diff))

    async def run_due(self) -> list[ChangeReport]:
        reports = []
        for watch in self.list():
            if watch.due():
                reports.append(await self.check(watch.id))
        return reports

    async def run_forever(self, poll_seconds: int = 30, on_report: Callable[[ChangeReport], None] | None = None) -> None:
        while True:
            for report in await self.run_due():
                if on_report:
                    on_report(report)
            await asyncio.sleep(poll_seconds)

    def _record(self, report: ChangeReport) -> ChangeReport:
        if self.events_path and (report.changed or report.error):
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            with self.events_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(asdict(report), ensure_ascii=False) + "\n")
        return report


def search_fetcher(searxng_url: str, max_results: int = 8) -> Fetcher:
    """Answer search watches from the local SearXNG instance (blocking client run in a thread)."""
    from local_agent.web_search import SearchRequest, SearxNGClient

    client = SearxNGClient(searxng_url)

    async def fetch(watch: Watch) -> str:
        response = await asyncio.to_thread(client.search, SearchRequest(query=watch.target, max_results=max_results))
        return "\n".join(f"{r.title} | {r.url} | {r.snippet}" for r in response.results)

    return fetch


def browser_fetcher(sandbox) -> Fetcher:
    """Answer URL watches through the sandbox browser, which enforces the network policy."""

    async def fetch(watch: Watch) -> str:
        opened = await sandbox.browser_open(watch.target)
        if not opened.success:
            raise RuntimeError(opened.error or "browser_open failed")
        content = await sandbox.browser_get_content(mode="text")
        if not content.success:
            raise RuntimeError(content.error or "get_content failed")
        return content.output

    return fetch


def combined_fetcher(searxng_url: str, sandbox) -> Fetcher:
    searcher, browser = search_fetcher(searxng_url), browser_fetcher(sandbox)

    async def fetch(watch: Watch) -> str:
        return await (searcher(watch) if watch.kind == "search" else browser(watch))

    return fetch
