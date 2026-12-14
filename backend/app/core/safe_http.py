"""Bounded public HTTP access with DNS pinning and no redirects/proxy inheritance."""
import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit
import httpx

MAX_RESPONSE_BYTES = 1_048_576

async def public_target(url: str) -> tuple[httpx.URL, str]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None or parts.password is not None:
        raise ValueError("Only public HTTP(S) URLs without credentials are allowed")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in (80, 443):
        raise ValueError("Only ports 80 and 443 are allowed")
    host = parts.hostname.encode("idna").decode("ascii")
    addresses = await asyncio.wait_for(
        asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM), timeout=5)
    ips = {item[4][0] for item in addresses}
    if not ips or any(not ipaddress.ip_address(ip).is_global or ipaddress.ip_address(ip).is_multicast for ip in ips):
        raise ValueError("Private, local and reserved network destinations are blocked")
    # Connect to the already checked IP; never resolve the original host again.
    return httpx.URL(url).copy_with(host=sorted(ips)[0]), host

async def request_public(url: str, method="GET", headers=None, json=None, content=None):
    target, hostname = await public_target(url)
    clean_headers = dict(headers or {})
    for key in list(clean_headers):
        if key.lower() in ("host", "connection", "proxy-authorization", "transfer-encoding", "content-length"):
            clean_headers.pop(key)
    host_header = hostname if ":" not in hostname else f"[{hostname}]"
    original = httpx.URL(url)
    if original.port is not None and original.port != (443 if original.scheme == "https" else 80):
        host_header += f":{original.port}"
    clean_headers["Host"] = host_header
    timeout = httpx.Timeout(15, connect=5)
    async with asyncio.timeout(20):
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            async with client.stream(method, target, headers=clean_headers, json=json, content=content,
                                     extensions={"sni_hostname": hostname}) as response:
                if response.is_redirect:
                    raise ValueError("Redirects are disabled; provide the final public URL")
                data = bytearray()
                async for block in response.aiter_bytes():
                    data.extend(block)
                    if len(data) > MAX_RESPONSE_BYTES:
                        raise ValueError("Response exceeds 1 MiB")
                return response.status_code, bytes(data).decode(response.encoding or "utf-8", errors="replace")
