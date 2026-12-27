"""Network boundary for public OAuth metadata. Never contact a live host."""

import asyncio
import socket
import ssl
import threading
from unittest.mock import AsyncMock, Mock

import pytest

from gist import cimd

URL = "https://client.example/oauth/client.json"


@pytest.mark.parametrize(
    "client_id",
    [
        "http://client.example/id",
        "https://client.example",
        "https://client.example/",
        "https://localhost/id",
        "https://127.0.0.1/id",
        "https://[::1]/id",
        "https://a@client.example/id",
        "https://client.example:22/id",
        "https://client.example\\@other.test/id",
        "https://client.example/../id",
        "https://client.example/%2e%2E/id",
        URL + "/.",
        URL + "#",
        URL + "?query",
        URL + "\n",
        URL + "x" * 2048,
    ],
)
async def test_reject_before_dns(monkeypatch, client_id):
    resolver = Mock(side_effect=AssertionError("Unexpected DNS"))
    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    with pytest.raises(ValueError):
        await cimd.fetch_metadata(client_id)


@pytest.fixture
def network(monkeypatch):
    """Exercise the real HTTP transport, replacing only DNS and sockets."""
    dns = Mock(return_value=[(None, None, None, None, ("8.8.8.8", 443))])
    stream = Mock(
        extra=Mock(return_value=None),
        send=AsyncMock(),
        aclose=AsyncMock(),
        receive=AsyncMock(),
    )
    connect = AsyncMock(return_value=stream)
    tls = AsyncMock(return_value=stream)
    monkeypatch.setattr(socket, "getaddrinfo", dns)
    monkeypatch.setattr("anyio.connect_tcp", connect)
    monkeypatch.setattr("anyio.streams.tls.TLSStream.wrap", tls)
    return dns, connect, tls, stream


@pytest.mark.parametrize(
    "ip",
    [
        "0.0.0.0",
        "127.0.0.1",
        "10.1.2.3",
        "100.64.0.1",
        "168.63.129.16",
        "169.254.169.254",
        "192.0.0.9",
        "192.168.1.1",
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "::ffff:127.0.0.1",
        "64:ff9b::7f00:1",
        "2002:7f00:1::",
        "fe80::1",
        "fec0::1",
        "fc00::1",
        "ff02::1",
    ],
)
async def test_reject_entire_dns_answer(network, ip):
    dns, connect, _, _ = network
    dns.return_value.append((None, None, None, None, (ip, 443)))
    with pytest.raises(ValueError):
        await cimd.fetch_metadata(URL)
    connect.assert_not_awaited()


async def test_pinned_https_and_cache_lifetime(network, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://invalid.example")
    dns, connect, tls, stream = network
    stream.receive.side_effect = [
        b"HTTP/1.1 200 OK\r\nContent-Type: application/oauth+json; charset=utf-8\r\n",
        b"Cache-Control: public, max-age=120\r\nAge: 5\r\nContent-Length: 2\r\n\r\n{}",
    ]
    assert await cimd.fetch_metadata(URL) == ({}, 115)
    dns.assert_called_once_with("client.example.", 443, type=socket.SOCK_STREAM)
    connect.assert_awaited_once()
    assert connect.await_args.kwargs["remote_host"] == "8.8.8.8"
    assert connect.await_args.kwargs["remote_port"] == 443
    kwargs = tls.await_args.kwargs
    assert kwargs["hostname"] == "client.example"
    assert kwargs["ssl_context"].verify_mode == ssl.CERT_REQUIRED
    assert kwargs["ssl_context"].check_hostname
    request = stream.send.await_args.kwargs["item"].lower()
    assert request.startswith(
        b"get /oauth/client.json http/1.1\r\nhost: client.example\r\n"
    )
    assert b"accept: application/json" in request
    assert b"cookie" not in request and b"authorization" not in request
    stream.aclose.assert_awaited()


@pytest.mark.parametrize(
    "response",
    [
        b"302 Found\r\nLocation: https://other.example/id\r\n\r\n",
        b"201 Created\r\nContent-Type: application/json\r\n\r\n{}",
        b"200 OK\r\nContent-Type: text/plain\r\n\r\n{}",
        b"200 OK\r\nContent-Type: application/json\r\nContent-Encoding: gzip\r\n\r\n{}",
        b"200 OK\r\nContent-Type: application/json\r\nContent-Length: 6000\r\n\r\n",
        b"200 OK\r\nContent-Type: application/json\r\n\r\n{}" + b" " * 5120,
        b"200 OK\r\nContent-Type: application/json\r\n\r\n[]",
        b"200 OK\r\nContent-Type: application/json\r\n\r\n{",
        b'200 OK\r\nContent-Type: application/json\r\n\r\n{"a":1,"a":2}',
        b'200 OK\r\nContent-Type: application/json\r\n\r\n{"x":NaN}',
    ],
)
async def test_bad_response_fails_closed(network, response):
    _, connect, _, stream = network
    stream.receive.side_effect = [b"HTTP/1.1 " + response, b""]
    with pytest.raises(ValueError):
        await cimd.fetch_metadata(URL)
    connect.assert_awaited_once()
    stream.aclose.assert_awaited()


def test_cache_bounds():
    assert cimd._max_age({"cache-control": "max-age=9999999"}) == 300
    for directive in ("private", "no-cache", "no-store", "s-maxage=0"):
        assert cimd._max_age({"cache-control": "max-age=60, " + directive}) == 0


async def test_cancelled_request_still_occupies_dns_slot(monkeypatch):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    slots = threading.BoundedSemaphore(1)

    def blocking_lookup(*args, **kwargs):
        loop.call_soon_threadsafe(started.set)
        release.wait(5)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", blocking_lookup)
    monkeypatch.setattr(cimd, "_DNS_SLOTS", slots)
    task = asyncio.create_task(cimd.fetch_metadata(URL))
    try:
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(OSError, match="DNS busy"):
            await cimd.fetch_metadata(URL)
    finally:
        release.set()
        assert await asyncio.to_thread(slots.acquire, timeout=2)
