# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""SSRF-safe fetching (spec 3.5, 7, 9): private addresses, redirects to them, size and
scheme limits, and that the connection goes to the address that was checked.

DNS is replaced with a table, and HTTP with respx, so nothing leaves the machine.
"""

import socket
from typing import Any

import httpcore
import httpx
import pytest
import respx

from shortlist.common import outside
from shortlist.jobs import fetch

PUBLIC = "93.184.216.34"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.10",
        "169.254.169.254",  # cloud metadata
        "100.64.0.1",  # carrier-grade NAT
        "0.0.0.0",  # noqa: S104 (it's the input being refused)
        "255.255.255.255",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",  # IPv4-mapped
        "::ffff:10.0.0.1",
        "2002:7f00:1::1",  # 6to4 around 127.0.0.1
        "2001:0:4136:e378:8000:63bf:80ff:fffe",  # Teredo around 127.0.0.1
        "64:ff9b::7f00:1",  # NAT64 around 127.0.0.1
        "64:ff9b::a9fe:a9fe",  # NAT64 around the cloud metadata address
        "not-an-address",
    ],
)
def test_private_and_special_addresses_are_refused(address: str) -> None:
    assert not fetch.is_public(address)


@pytest.mark.parametrize("address", ["8.8.8.8", PUBLIC, "2606:4700:4700::1111", "64:ff9b::808:808"])
def test_public_addresses_are_allowed(address: str) -> None:
    assert fetch.is_public(address)


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://jobs.example.com/1", fetch.NOT_HTTPS),
        ("ftp://jobs.example.com/1", fetch.NOT_HTTPS),
        ("https://user:pw@jobs.example.com/1", fetch.BLOCKED),
        ("https://jobs.example.com:8443/1", fetch.BLOCKED),
        ("https:///no-host", fetch.BLOCKED),
        ("https://jobs.example.com:99999/", fetch.BLOCKED),
    ],
)
def test_bad_urls_are_refused(url: str, message: str) -> None:
    with pytest.raises(fetch.FetchError) as caught:
        fetch.check_url(url)
    assert caught.value.message == message


def test_the_default_port_is_fine() -> None:
    assert fetch.check_url("https://jobs.example.com:443/1").hostname == "jobs.example.com"


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    table = {
        "jobs.example.com": [PUBLIC],
        "other.example.com": ["93.184.216.35"],
        "evil.example.com": ["10.0.0.7"],
        "mixed.example.com": [PUBLIC, "127.0.0.1"],
    }

    def resolve(host: str, port: int) -> list[str]:
        if host not in table:
            raise socket.gaierror("no such host")
        return table[host]

    monkeypatch.setattr(fetch, "_resolve", resolve)
    return table


@pytest.mark.parametrize(
    ("host", "message"),
    [
        ("evil.example.com", fetch.BLOCKED),
        ("mixed.example.com", fetch.BLOCKED),
        ("nope.example", fetch.FAILED),
    ],
)
def test_hosts_with_any_private_address_are_refused(
    dns: dict[str, list[str]], host: str, message: str
) -> None:
    with pytest.raises(fetch.FetchError) as caught:
        fetch.public_addresses(host)
    assert caught.value.message == message


@respx.mock
def test_a_page_is_fetched(dns: dict[str, list[str]]) -> None:
    respx.get("https://jobs.example.com/j/1").respond(
        200, html="<p>Hello</p>", headers={"content-type": "text/html; charset=utf-8"}
    )
    got = fetch.fetch("https://jobs.example.com/j/1")
    assert got.body == b"<p>Hello</p>" and got.content_type.startswith("text/html")
    assert got.encoding == "utf-8" and got.url == "https://jobs.example.com/j/1"


@respx.mock
def test_redirects_are_followed_and_each_one_is_checked(dns: dict[str, list[str]]) -> None:
    respx.get("https://jobs.example.com/a").respond(302, headers={"location": "/b"})
    respx.get("https://jobs.example.com/b").respond(
        301, headers={"location": "https://other.example.com/c"}
    )
    respx.get("https://other.example.com/c").respond(200, text="ok")
    assert fetch.fetch("https://jobs.example.com/a").url == "https://other.example.com/c"


@respx.mock
def test_a_redirect_to_a_private_address_is_blocked(dns: dict[str, list[str]]) -> None:
    respx.get("https://jobs.example.com/a").respond(
        302, headers={"location": "https://evil.example.com/admin"}
    )
    inside = respx.get("https://evil.example.com/admin").respond(200, text="secrets")
    with pytest.raises(fetch.FetchError) as caught:
        fetch.fetch("https://jobs.example.com/a")
    assert caught.value.message == fetch.BLOCKED
    assert not inside.called


@respx.mock
def test_a_redirect_to_plain_http_is_refused(dns: dict[str, list[str]]) -> None:
    respx.get("https://jobs.example.com/a").respond(
        302, headers={"location": "http://jobs.example.com/a"}
    )
    with pytest.raises(fetch.FetchError) as caught:
        fetch.fetch("https://jobs.example.com/a")
    assert caught.value.message == fetch.NOT_HTTPS


@respx.mock
def test_more_than_two_redirects_fail(dns: dict[str, list[str]]) -> None:
    for i in range(3):
        respx.get(f"https://jobs.example.com/{i}").respond(302, headers={"location": f"/{i + 1}"})
    respx.get("https://jobs.example.com/3").respond(200, text="too far")
    with pytest.raises(fetch.FetchError) as caught:
        fetch.fetch("https://jobs.example.com/0")
    assert caught.value.message == fetch.FAILED


@respx.mock
def test_a_declared_size_over_the_cap_stops_before_reading(dns: dict[str, list[str]]) -> None:
    respx.get("https://jobs.example.com/big").respond(
        200, content=b"x", headers={"content-length": str(fetch.MAX_HTML_BYTES + 1)}
    )
    with pytest.raises(fetch.FetchError) as caught:
        fetch.fetch("https://jobs.example.com/big")
    assert caught.value.message == fetch.TOO_BIG


@respx.mock
def test_the_cap_applies_to_the_bytes_actually_read(dns: dict[str, list[str]]) -> None:
    respx.get("https://jobs.example.com/big").respond(200, content=b"x" * 11)
    with pytest.raises(fetch.FetchError) as caught:
        fetch.fetch("https://jobs.example.com/big", max_bytes=10)
    assert caught.value.message == fetch.TOO_BIG


@respx.mock
@pytest.mark.parametrize("status", [404, 500])
def test_error_statuses_carry_the_status(dns: dict[str, list[str]], status: int) -> None:
    respx.get("https://jobs.example.com/x").respond(status)
    with pytest.raises(fetch.FetchError) as caught:
        fetch.fetch("https://jobs.example.com/x")
    assert caught.value.status == status and caught.value.message == fetch.FAILED


@respx.mock
def test_network_errors_become_a_plain_message(dns: dict[str, list[str]]) -> None:
    respx.get("https://jobs.example.com/x").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(fetch.FetchError) as caught:
        fetch.fetch("https://jobs.example.com/x")
    assert caught.value.message == fetch.FAILED


def test_the_connection_goes_to_the_checked_address(
    dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, int]] = []

    def connect(self: Any, host: str, port: int, *args: Any, **kwargs: Any) -> Any:
        seen.append((host, port))
        raise httpcore.ConnectError("stop here")

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    with fetch.client() as http, pytest.raises(httpx.ConnectError):
        http.get("https://jobs.example.com/")
    assert seen == [(PUBLIC, 443)]  # the IP, not the name: no second DNS lookup


def test_dns_rebinding_is_caught_at_connect_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """The early check sees a public address; the lookup at connect time gets a private
    one. The connection must not be made."""
    answers = iter([[PUBLIC], ["127.0.0.1"]])
    monkeypatch.setattr(fetch, "_resolve", lambda host, port: next(answers))

    def connect(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("must not connect")

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    with pytest.raises(fetch.FetchError) as caught:
        fetch.fetch("https://jobs.example.com/")
    assert caught.value.message == fetch.BLOCKED


@respx.mock
def test_a_host_httpx_refuses_is_a_failed_fetch(dns: dict[str, list[str]]) -> None:
    dns["☃.example"] = [PUBLIC]  # resolves, but isn't a valid IDNA name
    with pytest.raises(fetch.FetchError) as caught:
        fetch.fetch("https://☃.example/jobs/1")
    assert caught.value.message == fetch.FAILED


@respx.mock
def test_a_size_in_other_digits_is_ignored_not_a_crash(dns: dict[str, list[str]]) -> None:
    respx.get("https://jobs.example.com/x").respond(
        200, content=b"<p>ok</p>", headers={b"content-length": "²".encode()}
    )
    assert fetch.fetch("https://jobs.example.com/x").body == b"<p>ok</p>"


@respx.mock
def test_the_ca_bundle_is_loaded_once_not_for_every_page(
    dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[int] = []
    real = httpx.create_ssl_context

    def counted(*args: Any, **kwargs: Any) -> Any:
        built.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "create_ssl_context", counted)
    outside.ssl_context.cache_clear()
    for page in ("a", "b", "c"):
        respx.get(f"https://jobs.example.com/{page}").respond(200, content=b"ok")
        fetch.fetch(f"https://jobs.example.com/{page}")
    assert len(built) == 1  # ~15 ms of CPU each
