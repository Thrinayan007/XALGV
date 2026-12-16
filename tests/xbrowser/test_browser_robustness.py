"""Regression tests for the network, scrolling, click and cursor hardening."""

import asyncio
import socket

import pytest
from playwright.async_api import Error as PlaywrightError

from sandbox.xbrowser import safety
from sandbox.xbrowser.controller import execute
from sandbox.xbrowser.errors import BrowserError
from sandbox.xbrowser.safety import BrowserPolicy, site_of
from sandbox.xbrowser.schemas import ClickRequest, ObserveRequest, ScrollRequest
from sandbox.xbrowser import BrowserSession


def make_session(tmp_path, site, mode):
    session = BrowserSession(tmp_path, scope="robust", headless=True)
    port = site.rsplit(":", 1)[1]
    session.policy = BrowserPolicy(local_origins=(f"http://127.0.0.1:{port}", f"http://localhost:{port}"),
                                   background_writes=mode)
    return session


@pytest.fixture
async def same_site(tmp_path, site):
    session = make_session(tmp_path, site, "same-site")
    yield session
    await session.control("stop")


@pytest.fixture
async def any_site(tmp_path, site):
    session = make_session(tmp_path, site, "any")
    yield session
    await session.control("stop")


FETCH_POST = """async url => { try { const r = await fetch(url, {method:'POST', body:'x', mode:'no-cors'}); return 'sent:' + r.status; }
                               catch (e) { return 'blocked'; } }"""


# ── Network policy ─────────────────────────────────────────────────────────────

def test_site_of_groups_hosts_like_a_registrable_domain():
    assert site_of("www.youtube.com") == "youtube.com"
    assert site_of("2.rome.api.flipkart.com") == "flipkart.com"
    assert site_of("shop.example.co.uk") == "example.co.uk"
    assert site_of("localhost") == "localhost"
    assert site_of("127.0.0.1") == "127.0.0.1"
    assert site_of("evil-youtube.com") != site_of("youtube.com")


def test_invalid_background_write_mode_is_rejected():
    with pytest.raises(ValueError):
        BrowserPolicy(background_writes="everything")


def test_environment_default_allows_same_site_page_scripts(monkeypatch):
    monkeypatch.delenv("XBROWSER_BACKGROUND_WRITES", raising=False)
    assert BrowserPolicy.from_env().background_writes == "same-site"
    monkeypatch.setenv("XBROWSER_BACKGROUND_WRITES", "deny")
    assert BrowserPolicy.from_env().background_writes == "deny"
    assert BrowserPolicy().background_writes == "deny"  # strict library default


def test_policy_decision_table():
    policy = BrowserPolicy(background_writes="same-site")
    assert policy.permits_background_write("https://www.youtube.com/youtubei/v1/search", "fetch", "https://www.youtube.com/")
    assert policy.permits_background_write("https://api.flipkart.com/x", "xhr", "https://www.flipkart.com/")
    assert not policy.permits_background_write("https://tracker.example/x", "fetch", "https://www.youtube.com/")
    assert not policy.permits_background_write("https://www.youtube.com/x", "document", "https://www.youtube.com/")
    assert BrowserPolicy(background_writes="any").permits_background_write("https://other.test/x", "fetch", "https://a.test/")
    assert not BrowserPolicy(background_writes="deny").permits_background_write("https://a.test/x", "fetch", "https://a.test/")


async def test_same_site_scripted_post_is_allowed_and_cross_site_is_not(same_site, site):
    await same_site.open(f"{site}/first.html")
    port = site.rsplit(":", 1)[1]
    async with same_site.operation() as page:
        assert (await page.evaluate(FETCH_POST, f"{site}/api")).startswith("sent:")
        assert await page.evaluate(FETCH_POST, f"http://localhost:{port}/api") == "blocked"
    assert any(event.get("type") == "background_write_blocked" for event in same_site.events)


async def test_any_mode_allows_cross_site_but_still_blocks_form_navigation(any_site, site):
    port = site.rsplit(":", 1)[1]
    await any_site.open(f"{site}/first.html")
    async with any_site.operation() as page:
        assert (await page.evaluate(FETCH_POST, f"http://localhost:{port}/api")).startswith("sent:")
        await page.set_content('<form id=f method=post action="/submitted"><input name=a value=1></form>')
        with pytest.raises(PlaywrightError):
            await page.evaluate("document.getElementById('f').submit()")
            await page.wait_for_url("**/submitted", timeout=2000)
    assert any(event.get("code") == "HUMAN_APPROVAL_REQUIRED" for event in any_site.events)


