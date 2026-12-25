# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""SSRF-safe URL fetching for job posts (spec 3.5, 7).

A URL typed by a user must never make this server talk to itself, the cloud metadata
service or anything on a private network. So:

- HTTPS only, default port only, no user:password@ in the URL;
- the host is resolved and every address must be public (`is_public`);
- the connection goes to an address that passed the check (pinned in the network
  backend), so a DNS answer that changes between check and connect can't slip
  through (DNS rebinding);
- redirects are followed by hand, at most 2, and each new URL is checked again;
- 8 seconds in total, and a byte cap on the decoded body (a gzip bomb hits the cap).
"""

import functools
import ipaddress
import socket
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import SplitResult, urljoin, urlsplit

from shortlist.common import outside

# httpx and httpcore are imported where they're used, so a new instance serving a
# page that fetches nothing doesn't load them.
if TYPE_CHECKING:
    import httpx

TIMEOUT_S = 8.0
MAX_HTML_BYTES = 4 * 1024 * 1024  # a Zoho Recruit page is 1.8 MB (2026-12-25)
# ATS APIs: Ashby has no single-job endpoint, and a large board's list is ~10 MB
# decoded (1.6 MB gzipped), measured 2026-12-06.
MAX_API_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 2
USER_AGENT = "Mozilla/5.0 (compatible; Shortlist/1.0; job post reader)"

BLOCKED = "We can't open that link. Paste the job text instead."
NOT_HTTPS = "Use an https:// link, or paste the job text instead."
FAILED = "We couldn't load that page. Paste the job text instead."
TOO_BIG = "That page is too large to read. Paste the job text instead."


class FetchError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Fetched:
    url: str  # after redirects
    content_type: str
    body: bytes
    encoding: str | None


# NAT64 (RFC 6052): 64:ff9b::a.b.c.d reaches IPv4 a.b.c.d through a NAT64 gateway.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def is_public(address: str) -> bool:
    """Only globally routable unicast addresses. IPv6 forms that embed an IPv4 address
    (mapped, 6to4, Teredo, NAT64) are judged by the IPv4 address inside."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if embedded is None and ip in _NAT64:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is not None:
            return is_public(str(embedded))
    return ip.is_global and not ip.is_multicast


def _resolve(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def public_addresses(host: str, port: int = 443) -> list[str]:
    """Resolve `host`; refuse if any address is private, local or reserved."""
    try:
        addresses = _resolve(host, port)
    except (OSError, UnicodeError) as exc:
        raise FetchError(FAILED) from exc
    if not addresses or not all(is_public(a) for a in addresses):
        raise FetchError(BLOCKED)
    return addresses


def check_url(url: str) -> SplitResult:
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as exc:
        raise FetchError(BLOCKED) from exc
    if parts.scheme.lower() != "https":
        raise FetchError(NOT_HTTPS)
    if not parts.hostname or parts.username or parts.password:
        raise FetchError(BLOCKED)
    if port not in (None, 443):
        raise FetchError(BLOCKED)
    return parts


@functools.cache
def _public_only_backend() -> type:
    import httpcore

    class PublicOnlyBackend(httpcore.SyncBackend):
        """Resolves, checks and connects in one place: the address connected to is the
        one that was checked. TLS still verifies the certificate against the host name."""

        def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Iterable[Any] | None = None,
        ) -> httpcore.NetworkStream:
            address = public_addresses(host, port)[0]
            return super().connect_tcp(address, port, timeout, local_address, socket_options)

    return PublicOnlyBackend


def client() -> "httpx.Client":
    import httpcore
    import httpx

    transport = httpx.HTTPTransport(retries=0)
    # httpx has no DNS hook; its transport wraps an httpcore pool, which accepts a
    # network backend. test_fetch.py checks this wiring stays in place.
    transport._pool = httpcore.ConnectionPool(
        ssl_context=outside.ssl_context(),  # built once: see common/outside.py
        max_connections=4,
        network_backend=_public_only_backend()(),
    )
    return httpx.Client(transport=transport, follow_redirects=False, trust_env=False)


def fetch(
    url: str,
    *,
    max_bytes: int = MAX_HTML_BYTES,
    accept: str = "text/html",
    timeout: float = TIMEOUT_S,
    check: Callable[[str], None] | None = None,
) -> Fetched:
    """`timeout` (at most TIMEOUT_S) covers the whole fetch, redirects included. `check`
    sees each address before it's opened, redirects too, and raises to refuse one."""
    import httpx

    outside.guard("a job link")
    deadline = time.monotonic() + min(TIMEOUT_S, timeout)
    current = url
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    with client() as http:
        for _ in range(MAX_REDIRECTS + 1):
            parts = check_url(current)
            if check is not None:
                check(current)
            public_addresses(parts.hostname or "", 443)  # early, clear error; connect re-checks
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchError(FAILED)
            try:
                with http.stream(
                    "GET", current, headers=headers, timeout=httpx.Timeout(remaining)
                ) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise FetchError(FAILED, response.status_code)
                        current = urljoin(current, location)
                        continue
                    if response.status_code >= 400:
                        raise FetchError(FAILED, response.status_code)
                    declared = response.headers.get("content-length", "")
                    if declared.isascii() and declared.isdigit() and int(declared) > max_bytes:
                        raise FetchError(TOO_BIG)
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body += chunk
                        if len(body) > max_bytes:
                            raise FetchError(TOO_BIG)
                        if time.monotonic() > deadline:
                            raise FetchError(FAILED)
                    return Fetched(
                        url=str(response.url),
                        content_type=response.headers.get("content-type", "").lower(),
                        body=bytes(body),
                        encoding=response.charset_encoding,
                    )
            except (httpx.HTTPError, httpx.InvalidURL) as exc:  # InvalidURL: a host httpx refuses
                raise FetchError(FAILED) from exc
    raise FetchError(FAILED)  # more than MAX_REDIRECTS redirects
