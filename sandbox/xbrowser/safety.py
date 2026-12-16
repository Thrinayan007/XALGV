"""Sandbox-owned capabilities. Request bodies cannot grant additional authority."""

import asyncio
import ipaddress
import os
import socket
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .errors import BrowserError

CORE_ACTIONS = frozenset({"open", "observe", "click", "type", "press", "scroll", "tabs", "wait", "screenshot"})

# Page scripts (YouTube, Flipkart, any SPA) use POST for plain reads such as search and
# config calls. Blocking them makes sites render their own "You're offline" page.
#   deny      - every non-GET request needs a reviewed approval (strictest)
#   same-site - scripted fetch/XHR/beacon writes are allowed to the page's own site (sandbox default)
#   any       - scripted fetch/XHR/beacon writes are allowed to any public destination
# Top-level form submissions and sensitive clicks always need an approval, whatever the mode.
BACKGROUND_WRITE_MODES = ("deny", "same-site", "any")
BACKGROUND_RESOURCE_TYPES = frozenset({"xhr", "fetch", "ping", "other"})

_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "edu", "ac", "or", "ne", "go", "gob", "nic", "res"}


def site_of(host: str) -> str:
    """Approximate registrable domain (eTLD+1) without a public-suffix list."""
    host = (host or "").lower().rstrip(".")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    if len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL and len(labels) >= 3:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


# Short-lived DNS cache. A single YouTube page issues hundreds of requests; resolving each
# one separately (and again in the proxy) made loads slow and flaky. Every use is still
# validated against the public-address rules, and the proxy connects to a pinned IP.
_DNS_TTL = 60.0
_DNS_MAX = 2048
_dns_cache: dict[tuple[str, int], tuple[float, list[str]]] = {}
_dns_inflight: dict[tuple[str, int], "asyncio.Future[list[str]]"] = {}


def public_address(value):
    address = ipaddress.ip_address(value)
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        embedded = address.ipv4_mapped or address.sixtofour
        if address in ipaddress.ip_network("64:ff9b::/96"):
            embedded = ipaddress.IPv4Address(int(address) & 0xffffffff)
        if embedded and not public_address(str(embedded)):
            return False
        if address.teredo and not all(public_address(str(item)) for item in address.teredo):
            return False
    return True


