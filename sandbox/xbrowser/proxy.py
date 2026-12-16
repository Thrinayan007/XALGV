"""Browser-only egress proxy: validate DNS results and connect to a pinned IP.

TLS stays end-to-end between Chromium and the destination. No certificate
interception, credential logging, or ambient environment proxy configuration.
"""

import asyncio
import re
import socket
from contextlib import suppress
from urllib.parse import urlsplit

from .errors import BrowserError


MAX_TUNNELS = 512        # Modern pages (YouTube, Flipkart) hold hundreds of connections open.
CONNECT_TIMEOUT = 6      # Per address; an unreachable IPv6 route must not eat the whole budget.
HALF_CLOSE_GRACE = 8     # Let the other direction drain after one side finishes.


class EgressProxy:
    def __init__(self, policy, events):
        self.policy = policy
        self.events = events
        self._server = None
        self._tasks = set()

    @property
    def url(self):
        return f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    async def start(self):
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=65536)
        return self.url

    async def stop(self):
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _accept(self, reader, writer):
        if len(self._tasks) >= MAX_TUNNELS:
            with suppress(OSError):
                writer.write(b"HTTP/1.1 503 Service Unavailable\r\nRetry-After: 1\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
            writer.close()
            return
        task = asyncio.current_task()
        self._tasks.add(task)
        upstream = None
        connected = False
        try:
            async with asyncio.timeout(15):
                header = await reader.readuntil(b"\r\n\r\n")
                lines = header.decode("latin1").split("\r\n")
                method, target, version = lines[0].split(" ", 2)
                if version not in {"HTTP/1.0", "HTTP/1.1"}:
                    raise BrowserError("NAVIGATION_DENIED", "Unsupported proxy protocol")
                if method == "CONNECT" and not re.fullmatch(r"(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+):[0-9]+", target):
                    raise BrowserError("NAVIGATION_DENIED", "Invalid CONNECT authority")
                if method != "CONNECT" and urlsplit(target).scheme != "http":
                    raise BrowserError("NAVIGATION_DENIED", "Plain proxy requests require an absolute HTTP URL")
                if any(line.lower().startswith("upgrade:") for line in lines[1:]):
                    raise BrowserError("NAVIGATION_DENIED", "Protocol upgrades are disabled")
                url = f"https://{target}/" if method == "CONNECT" else target
                ips, port = await self.policy.resolve_addresses(url)
                last_error = None
                for ip in ips:  # IPv4 first (see safety.resolve_addresses); each attempt is bounded.
                    try:
                        source, upstream = await asyncio.wait_for(
                            asyncio.open_connection(ip, port, flags=socket.AI_NUMERICHOST), CONNECT_TIMEOUT)
                        break
                    except (OSError, TimeoutError) as exc:
                        last_error = exc
                else:
                    raise ConnectionError(f"Could not connect to {urlsplit(url).hostname}: {last_error or 'no address'}")
                if method == "CONNECT":
                    writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    await writer.drain()
                else:
                    parsed = urlsplit(url)
                    path = parsed.path or "/"
                    if parsed.query:
                        path += "?" + parsed.query
                    clean = []
                    for line in lines[1:]:
                        if not line:
                            continue
                        name = line.split(":", 1)[0].lower()
                        if name not in {"proxy-connection", "proxy-authorization", "connection", "host"}:
                            clean.append(line)
                    clean += [f"Host: {parsed.netloc}", "Connection: close"]
                    upstream.write((f"{method} {path} {version}\r\n" + "\r\n".join(clean) + "\r\n\r\n").encode("latin1"))
                    await upstream.drain()
                connected = True
            # No 15s lifetime cap on active TLS/page transfers; operation deadlines
            # live in the controller. Cleanup closes all tunnels on session stop.
            async def copy(source_reader, destination):
                try:
                    while data := await source_reader.read(65536):
                        destination.write(data)
                        await destination.drain()
                finally:
                    # Propagate EOF so the peer can finish its reply instead of being cut off.
                    with suppress(OSError, RuntimeError):
                        if destination.can_write_eof():
                            destination.write_eof()

            first = asyncio.create_task(copy(reader, upstream))
            second = asyncio.create_task(copy(source, writer))
            try:
                done, pending = await asyncio.wait({first, second}, return_when=asyncio.FIRST_COMPLETED)
                if pending:
                    await asyncio.wait(pending, timeout=HALF_CLOSE_GRACE)
            finally:
                for transfer in (first, second):
                    transfer.cancel()
                await asyncio.gather(first, second, return_exceptions=True)
        except (BrowserError, OSError, ValueError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
            policy_denied = isinstance(exc, BrowserError) and exc.code != "DNS_FAILED"
            if isinstance(exc, BrowserError):
                self.events.append({"type": "navigation_denied", "code": exc.code, "reason": str(exc)})
            else:
                self.events.append({"type": "upstream_failed", "reason": f"{type(exc).__name__}: {exc}"[:300]})
            if not connected:
                # 403 = blocked by policy; 502 = the site could not be reached. Distinct codes let
                # the agent tell "forbidden" from "network trouble" instead of seeing both as offline.
                status = b"403 Forbidden" if policy_denied else b"502 Bad Gateway"
                with suppress(OSError):
                    writer.write(b"HTTP/1.1 " + status + b"\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
        finally:
            for stream in (upstream, writer):
                if stream:
                    stream.close()
                    with suppress(OSError):
                        await stream.wait_closed()
            self._tasks.discard(task)