async def test_dns_answers_are_cached_and_coalesced(monkeypatch):
    calls = []

    async def addresses(host, port, **kwargs):
        calls.append(host)
        await asyncio.sleep(0.05)
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:4700:4700::1111", port, 0, 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", addresses)
    safety._dns_cache.clear()
    policy = BrowserPolicy()
    results = await asyncio.gather(*[policy.resolve_addresses("https://cache-test.example/") for _ in range(6)])
    await policy.resolve_addresses("https://cache-test.example/x")
    assert len(calls) == 1
    assert results[0][0][0] == "1.1.1.1"  # IPv4 is tried first


async def test_dns_failure_is_retried_once_and_reported_distinctly(monkeypatch):
    attempts = []

    async def failing(host, port, **kwargs):
        attempts.append(host)
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", failing)
    safety._dns_cache.clear()
    with pytest.raises(BrowserError) as error:
        await BrowserPolicy().resolve_addresses("https://does-not-exist.example/")
    assert error.value.code == "DNS_FAILED" and len(attempts) == 2


class FlakyPage:
    url = "about:blank"

    def __init__(self, failures, final_url="https://ok.example/"):
        self.failures, self.final_url, self.calls = list(failures), final_url, 0

    async def goto(self, url, **kwargs):
        self.calls += 1
        if self.failures:
            raise PlaywrightError(self.failures.pop(0))
        self.url = self.final_url
        return type("Response", (), {"status": 200})()

    async def wait_for_load_state(self, *args, **kwargs):
        return None


async def test_navigation_retries_transient_errors_then_succeeds(tmp_path):
    session = BrowserSession(tmp_path, scope="x", headless=True)
    page = FlakyPage(["net::ERR_TUNNEL_CONNECTION_FAILED at https://ok.example/", "net::ERR_CONNECTION_RESET"])
    response, warning = await session._goto(page, "https://ok.example/", "load", "about:blank")
    assert response.status == 200 and warning is None and page.calls == 3


async def test_navigation_gives_up_with_a_clear_network_error(tmp_path):
    session = BrowserSession(tmp_path, scope="x", headless=True)
    page = FlakyPage(["net::ERR_TUNNEL_CONNECTION_FAILED"] * 3)
    with pytest.raises(BrowserError) as error:
        await session._goto(page, "https://ok.example/", "load", "about:blank")
    assert error.value.code == "NETWORK_ERROR" and page.calls == 3


async def test_slow_page_that_committed_returns_a_warning_not_a_failure(tmp_path):
    session = BrowserSession(tmp_path, scope="x", headless=True)

    class SlowPage(FlakyPage):
        async def goto(self, url, **kwargs):
            self.url = "https://slow.example/"
            raise PlaywrightError("Timeout 30000ms exceeded.")

    response, warning = await session._goto(SlowPage([]), "https://slow.example/", "load", "about:blank")
    assert response is None and "did not finish loading" in warning


# ── Scrolling ──────────────────────────────────────────────────────────────────

async def test_wheel_scrolls_the_pane_under_the_pointer_and_fires_wheel_events(browser, site):
    await browser.open(f"{site}/scroll.html")
    result = await execute(browser, "scroll", ScrollRequest(direction="down", pixels=300, wait_ms=0))
    evidence = result.action_verification
    assert result.success and evidence["moved"] and evidence["method"] == "wheel"
    assert evidence["surface"] == "container" and evidence["position"][1] == 300
    async with browser.operation() as page:
        assert await page.evaluate("window.wheelEvents") >= 1
        assert await page.evaluate("scrollY") == 0  # Only the feed moved, not the document.


