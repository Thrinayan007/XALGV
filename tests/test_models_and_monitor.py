"""Model discovery consent and web-monitor change detection."""

import httpx
import pytest

from local_agent.config import AgentConfig
from local_agent.model_discovery import (ConsentRequired, InstalledModel, ModelConsent, choose_for_role,
                                         installed_models, resolve_roles)
from local_agent.monitor import Watch, WatchStore, WebMonitor, normalise

TAGS = {"models": [
    {"name": "llama3.2:3b", "size": 2_000_000_000, "details": {"parameter_size": "3B", "quantization_level": "Q4_K_M", "family": "llama"}},
    {"name": "qwen3:8b", "size": 5_200_000_000, "details": {"parameter_size": "8B", "family": "qwen3"}},
    {"name": "nomic-embed-text:latest", "size": 274_000_000, "details": {"family": "nomic-bert"}},
    {"name": "qwen2.5vl:7b", "size": 6_000_000_000, "details": {"family": "qwen25vl"}},
]}


@pytest.fixture
def config(tmp_path):
    return AgentConfig(data_dir=tmp_path / "data", workspace_dir=tmp_path / "ws", db_path=tmp_path / "db", trace_dir=tmp_path / "t")


def mock_client():
    return httpx.AsyncClient(base_url="http://ollama", transport=httpx.MockTransport(lambda request: httpx.Response(200, json=TAGS)))


async def test_listing_models_requires_consent_and_never_queries_without_it(config):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=TAGS)

    client = httpx.AsyncClient(base_url="http://ollama", transport=httpx.MockTransport(handler))
    with pytest.raises(ConsentRequired):
        await installed_models(config, client=client)
    assert calls == []
    ModelConsent(config.data_dir).grant()
    assert len(await installed_models(config, client=client)) == 4 and calls
    ModelConsent(config.data_dir).revoke()
    with pytest.raises(ConsentRequired):
        await installed_models(config, client=client)


async def test_roles_fall_back_to_installed_models_by_kind(config):
    ModelConsent(config.data_dir).grant()
    installed = await installed_models(config, client=mock_client())
    changes = resolve_roles(config, installed)
    assert config.model_roles["planner"].model == "qwen3:8b"
    assert config.model_roles["embed"].model == "nomic-embed-text:latest"
    assert config.model_roles["vision"].model == "qwen2.5vl:7b"
    assert set(changes) == {"planner", "executor", "router", "vision", "embed", "translate"}


def test_installed_roles_are_left_alone(config):
    installed = [InstalledModel("qwen3.5:9b"), InstalledModel("bge-m3:latest")]
    assert resolve_roles(config, installed) == {}


def test_no_candidates_means_no_change(config):
    assert choose_for_role("planner", [InstalledModel("bge-m3")]) is None


# ── monitor ──

class Feed:
    def __init__(self, *pages):
        self.pages = list(pages)

    async def __call__(self, watch):
        page = self.pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page


def monitor_for(tmp_path, feed, summarizer=None):
    return WebMonitor(WatchStore(tmp_path / "m.json"), feed, summarizer, events_path=tmp_path / "events.jsonl")


async def test_first_check_is_a_baseline_then_changes_are_detected(tmp_path):
    monitor = monitor_for(tmp_path, Feed("Price  10\nStock yes", "Price 10\nStock yes", "Price 12\nStock yes"))
    watch = monitor.add("url", "https://shop.example/item", 60)
    first = await monitor.check(watch.id)
    assert first.first_check and not first.changed
    assert not (await monitor.check(watch.id)).changed  # Whitespace-only differences are ignored.
    third = await monitor.check(watch.id)
    assert third.changed and "-Price 10" in third.diff and "+Price 12" in third.diff
    assert monitor.list()[0].changes == 1 and (tmp_path / "events.jsonl").read_text().count("CHANGED") == 0
    assert '"changed": true' in (tmp_path / "events.jsonl").read_text()


async def test_summarizer_is_used_and_its_failure_falls_back_to_the_diff(tmp_path):
    async def good(target, diff):
        return "Price went up"

    async def bad(target, diff):
        raise RuntimeError("model offline")

    for summarizer, expected in ((good, "Price went up"), (bad, "+b")):
        monitor = monitor_for(tmp_path / expected[:3], Feed("a", "b"), summarizer)
        watch = monitor.add("search", "ollama news")
        await monitor.check(watch.id)
        assert expected in (await monitor.check(watch.id)).summary


async def test_fetch_errors_keep_the_snapshot(tmp_path):
    monitor = monitor_for(tmp_path, Feed("page one", RuntimeError("timeout"), "page one"))
    watch = monitor.add("url", "https://a.example/")
    await monitor.check(watch.id)
    failed = await monitor.check(watch.id)
    assert failed.error and "timeout" in failed.error
    assert not (await monitor.check(watch.id)).changed  # Baseline survived the failure.


async def test_only_due_watches_run_and_validation(tmp_path):
    monitor = monitor_for(tmp_path, Feed("x", "y"))
    first = monitor.add("search", "q", 1)  # Interval is clamped to the 5 minute floor.
    assert first.interval_minutes == 5
    assert len(await monitor.run_due()) == 1
    assert await monitor.run_due() == []  # Not due again yet.
    with pytest.raises(ValueError):
        monitor.add("url", "ftp://x")
    with pytest.raises(ValueError):
        monitor.add("rss", "x")
    assert monitor.remove(first.id) and not monitor.list()


def test_normalise_collapses_whitespace():
    assert normalise("  a   b \n\n c\t") == "a b\nc"
