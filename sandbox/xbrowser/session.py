"""One explicitly scoped persistent context, serialized at the operation boundary.

The sandbox owns this object. Never share its profile with another process.
No mutating browser action is automatically replayed after a failure.
"""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from collections import deque
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from playwright.async_api import Error as PlaywrightError

from .approvals import ApprovalStore
from .cursor import CURSOR_SCRIPT
from .errors import BrowserError
from .marks import ReferenceRegistry
from .proxy import EgressProxy
from .safety import BrowserPolicy
from .schemas import BrowserResponse
from .tabs import TabRegistry


class BrowserSession:
    def __init__(self, workspace: Path | str = "/workspace", *, scope: str = "default", headless: bool = False):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", scope):
            raise ValueError("scope must contain 1–64 letters, digits, underscores or hyphens")
        self.workspace = Path(workspace).resolve()
        self.profile = self.workspace / ".xbrowser" / scope / "profile"
        self.headless = headless
        self.session_id = uuid.uuid4().hex
        self.generation = 0
        self.tabs = TabRegistry()
        self.references = ReferenceRegistry()
        self.policy = BrowserPolicy()
        self.approvals = ApprovalStore()
        self._approval = None
        self._proxy = None
        self._navigation_error = None
        self.max_tabs = 12
        self.events = deque(maxlen=20)
        self._lock = asyncio.Lock()
        self._playwright = None
        self._context = None
        self._dead = False
        self._restarted = False
        self._profile_lock = None
        self._background_writes = 0
        self.show_cursor = os.environ.get("XBROWSER_CURSOR", "1") != "0"

    def _claim_profile(self):
        if os.name != "posix":
            return
        import fcntl
        owner = (self.profile.parent / "controller.lock").open("a")
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            owner.close()
            raise BrowserError("PROFILE_IN_USE", "Another controller owns this browser scope") from exc
        self._profile_lock = owner
        wanted = os.fsencode(f"--user-data-dir={self.profile}")
        for process in Path("/proc").iterdir():
            if not process.name.isdigit():
                continue
            try:
                if wanted in (process / "cmdline").read_bytes().split(b"\0"):
                    raise BrowserError("PROFILE_IN_USE", "A running Chromium process owns this profile")
            except (OSError, PermissionError):
                continue
        # Only Chromium's ephemeral singleton symlinks are recovered. Cookies,
        # history and all other persistent profile data remain intact.
        for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            link = self.profile / name
            if link.is_symlink():
                link.unlink()

    @property
    def running(self):
        return self._context is not None and not self._dead

    async def _start(self):
        if self.running:
            return
        recovering = self._context is not None
        await self._stop()
        from playwright.async_api import async_playwright

        if not self.profile.resolve().is_relative_to(self.workspace):
            raise BrowserError("INVALID_PROFILE", "Browser profile must remain inside the workspace")
        self.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self._claim_profile()
            self._playwright = await async_playwright().start()
            self._proxy = EgressProxy(self.policy, self.events)
            proxy_url = await self._proxy.start()
            self._context = await self._playwright.chromium.launch_persistent_context(
                str(self.profile), headless=self.headless,
                viewport={"width": 1280, "height": 720},
                accept_downloads=False,
                service_workers="block",
                proxy={"server": proxy_url, "bypass": "<-loopback>"},
                args=["--disable-dev-shm-usage", "--disable-quic", "--disable-background-networking",
                      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                      "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                      "--lang=en-US",
                      "--disable-features=Translate,MediaRouter,OptimizationHints",
                      "--no-first-run", "--no-default-browser-check", "--password-store=basic"],
                locale="en-US",
            )
            await self._context.route("**/*", self._guard_request)
            await self._context.add_init_script("""for (const name of ['RTCPeerConnection','webkitRTCPeerConnection']) {
                Object.defineProperty(globalThis,name,{value:undefined,writable:false,configurable:false});
            }""")
            if self.show_cursor:
                await self._context.add_init_script(CURSOR_SCRIPT)
            await self._context.route_web_socket("**/*", lambda socket: socket.close(code=1008, reason="WebSockets disabled by browser policy"))
            self.generation += 1
            self._dead = False
            self._restarted = recovering
            self._context.on("close", self._on_closed)
            self._context.on("page", self._register_page)
            for page in self._context.pages:
                self._register_page(page)
            if not self._context.pages:
                await self._context.new_page()
        except BaseException:
            await self._stop()
            raise

    async def _guard_request(self, route):
        request = route.request
        approved_write = None
        try:
            await self.policy.resolve(request.url)
            if request.method in {"GET", "HEAD", "OPTIONS"}:
                await route.continue_()
                return
            approval = self._approval
            if approval is not None and approval.take_write(request):
                pass
            elif self._background_write_allowed(request):
                await route.continue_()
                return
            else:
                raise BrowserError("HUMAN_APPROVAL_REQUIRED", "Network write does not match a reviewed submission")
            approved_write = approval
            await self._send_reviewed_write(route)
        except BrowserError as exc:
            if approved_write:
                approved_write.write_error = exc
            self.events.append({"type": "request_denied", "code": exc.code})
            with suppress(PlaywrightError):
                if request.is_navigation_request() and self.tabs.active and request.frame is self.tabs.page().main_frame:
                    self._navigation_error = exc
                    pending = self._approval
                    if pending and pending.armed and pending.network_write is not None:
                        pending.write_error = exc
                        pending.write_finished.set()
            with suppress(PlaywrightError):
                await route.abort("blockedbyclient")
        finally:
            if approved_write:
                approved_write.write_finished.set()

    def _background_write_allowed(self, request) -> bool:
        """Scripted fetch/XHR/beacon writes that are part of normal page operation.

        Never covers top-level form submissions (resource type "document"): those keep the
        reviewed-approval requirement. Sensitive clicks are stopped earlier by guard_target.
        """
        try:
            if request.is_navigation_request():
                return False
            top = request.frame.page.url
        except PlaywrightError:
            return False
        allowed = self.policy.permits_background_write(request.url, request.resource_type, top)
        if allowed:
            self._background_writes += 1
        else:
            self.events.append({"type": "background_write_blocked", "host": urlsplit(request.url).hostname,
                                "mode": self.policy.background_writes})
        return allowed

    async def _send_reviewed_write(self, route):
        request = route.request
        hop_headers = {"connection", "proxy-authorization", "proxy-connection", "host", "content-length",
                       "transfer-encoding", "upgrade", "trailer", "te", "keep-alive"}
        try:
            async with asyncio.timeout(5), httpx.AsyncClient(
                proxy=self._proxy.url, trust_env=False, follow_redirects=False,
            ) as client:
                headers = {key: value for key, value in (await request.all_headers()).items() if key not in hop_headers}
                headers["accept-encoding"] = "identity"
                async with client.stream(request.method, request.url, headers=headers,
                                         content=request.post_data_buffer or b"") as response:
                    if not response.is_success:
                        raise BrowserError("SUBMISSION_UNCERTAIN", f"Reviewed write returned HTTP {response.status_code}; verify the outcome")
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise BrowserError("SUBMISSION_UNCERTAIN", "Reviewed write returned unsupported content encoding")
                    body = bytearray()
                    async for chunk in response.aiter_raw(chunk_size=65536):
                        body.extend(chunk)
                        if len(body) > 8 * 1024 * 1024:
                            raise BrowserError("SUBMISSION_UNCERTAIN", "Reviewed write response exceeded the size limit")
                    headers = {key: value for key, value in response.headers.items()
                               if key not in hop_headers and key not in {"content-encoding", "refresh", "set-cookie"}}
                    cookies = response.headers.get_list("set-cookie")
                    if cookies:
                        headers["set-cookie"] = "\n".join(cookies)
                    await route.fulfill(status=response.status_code, headers=headers, body=bytes(body))
        except (httpx.HTTPError, PlaywrightError, TimeoutError) as exc:
            raise BrowserError("SUBMISSION_UNCERTAIN", "Reviewed write may have reached the server; verify the outcome") from exc

    def _on_closed(self, *_):
        self._dead = True
        self.tabs.clear()

    def _register_page(self, page):
        tab_id = self.tabs.register(page)
        if self.tabs.count > self.max_tabs:
            self.events.append({"type": "tab_limit", "limit": self.max_tabs})
            asyncio.create_task(page.close())
        page.on("framenavigated", lambda *_: self.references.invalidate(tab_id))
        page.on("close", lambda *_: self.references.invalidate(tab_id))
        # Dismiss prompts and confirmations: never approve a site's proposed action.
        page.on("dialog", self._dialog)
        # Interception suppresses native file dialogs; no tool is allowed to set files.
        page.on("filechooser", lambda *_: self.events.append({"type": "upload_blocked"}))
        page.on("pageerror", lambda error: self.events.append({"type": "pageerror", "message": str(error)[:500]}))
        page.on("console", self._console)
        page.on("requestfailed", lambda request: self.events.append({
            "type": "requestfailed", "url": request.url[:500], "message": request.failure,
        }))
        page.on("crash", self._on_crash)

    def _console(self, message):
        if message.type == "error":
            self.events.append({"type": "console", "message": message.text[:500]})

    def _on_crash(self, *_):
        self.events.append({"type": "crash", "generation": self.generation})
        self._dead = True  # Restart before the next action; never replay the interrupted action.

    async def _dialog(self, dialog):
        self.events.append({"type": "dialog", "kind": dialog.type, "message": dialog.message[:500]})
        await dialog.dismiss()

    async def _stop(self):
        await self.references.clear()
        context, playwright = self._context, self._playwright
        self._context = self._playwright = None
        try:
            if context is not None:
                await context.close()
        finally:
            try:
                if playwright is not None:
                    await playwright.stop()
            finally:
                self.tabs.clear()
                self._dead = False
                try:
                    if self._proxy:
                        await self._proxy.stop()
                        self._proxy = None
                finally:
                    if self._profile_lock:
                        self._profile_lock.close()
                        self._profile_lock = None

    @asynccontextmanager
    async def operation(self):
        """Legacy and foundation actions share this exact lock and active page."""
        async with self._lock:
            self._restarted = False
            self._navigation_error = None
            self._approval = None
            await self._start()
            if self.tabs.active is None:
                await self._context.new_page()
            try:
                yield self.tabs.page()
            finally:
                self._approval = None

    @staticmethod
    def validate_url(url: str):
        parsed = urlsplit(url)
        if url == "about:blank":
            return
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise BrowserError("INVALID_URL", "Only HTTP(S) URLs without embedded credentials and about:blank are allowed")

    def artifact_path(self, path: str) -> Path:
        target = Path(path)
        if not target.is_absolute():
            target = self.workspace / target
        target = target.resolve()
        if (not target.is_relative_to(self.workspace) or target.is_relative_to((self.workspace / ".xbrowser").resolve()) or
                target.is_relative_to(self.profile.resolve())):
            raise BrowserError("INVALID_PATH", "Artifacts must stay inside the workspace and outside browser profiles")
        return target

    def screenshot_target(self, path: str | None) -> Path:
        target = self.artifact_path(path or str(Path("screenshots") / f"browser-{uuid.uuid4().hex}.png"))
        if target.suffix.lower() != ".png":
            raise BrowserError("INVALID_PATH", "Screenshots must use a .png extension")
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    async def capture(self, page, *, path=None, full_page=False, selector=None, marks=False, annotations=None) -> Path:
        target = self.screenshot_target(path)
        # Exclusive creation prevents accidental overwrite, including duplicate requests.
        try:
            with target.open("xb") as stream:
                try:
                    if selector:
                        content = await page.locator(selector).screenshot(timeout=5000, type="png")
                    else:
                        content = await page.screenshot(full_page=full_page, type="png", timeout=10000)
                    if marks:
                        import io

                        from PIL import Image, ImageDraw
                        picture = Image.open(io.BytesIO(content)).convert("RGB")
                        draw = ImageDraw.Draw(picture)
                        offset = await page.evaluate("() => [scrollX,scrollY]") if full_page else [0, 0]
                        for item in annotations or []:
                            box = item["bbox"]
                            x, y = box["x"] + offset[0], box["y"] + offset[1]
                            draw.rectangle((x, y, x + box["width"], y + box["height"]), outline="#ffb000", width=2)
                            label = str(item["ref"])
                            draw.rectangle((x, y, x + 8 * len(label) + 5, y + 15), fill="#ffb000")
                            draw.text((x + 2, y + 1), label, fill="black")
                        picture.save(stream, format="PNG")
                    else:
                        stream.write(content)
                except BaseException:
                    stream.close()
                    target.unlink(missing_ok=True)
                    raise
        except FileExistsError as exc:
            raise BrowserError("ARTIFACT_EXISTS", f"Screenshot already exists: {target}") from exc
        return target

    async def describe(self, action: str, *, artifacts=None, evidence=None) -> BrowserResponse:
        tabs = await self.tabs.snapshot()
        data = {"running": self.running, "tabs": [tab.model_dump() for tab in tabs], "events": list(self.events)}
        output = "\n".join(f"{tab.tab_id}{'*' if tab.active else ''}: {tab.title} | {tab.url}" for tab in tabs)
        return BrowserResponse(
            success=True, action=action, output=output, session_id=self.session_id,
            generation=self.generation, tab_id=self.tabs.active, restarted=self._restarted,
            data=data, artifacts=artifacts or [], action_verification=evidence or {},
        )

    async def control(self, action: str) -> BrowserResponse:
        async with self._lock:
            self._restarted = False
            if action == "stop":
                await self._stop()
            elif action == "restart":
                await self._stop()
                await self._start()
                self._restarted = True
            elif action == "start":
                await self._start()
            elif action != "health":
                raise BrowserError("INVALID_ACTION", f"Unknown session action: {action}")
            return await self.describe(f"session_{action}", evidence={"running": self.running})

    async def open(self, url: str, *, new_tab=False, wait_for="load"):
        self.policy.check("open")
        self.validate_url(url)
        async with self.operation() as page:
            return await self._open(page, url, new_tab=new_tab, wait_for=wait_for)

    async def _open(self, page, url: str, *, new_tab=False, wait_for="load"):
        before_url = page.url
        self.validate_url(url)
        if url != "about:blank":
            await self.policy.resolve(url)
        if new_tab:
            if self.tabs.count >= self.max_tabs:
                raise BrowserError("TAB_LIMIT", "Browser tab limit reached")
            page = await self._context.new_page()
        response, warning = await self._goto(page, url, wait_for, before_url)
        if page.url != "about:blank":
            await self.policy.resolve(page.url)
        result = await self.describe("open", evidence={
            "requested_url": url, "final_url": page.url,
            "status": response.status if response else None,
            "host_matches": urlsplit(url).hostname == urlsplit(page.url).hostname,
            "url_changed": page.url != before_url,
        })
        if warning:
            result.data["warning"] = warning
            result.output += "\n" + warning
        if response and response.status >= 400:
            result.success = False
            result.error_code = "HTTP_ERROR"
            result.error = f"Navigation returned HTTP {response.status}"
        return result

    TRANSIENT_NET_ERRORS = ("ERR_TUNNEL_CONNECTION_FAILED", "ERR_CONNECTION_RESET", "ERR_CONNECTION_CLOSED",
                            "ERR_EMPTY_RESPONSE", "ERR_TIMED_OUT", "ERR_NETWORK_CHANGED", "ERR_CONNECTION_TIMED_OUT",
                            "ERR_PROXY_CONNECTION_FAILED", "ERR_SOCKET_NOT_CONNECTED", "ERR_HTTP2_PROTOCOL_ERROR")

    async def _goto(self, page, url: str, wait_for: str, before_url: str):
        """Navigate with bounded retries for transient network errors and a soft load timeout.

        A GET navigation is idempotent, so retrying it is safe (unlike clicks and submissions).
        Heavy pages that commit but never fire `load` in time are returned as usable, with a warning,
        instead of failing with a misleading error.
        """
        last = None
        for attempt in range(3):
            self._navigation_error = None
            try:
                response = await page.goto(url, wait_until=wait_for, timeout=30000)
                return response, None
            except PlaywrightError as exc:
                if self._navigation_error:
                    raise self._navigation_error from None
                message = str(exc)
                last = exc
                committed = page.url not in ("about:blank", before_url) and not page.url.startswith("chrome-error:")
                if "Timeout" in message and (committed or wait_for != "domcontentloaded" and page.url == url):
                    with suppress(PlaywrightError):
                        await page.wait_for_load_state("domcontentloaded", timeout=3000)
                    return None, ("Page did not finish loading within 30s; content may be incomplete. "
                                  "Use observe or wait for specific text.")
                if any(code in message for code in self.TRANSIENT_NET_ERRORS) and attempt < 2:
                    await asyncio.sleep(0.8 * (attempt + 1))
                    continue
                break
        message = str(last)
        recent = [event for event in list(self.events)[-8:] if event.get("type") in {"upstream_failed", "navigation_denied"}]
        detail = f" Proxy detail: {recent[-1].get('reason') or recent[-1].get('code')}." if recent else ""
        if "ERR_NAME_NOT_RESOLVED" in message or any(
                event.get("code") == "DNS_FAILED" for event in recent):
            raise BrowserError("DNS_FAILED", "The site's address could not be resolved. Check the spelling or the sandbox's DNS." + detail) from None
        if any(code in message for code in self.TRANSIENT_NET_ERRORS):
            raise BrowserError("NETWORK_ERROR", "The site could not be reached after 3 attempts." + detail) from None
        raise last

    async def tab_action(self, action: str, *, tab=None, url=None):
        self.policy.check("tabs")
        async with self.operation() as page:
            return await self._tab_action(page, action, tab=tab, url=url)

    async def _tab_action(self, page, action: str, *, tab=None, url=None):
        if url is not None:
            self.validate_url(url)
        if action == "new":
            if self.tabs.count >= self.max_tabs:
                raise BrowserError("TAB_LIMIT", "Browser tab limit reached")
            page = await self._context.new_page()
            if url:
                await self._open(page, url)
        elif action == "switch":
            page = self.tabs.page(tab)
            await page.bring_to_front()
            self.tabs.active = tab
        elif action == "close":
            await self.tabs.page(tab).close()
            if self.tabs.active is not None:
                await self.tabs.page().bring_to_front()
        elif action in {"back", "forward", "reload"}:
            if tab is not None:
                page = self.tabs.page(tab)
                await page.bring_to_front()
                self.tabs.active = tab
            method = {"back": page.go_back, "forward": page.go_forward, "reload": page.reload}[action]
            await method(timeout=30000)
        elif action != "list":
            raise BrowserError("INVALID_ACTION", f"Unknown tab action: {action}")
        return await self.describe(f"tabs_{action}", evidence={"active_tab": self.tabs.active})