async def test_document_scroll_reaches_bottom_and_top_with_edge_flags(browser, site):
    await browser.open(f"{site}/doc_scroll.html")
    down = await execute(browser, "scroll", ScrollRequest(direction="down", pixels=2500, wait_ms=0))
    assert down.action_verification["position"][1] == 2500 and not down.action_verification["at_bottom"]
    bottom = await execute(browser, "scroll", ScrollRequest(direction="bottom", wait_ms=0))
    assert bottom.action_verification["at_bottom"] and bottom.action_verification["moved"]
    stalled = await execute(browser, "scroll", ScrollRequest(direction="down", pixels=300, wait_ms=0))
    assert stalled.success and not stalled.action_verification["moved"]
    top = await execute(browser, "scroll", ScrollRequest(direction="top", wait_ms=0))
    assert top.action_verification["at_top"]


async def test_scroll_falls_back_when_the_page_cancels_wheel_events(browser, site):
    await browser.open(f"{site}/swallow_wheel.html")
    result = await execute(browser, "scroll", ScrollRequest(direction="down", pixels=400, wait_ms=0))
    assert result.success and result.action_verification["moved"]
    assert result.action_verification["method"] == "script_fallback"


async def test_scroll_into_view_centres_an_element(browser, site):
    await browser.open(f"{site}/doc_scroll.html")
    result = await execute(browser, "scroll", ScrollRequest(selector="#b", into_view=True, wait_ms=0))
    assert result.success and result.action_verification["into_view"]
    async with browser.operation() as page:
        box = await page.locator("#b").bounding_box()
        assert 0 <= box["y"] <= 720


# ── Click robustness and cursor ───────────────────────────────────────────────

async def test_click_scrolls_a_far_button_into_view_first(browser, site):
    await browser.open(f"{site}/doc_scroll.html")
    result = await execute(browser, "click", ClickRequest(selector="#b"))
    assert result.success and result.action_verification["click_method"] == "pointer"
    async with browser.operation() as page:
        assert await page.title() == "clicked-below-fold"


async def test_click_hovers_before_clicking(browser, site):
    await browser.open(f"{site}/hover.html")
    result = await execute(browser, "click", ClickRequest(selector="#hover"))
    assert result.success
    async with browser.operation() as page:
        assert await page.evaluate("window.hovered") is True and await page.title() == "hover-clicked"


async def test_click_recovers_when_a_transparent_overlay_intercepts_the_pointer(browser, site):
    await browser.open(f"{site}/covered.html")
    result = await execute(browser, "click", ClickRequest(selector="#target"))
    assert result.success, result.error
    assert result.action_verification["click_method"] == "dom"
    async with browser.operation() as page:
        assert await page.title() == "target-clicked"


async def test_click_does_not_dom_click_a_disabled_button(browser, site):
    await browser.open(f"{site}/covered.html")
    async with browser.operation() as page:
        await page.evaluate("document.getElementById('target').disabled = true")
    result = await execute(browser, "click", ClickRequest(selector="#target"))
    assert not result.success
    async with browser.operation() as page:
        assert await page.title() == "Covered button"


async def test_cursor_overlay_tracks_the_pointer_without_becoming_a_target(browser, site):
    await browser.open(f"{site}/hover.html")
    await execute(browser, "click", ClickRequest(selector="#hover"))
    async with browser.operation() as page:
        x, y = await page.evaluate("window.__xalgvPointer")
        box = await page.locator("#hover").bounding_box()
        assert abs(x - (box["x"] + box["width"] / 2)) < 2 and abs(y - (box["y"] + box["height"] / 2)) < 2
        assert await page.evaluate("document.elementFromPoint(%f, %f).id" % (x, y)) == "hover"
    observed = await execute(browser, "observe", ObserveRequest())
    assert observed.success and "data-xbrowser-ignore" not in observed.output
    assert all(item.get("role") != "generic" or item.get("name") != "" for item in observed.data["elements"])


async def test_cursor_overlay_works_under_trusted_types(browser, site):
    await browser.open(f"{site}/trusted_types.html")
    async with browser.operation() as page:
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.mouse.move(120, 130)
        assert await page.evaluate("window.__xalgvPointer") == [120, 130]
    assert not errors


async def test_cursor_can_be_disabled(tmp_path, site, monkeypatch):
    monkeypatch.setenv("XBROWSER_CURSOR", "0")
    session = make_session(tmp_path, site, "deny")
    try:
        await session.open(f"{site}/hover.html")
        async with session.operation() as page:
            await page.mouse.move(50, 50)
            assert await page.evaluate("window.__xalgvPointer === undefined")
    finally:
        await session.control("stop")