@dataclass(frozen=True)
class BrowserPolicy:
    allowed_actions: frozenset[str] = field(default_factory=lambda: CORE_ACTIONS)
    allowed_domains: tuple[str, ...] = ()
    denied_domains: tuple[str, ...] = ()
    local_origins: tuple[str, ...] = ()  # Trusted, exact fixture/service exceptions; never supplied by the model.
    review_interactions: bool = False
    background_writes: str = "deny"  # Library default is strict; the sandbox server uses from_env().

    def __post_init__(self):
        if self.background_writes not in BACKGROUND_WRITE_MODES:
            raise ValueError(f"background_writes must be one of {BACKGROUND_WRITE_MODES}")

    @classmethod
    def from_env(cls):
        def values(name):
            return tuple(item.strip() for item in os.environ.get(name, "").split(",") if item.strip())
        origins = []
        for origin in values("XBROWSER_LOCAL_ORIGINS"):
            parsed = urlsplit(origin)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
                raise ValueError("XBROWSER_LOCAL_ORIGINS must contain exact HTTP(S) origins")
            host = parsed.hostname.lower()
            if host != "localhost":
                try:
                    ipaddress.ip_address(host)
                except ValueError as exc:
                    raise ValueError("Local exceptions require localhost or a literal IP address") from exc
            origins.append(f"{parsed.scheme}://{'['+host+']' if ':' in host else host}:{parsed.port or (443 if parsed.scheme == 'https' else 80)}")
        return cls(
            allowed_actions=frozenset(values("XBROWSER_ALLOWED_ACTIONS")) if "XBROWSER_ALLOWED_ACTIONS" in os.environ else CORE_ACTIONS,
            allowed_domains=values("XBROWSER_ALLOWED_DOMAINS"), denied_domains=values("XBROWSER_DENIED_DOMAINS"),
            local_origins=tuple(origins),
            review_interactions=os.environ.get("XBROWSER_REVIEW_INTERACTIONS") == "1",
            background_writes=os.environ.get("XBROWSER_BACKGROUND_WRITES", "same-site").strip().lower() or "same-site",
        )

    def permits_background_write(self, request_url: str, resource_type: str, top_url: str | None) -> bool:
        """May a page script send this non-GET request without a reviewed approval?"""
        if resource_type not in BACKGROUND_RESOURCE_TYPES or self.background_writes == "deny":
            return False
        if self.background_writes == "any":
            return True
        try:
            target = urlsplit(request_url).hostname
            origin = urlsplit(top_url or "").hostname
        except ValueError:
            return False
        return bool(target and origin and site_of(target) == site_of(origin))

    def check(self, action: str):
        if action not in self.allowed_actions:
            raise BrowserError("ACTION_DENIED", f"Browser action disabled by sandbox policy: {action}")

    def destination(self, url: str) -> tuple[str, int, bool]:
        try:
            parsed = urlsplit(url)
            host = (parsed.hostname or "").rstrip(".").encode("idna").decode().lower()
            port = parsed.port
        except (ValueError, UnicodeError) as exc:
            raise BrowserError("NAVIGATION_DENIED", "Malformed destination authority") from exc
        if parsed.scheme not in {"http", "https", "ws", "wss"} or not parsed.hostname or parsed.username or parsed.password:
            raise BrowserError("NAVIGATION_DENIED", "Only HTTP(S) destinations without embedded credentials are allowed")
        if not host or "%" in host or port == 0:
            raise BrowserError("NAVIGATION_DENIED", "Scoped network addresses are forbidden")
        port = port or (443 if parsed.scheme in {"https", "wss"} else 80)
        scheme = {"ws": "http", "wss": "https"}.get(parsed.scheme, parsed.scheme)
        origin = f"{scheme}://{'[' + host + ']' if ':' in host else host}:{port}"
        local = origin in self.local_origins

        def matches(pattern):
            pattern = pattern.lower().rstrip(".")
            return host == pattern or (pattern.startswith("*.") and host.endswith(pattern[1:]) and host != pattern[2:])

        if any(matches(pattern) for pattern in self.denied_domains):
            raise BrowserError("NAVIGATION_DENIED", "Destination is blocked by domain policy")
        if self.allowed_domains and not any(matches(pattern) for pattern in self.allowed_domains) and not local:
            raise BrowserError("NAVIGATION_DENIED", "Destination is outside the domain allowlist")
        if not local and port not in {80, 443}:
            raise BrowserError("NAVIGATION_DENIED", "Destination port is not permitted")
        return host, port, local

    async def resolve(self, url: str) -> tuple[str, int]:
        ips, port = await self.resolve_addresses(url)
        return ips[0], port

    async def resolve_addresses(self, url: str) -> tuple[list[str], int]:
        host, port, local = self.destination(url)
        ips = await _lookup(host, port)
        if not ips or (not local and any(not public_address(address) for address in ips)) or (
            local and host == "localhost" and any(not ipaddress.ip_address(address).is_loopback for address in ips)
        ):
            raise BrowserError("NAVIGATION_DENIED", "Private, loopback, reserved and metadata addresses are forbidden")
        # The proxy connects to one of these literal IPs, never re-resolving the hostname.
        # IPv4 first: containers commonly have no IPv6 route and would stall on AAAA answers.
        return sorted(ips, key=lambda value: ":" in value), port


async def _lookup(host: str, port: int) -> list[str]:
    key = (host, port)
    now = time.monotonic()
    cached = _dns_cache.get(key)
    if cached and cached[0] > now:
        return list(cached[1])
    pending = _dns_inflight.get(key)
    if pending is not None:  # Coalesce concurrent lookups for the same host.
        return list(await asyncio.shield(pending))
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    _dns_inflight[key] = future
    try:
        try:
            last_error = None
            for attempt in range(2):  # One retry: Docker's embedded resolver drops the odd query.
                try:
                    addresses = await asyncio.wait_for(loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), 5)
                    break
                except (OSError, TimeoutError) as exc:
                    last_error = exc
            else:
                raise BrowserError("DNS_FAILED", "Destination could not be resolved") from last_error
        except BaseException as exc:
            if not future.done():
                if isinstance(exc, asyncio.CancelledError):
                    future.cancel()
                else:
                    future.set_exception(exc)
                    future.exception()  # Mark retrieved so un-awaited futures do not log warnings.
            raise
        ips = list(dict.fromkeys(item[4][0] for item in addresses))
        if len(_dns_cache) >= _DNS_MAX:
            _dns_cache.clear()
        _dns_cache[key] = (now + _DNS_TTL, ips)
        future.set_result(ips)
        return list(ips)
    finally:
        _dns_inflight.pop(key, None)
