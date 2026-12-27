"""Fetch public OAuth Client ID Metadata Documents (draft-03).

Only the identifier itself is fetched. No cookies, redirects, proxies, user
headers, or secondary fetches of client-supplied URLs (logos, keys, etc.).
"""

import asyncio
import json
import re
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from ipaddress import ip_address, ip_network

import httpx

MAX_BYTES = 5 * 1024
MAX_AGE = 300
# getaddrinfo may outlive the awaiting request. Isolate it from the default
# executor and retain each slot until the concurrent future actually finishes.
_DNS_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cimd-dns")
_DNS_SLOTS = threading.BoundedSemaphore(4)

# Deliberately narrow URL profile: DNS names, standard HTTPS port, and
# unreserved path characters. No userinfo, query, escapes or fragments.
_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
_URL = re.compile(
    rf"https://((?:{_LABEL}\.)+[a-zA-Z]{{2,63}})(?::443)?(/[-a-zA-Z0-9_./~]+)"
)
# Some special-purpose assignments are globally reachable according to
# ipaddress. Exclude them too, including transition and translation ranges.
_SPECIAL = tuple(
    map(
        ip_network,
        (
            "168.63.129.16/32",  # Azure platform virtual IP
            "192.0.0.0/24",
            "192.31.196.0/24",
            "192.52.193.0/24",
            "192.88.99.0/24",
            "192.175.48.0/24",
            "::ffff:0:0/96",
            "2001::/23",
            "2002::/16",
            "2620:4f:8000::/48",
            "fec0::/10",  # Deprecated IPv6 site-local addresses
        ),
    )
)


def metadata_host(client_id):
    match = len(client_id) <= 2048 and _URL.fullmatch(client_id)
    if not match or len(match[1]) > 253 or {".", ".."} & set(match[2].split("/")):
        raise ValueError("Invalid client identifier URL")
    return match[1]


async def _resolve(host):
    if not _DNS_SLOTS.acquire(blocking=False):
        raise OSError("Metadata DNS busy")
    try:
        # An absolute DNS name prevents applying local search suffixes.
        lookup = _DNS_POOL.submit(
            socket.getaddrinfo, host + ".", 443, type=socket.SOCK_STREAM
        )
    except RuntimeError:
        _DNS_SLOTS.release()
        raise OSError("Metadata DNS unavailable") from None
    lookup.add_done_callback(lambda _: _DNS_SLOTS.release())
    results = await asyncio.wrap_future(lookup)
    addresses = [ip_address(result[4][0]) for result in results]
    if not addresses or any(
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or any(ip in network for network in _SPECIAL)
        for ip in addresses
    ):
        raise ValueError("Not a public address")
    return str(min(addresses, key=lambda ip: ip.version))


def _max_age(headers):
    age = int(headers.get("age", "0"))
    lifetime = MAX_AGE
    for part in headers.get("cache-control", "").lower().split(","):
        key, _, value = part.strip().partition("=")
        if key.strip() in {"no-store", "no-cache", "private"}:
            return 0
        if key.strip() in {"max-age", "s-maxage"}:
            lifetime = min(lifetime, int(value.strip().strip('"')))
    return max(0, lifetime - max(0, age))


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON member")
    return obj


def _invalid_constant(value):
    raise ValueError("Not a JSON number")


async def fetch_metadata(client_id: str) -> tuple[dict, int]:
    """Return untrusted JSON and cache lifetime. The caller validates before caching."""
    host = metadata_host(client_id)
    async with asyncio.timeout(4):
        # Connect only to the checked IP, but authenticate the original DNS
        # name in TLS and send it in Host. Never pool across client hosts.
        ip = await _resolve(host)
        request = httpx.Request(
            "GET",
            httpx.URL(client_id).copy_with(host=ip),
            headers={
                "Host": client_id.split("/", 3)[2],  # Include an explicit :443.
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
            extensions={"sni_hostname": host},
        )
        async with httpx.AsyncHTTPTransport(verify=True, trust_env=False) as transport:
            response = await transport.handle_async_request(request)
            try:
                headers = response.headers
                mime = headers.get("content-type", "").partition(";")[0].strip().lower()
                if (
                    response.status_code != 200
                    or not re.fullmatch(r"application/(?:[a-z0-9.-]+\+)?json", mime)
                    or headers.get("content-encoding", "identity").lower() != "identity"
                    or int(headers.get("content-length", "0")) > MAX_BYTES
                ):
                    raise ValueError("Invalid metadata response")
                raw = bytearray()
                async for chunk in response.aiter_raw():
                    if len(raw) + len(chunk) > MAX_BYTES:
                        raise ValueError("Metadata too large")
                    raw.extend(chunk)
            finally:
                await response.aclose()
    text = raw.decode()
    data = json.loads(text, object_pairs_hook=_object, parse_constant=_invalid_constant)
    if not isinstance(data, dict):
        raise json.JSONDecodeError("Expected a metadata object", text, 0)
    return data, _max_age(headers)
