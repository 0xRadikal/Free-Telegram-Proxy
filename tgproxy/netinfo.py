"""DNS resolution, server identity, GeoIP country and ASN.

Why resolve at all: on 2026-10-26, 958 of 1394 working links from competing
lists pointed at ONE IPv4 address via hundreds of sub-domains. Counting links
inflates the list; counting (ip, port) tells you how many *servers* you have.

GeoIP: DB-IP Lite (country + ASN), CC-BY-4.0, monthly, no key required.
Attribution is printed in the README and on the dashboard as required.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import aiohttp

CACHE = Path(os.environ.get("TGPROXY_CACHE", ".cache"))
DOH = "https://dns.google/resolve"  # second opinion; nobody can forge a reply inside HTTPS


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def is_public(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_global


def network_prefix(ip: str) -> str:
    """The /24 (IPv4) or /48 (IPv6) an address belongs to, e.g. `1.2.3.0/24`."""
    return str(ipaddress.ip_network(f"{ip}/{48 if ':' in ip else 24}", strict=False))


async def _public_answer(session: aiohttp.ClientSession, host: str) -> list[str] | None:
    """Addresses of `host` at a public resolver: IPv4, or IPv6 if there is none.
    None: it could not answer either (unreachable, SERVFAIL)."""
    try:
        name = host if host.isascii() else host.encode("idna").decode()
        for qtype in (1, 28):  # A, AAAA
            async with session.get(DOH, params={"name": name, "type": qtype}) as r:
                d = await r.json(content_type=None)
            if r.status != 200 or d["Status"] not in (0, 3):
                return None
            found = {str(ipaddress.ip_address(a["data"])) for a in d.get("Answer") or () if a["type"] == qtype}
            if found:
                return sorted(found)
        return []
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError):
        return None


async def resolve_all(hosts, concurrency: int = 64, timeout: float = 6.0) -> dict[str, list[str]]:
    """host -> sorted unique IPv4 then IPv6 addresses ([] if NXDOMAIN/timeout).

    getaddrinfo blocks a thread, and asyncio's own pool has only cpu+4 of them
    (8 on the runner). With 64 lookups let in, 56 waited in its queue while
    their timeout was already running, so a few slow names made live names look
    dead. Measured over 1,411 runs (2026-12-14..28): 102 lost 25-136 links that
    way - 0.4 % of the runs whose DNS step took < 45 s, 24 % of those >= 90 s.
    Hence one thread per slot: the clock covers the lookup and nothing else.

    Two kinds of answers get a second opinion from a public resolver, or, if it
    is out of reach, from the system with twice the patience:
      * a temporary failure (timeout, SERVFAIL) - a name that does not exist is
        not asked again;
      * a non-public address. Iran's filter answers 10.10.34.36 to queries that
        cross its border, and the runner's resolver caches that for minutes:
        6-38 names on each of 8 runners (2026-12-28), about half of them alive.
    """
    loop = asyncio.get_running_loop()
    sem = asyncio.Semaphore(concurrency)
    pool = ThreadPoolExecutor(concurrency, thread_name_prefix="dns")

    def free(fut):
        sem.release()
        fut.cancelled() or fut.exception()  # seen: no "never retrieved" noise

    async def one(h: str, patience: float):
        """(host, addresses, worth a second opinion)"""
        if is_ip(h):
            return h, [h], False
        await sem.acquire()
        fut = loop.run_in_executor(pool, lambda: socket.getaddrinfo(h, None, type=socket.SOCK_STREAM))
        fut.add_done_callback(free)  # a lookup we gave up on still occupies its thread
        try:
            infos = await asyncio.wait_for(asyncio.shield(fut), patience)
        except asyncio.TimeoutError:
            return h, [], True
        except (OSError, UnicodeError) as e:
            return h, [], getattr(e, "errno", None) == socket.EAI_AGAIN
        v4 = sorted({i[4][0] for i in infos if i[0] == socket.AF_INET})
        v6 = sorted({i[4][0] for i in infos if i[0] == socket.AF_INET6})
        return h, v4 + v6, not all(map(is_public, v4 + v6))

    async def once_more(session, h: str):
        addrs = await _public_answer(session, h)
        return (h, addrs, False) if addrs is not None else await one(h, 2 * timeout)

    try:
        first = await asyncio.gather(*(one(h, timeout) for h in set(hosts)))
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10),
                                         connector=aiohttp.TCPConnector(limit=16)) as session:
            again = await asyncio.gather(*(once_more(session, h) for h, _, doubt in first if doubt))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return {h: addrs for h, addrs, _ in [*first, *again]}


class Geo:
    """Thin wrapper; degrades to None lookups if the databases are missing."""

    def __init__(self, country_db: Path | None = None, asn_db: Path | None = None):
        self._c = self._a = None
        try:
            import maxminddb  # type: ignore
        except ImportError:  # pragma: no cover
            return
        c = country_db or CACHE / "dbip-country-lite.mmdb"
        a = asn_db or CACHE / "dbip-asn-lite.mmdb"
        if c.exists() and c.stat().st_size > 1_000_000:
            self._c = maxminddb.open_database(str(c))
        if a.exists() and a.stat().st_size > 1_000_000:
            self._a = maxminddb.open_database(str(a))

    @property
    def available(self) -> bool:
        return self._c is not None

    def country(self, ip: str | None) -> str | None:
        if not ip or self._c is None:
            return None
        rec = self._c.get(ip) or {}
        return (rec.get("country") or {}).get("iso_code")

    def asn(self, ip: str | None) -> tuple[int | None, str | None]:
        if not ip or self._a is None:
            return None, None
        rec = self._a.get(ip) or {}
        return rec.get("autonomous_system_number"), rec.get("autonomous_system_organization")


def flag(cc: str | None) -> str:
    if not cc or len(cc) != 2 or not cc.isalpha():
        return "🏳️"
    return "".join(chr(0x1F1E6 + ord(c) - 65) for c in cc.upper())
