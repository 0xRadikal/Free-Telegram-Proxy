"""collect + remember → dedup → resolve → probe ×N → enrich → rank → (publish)."""
from __future__ import annotations

import asyncio
import statistics
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import zip_longest

import aiohttp

from .fetch import SourceReport, fetch_all, merge
from .links import Proxy
from .netinfo import Geo, is_public, network_prefix, resolve_all
from .probe import ProbeResult, probe
from .sources import MEMORY, SOURCES
from .state import State, proxy_id

# A link that worked in the last two days is tested again even when no source
# lists it any more. Measured 2026-12-28: of 1,432 links verified in the last
# 36 h and dropped by the sources since, 1,314 (92 %) still worked, on 272
# servers missing from the published list of 633. Two days, because a proxy that
# has been silent for 12 h still comes back within 6 h in 53 % of the cases.
REMEMBER_FOR = 2 * 86400
MEMORY_PER_SERVER = 2       # aliases add size, not servers


@dataclass
class Config:
    rounds: int = 3
    gap: float = 20.0           # seconds between rounds
    timeout: float = 8.0
    concurrency: int = 500      # on the runner: same RTT as with 300 (median +0 ms), 30 s faster
    per_ip: int = 12            # simultaneous connections to one IP (be polite)
    # New connections per second to one /24 (/48). Measured 2026-12-28 on the two
    # operators that hold half of all targets: 16/s lose no packet, 24/s 2-7 %,
    # 32/s 37-39 % - per tester, however many of their addresses share the load.
    # The unpaced prober lost 52 % there and 1 % everywhere else, and called 468
    # working links dead in one run.
    net_rate: float = 10.0
    lane_seconds: float = 90.0  # a network too big for that pace is dialled faster, not longer
    retry_gap: float = 3.0      # pause before the second try of a proxy known to work
    dc: int = 2


@dataclass
class Record:
    """One published proxy (link identity)."""

    proxy: Proxy
    id: str
    ip: str | None
    target: tuple | None        # (ip, port, secret) of the representative address
    rounds: list = field(default_factory=list)  # list[ProbeResult]
    reject: str | None = None   # why it never got probed
    country: str | None = None
    asn: int | None = None
    asn_org: str | None = None
    hist: dict = field(default_factory=dict)
    targets: list = field(default_factory=list)  # every (ip, port, secret) a client may dial
    dialled: list = field(default_factory=list)  # those of them that were tested in this run

    @property
    def verified(self) -> bool:
        return bool(self.rounds) and all(r.ok for r in self.rounds)

    @property
    def passed_any(self) -> bool:
        return any(r.ok for r in self.rounds)

    @property
    def rtt(self) -> int | None:
        v = [r.rtt_ms for r in self.rounds if r.ok and r.rtt_ms is not None]
        if not v:
            return None
        # Several addresses: the rounds measured different ones and a client may
        # be handed any of them, so the slowest one counts.
        return max(v) if len(self.targets) > 1 else int(statistics.median(v))

    @property
    def level(self) -> str:
        if not self.rounds:
            return "none"
        order = {"none": 0, "tcp": 1, "tls": 2, "dc": 3}
        return max((r.level for r in self.rounds), key=order.__getitem__)

    @property
    def fail_reason(self) -> str | None:
        if self.reject:
            return self.reject
        bad = [r for r in self.rounds if not r.ok]
        if not bad:
            return None
        if bad[0].error == SOME_ADDRESSES_FAIL:
            return SOME_ADDRESSES_FAIL
        if self.passed_any:
            return "flaky"
        err = bad[0].error or "unknown"
        return err.split("@")[0]


@dataclass
class RunResult:
    records: list[Record]
    reports: list[SourceReport]
    timings: dict
    per_round_ok: list[int]
    targets: int
    started: int
    geo: bool


MAX_ADDRESSES = 64  # largest answer seen on 2026-10-26 was 33 addresses
SOME_ADDRESSES_FAIL = "multi-ip:some-addresses-fail"


def select_addresses(ips: list[str]) -> tuple[list[str], str | None]:
    """Addresses a Telegram client may actually dial for one hostname.

    TDLib (IPAddress::init_host_port, prefer_ipv6=false by default) takes the
    FIRST IPv4 address its resolver returns, and round-robin DNS rotates that
    order between users. So a link is only usable by everyone if EVERY IPv4
    address works. Measured 2026-10-26: 239 verified hostnames had several
    addresses; on 14 of them one address refused MTProto in 3 of 3 retries
    while the address we used to test (the first one) worked.
    IPv6 is only used when there is no IPv4 at all (same rule as TDLib).
    Any non-public address in the answer rejects the link: some clients would
    be sent to a private/reserved network.
    """
    if not ips:
        return [], "dns"
    if not all(is_public(i) for i in ips):
        return [], "non-public-ip"
    v4 = [i for i in ips if ":" not in i]
    addrs = v4 or list(ips)
    if len(addrs) > MAX_ADDRESSES:
        return [], "too-many-addresses"
    return addrs, None


def _combine(results: list[ProbeResult], other_address_ok: bool = False) -> ProbeResult:
    """One round of a link: ok only if every address tested in it passed.

    RTT is the slowest address, because a client may be handed any of them.
    `other_address_ok`: a different address of the link passed before.
    """
    if all(r.ok for r in results):
        rtts = [r.rtt_ms for r in results if r.rtt_ms is not None]
        tcps = [r.tcp_ms for r in results if r.tcp_ms is not None]
        return ProbeResult("dc", None, max(tcps) if tcps else None, max(rtts) if rtts else None)
    order = {"none": 0, "tcp": 1, "tls": 2, "dc": 3}
    worst = min((r for r in results if not r.ok), key=lambda r: order[r.level])
    if other_address_ok or any(r.ok for r in results):
        return ProbeResult(worst.level, SOME_ADDRESSES_FAIL, worst.tcp_ms, None)
    return worst


def _interleave(targets: list[tuple]) -> list[tuple]:
    """Take turns between the addresses, so that one slow address does not hold up its network."""
    by_ip = defaultdict(list)
    for t in targets:
        by_ip[t[0]].append(t)
    return [t for turn in zip_longest(*by_ip.values()) for t in turn if t is not None]


async def _probe_targets(targets, cfg: Config, prober=probe) -> dict[tuple, ProbeResult]:
    """Dial every target once: at most `concurrency` at a time in total, `per_ip`
    per address, and `net_rate` new ones per second per network.

    One lane per network. A lane takes a global slot only when it is about to
    dial; before, tasks queueing for a busy address held slots, and 110-250 of
    the 300 did nothing for a third of the round.
    """
    slots = asyncio.Semaphore(cfg.concurrency)
    ip_slots: dict[str, asyncio.Semaphore] = defaultdict(lambda: asyncio.Semaphore(cfg.per_ip))
    results: dict[tuple, ProbeResult] = {}

    async def one(t):
        ip, port, secret = t
        try:
            results[t] = await prober(ip, port, secret, dc=cfg.dc, timeout=cfg.timeout, connect_host=ip)
        except Exception as e:  # noqa: BLE001 — a bug met by one target must not cost everybody the update
            results[t] = ProbeResult(error=f"internal:{type(e).__name__}")
        finally:
            slots.release()
            ip_slots[ip].release()

    async def lane(queue: list[tuple]):
        pause = min(1 / cfg.net_rate, cfg.lane_seconds / len(queue))
        running = []
        for i, t in enumerate(queue):
            if i:
                await asyncio.sleep(pause)
            await ip_slots[t[0]].acquire()
            await slots.acquire()
            running.append(asyncio.create_task(one(t)))
        await asyncio.gather(*running)

    lanes = defaultdict(list)
    for t in targets:
        lanes[network_prefix(t[0])].append(t)
    await asyncio.gather(*(lane(_interleave(q)) for q in lanes.values()))
    return results


def _targets_of_round(r: Record, i: int, rounds: int) -> list[tuple]:
    """Addresses of one link to dial in round `i`: every address is dialled at
    least once per run and every round tests at least one.

    Dialling all addresses in all rounds took three times the connections for
    the same statement, all of them on the hosts that answer the fewest. The
    start depends on the secret: links with other secrets spread over the
    addresses, aliases with the same one share every dial.
    """
    n = len(r.targets)
    start = int(proxy_id(("", 0, r.proxy.secret.raw)), 16) % n  # hashed: many real secrets end alike
    order = r.targets[start:] + r.targets[:start]
    return order[i::rounds] if n >= rounds else [order[i % n]]


async def probe_records(records: list[Record], cfg: Config, prober=probe, known=frozenset()) -> tuple[list[int], int]:
    """Probe the links in `cfg.rounds` rounds; a target shared by several links
    is dialled once per round. Each link gets one combined result per round.

    A link that fails a round can no longer be `verified` and is not dialled
    again. A link known to work - it passed a round of this run, or its id is in
    `known` - gets one more try in the same round first: 74-84 % of the failed
    checks of good proxies were single blips in an otherwise clean history.
    Returns (targets that passed per round, distinct targets dialled).
    """
    alive = [r for r in records if r.targets]
    passed: dict[str, set] = defaultdict(set)
    dialled: set = set()
    per_round_ok: list[int] = []
    for i in range(cfg.rounds):
        if not alive:
            per_round_ok.append(0)
            continue
        if i:
            await asyncio.sleep(cfg.gap)
        plan = [(r, _targets_of_round(r, i, cfg.rounds)) for r in alive]
        res = await _probe_targets(dict.fromkeys(t for _, ts in plan for t in ts), cfg, prober)
        again = dict.fromkeys(t for r, ts in plan if i or r.id in known for t in ts if not res[t].ok)
        if again:
            await asyncio.sleep(cfg.retry_gap)
            res.update((t, pr) for t, pr in (await _probe_targets(again, cfg, prober)).items() if pr.ok)
        dialled |= res.keys()
        per_round_ok.append(sum(pr.ok for pr in res.values()))
        alive = []
        for r, ts in plan:
            bad = {t for t in ts if not res[t].ok}
            combined = _combine([res[t] for t in ts], bool(passed[r.id]) and not bad & passed[r.id])
            r.rounds.append(combined)
            r.dialled += [t for t in ts if t not in r.dialled]
            passed[r.id] |= set(ts) - bad
            if combined.ok:
                alive.append(r)
    return per_round_ok, len(dialled)


def drop_spare_aliases(records: list[Record], known) -> list[Record]:
    """Keep a remembered link only where it adds a server: at most
    MEMORY_PER_SERVER links known to work per (ip, port, secret type), listed
    ones included - per type, because `faketls` and `secure` are lists of their own.

    The aliases with the longest history stay, because one of them is what
    `resilient` publishes for that server. A name that does not resolve right
    now cannot be judged and stays until it is forgotten.
    """
    servers = lambda r: {(ip, port, secret.kind) for ip, port, secret in r.targets}  # noqa: E731
    memory = [r for r in records if MEMORY in r.proxy.sources]
    kept = [r for r in records if MEMORY not in r.proxy.sources]
    covered = Counter(s for r in kept if r.id in known for s in servers(r))
    for r in sorted(memory, key=lambda r: (-r.hist.get("checks", 0), r.proxy.server, r.proxy.port, r.proxy.secret.raw)):
        if r.reject or any(covered[s] < MEMORY_PER_SERVER for s in servers(r)):
            covered.update(servers(r))
            kept.append(r)
    return kept


async def runner_location() -> dict:
    """Country/colo of the machine running the test (never its IP)."""
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get("https://www.cloudflare.com/cdn-cgi/trace", timeout=aiohttp.ClientTimeout(total=10)) as r:
                kv = dict(line.split("=", 1) for line in (await r.text()).splitlines() if "=" in line)
        return {"loc": kv.get("loc"), "colo": kv.get("colo")}
    except Exception:  # noqa: BLE001 — informational only
        return {"loc": None, "colo": None}


async def run(cfg: Config | None = None, state: State | None = None, sources=SOURCES, geo: Geo | None = None,
              previous=(), prober=probe) -> RunResult:
    """`previous`: the links of the last release (all/tg.txt), the pool the memory draws from."""
    cfg = cfg or Config()
    geo = geo or Geo()
    started = int(time.time())
    timings = {}

    t = time.monotonic()
    reports = await fetch_all(sources)
    pool = merge(reports)
    timings["fetch"] = round(time.monotonic() - t, 2)
    if state is not None:
        for p in previous:
            if p.key not in pool and state.worked_within(proxy_id(p.key), REMEMBER_FOR):
                pool[p.key] = Proxy(p.server, p.port, p.secret, frozenset({MEMORY}))

    t = time.monotonic()
    resolved = await resolve_all({p.server for p in pool.values()})
    timings["dns"] = round(time.monotonic() - t, 2)

    records: list[Record] = []
    for key, p in pool.items():
        addrs, reject = select_addresses(resolved.get(p.server, []))
        ip = addrs[0] if addrs else (resolved.get(p.server) or [None])[0]
        rec = Record(p, proxy_id(key), ip, None)
        if reject:
            rec.reject = reject
        else:
            # The hostname only matters for DNS; on the wire the proxy sees
            # (ip, port, secret). Probing per target avoids hammering one
            # server through hundreds of sub-domain aliases.
            rec.targets = [(a, p.port, p.secret) for a in addrs]
            rec.target = rec.targets[0]
        if state is not None:
            rec.hist = state.stats(rec.id)
        records.append(rec)
    known = {r.id for r in records if state is not None and state.worked_within(r.id, REMEMBER_FOR)}
    records = drop_spare_aliases(records, known)

    t = time.monotonic()
    per_round_ok, n_targets = await probe_records(records, cfg, prober, known)
    timings["probe"] = round(time.monotonic() - t, 2)

    for r in records:
        if r.ip:
            r.country = geo.country(r.ip)
            r.asn, r.asn_org = geo.asn(r.ip)

    if state is not None:
        now = int(time.time())
        for r in records:
            if r.rounds:
                state.record(r.id, r.verified, now, r.rtt)
            r.hist = state.stats(r.id)
        src_found = Counter()
        src_ok = Counter()
        for r in records:
            for s in r.proxy.sources:
                src_found[s] += 1
                src_ok[s] += r.verified
        for rep in reports:
            state.record_source(rep.id, src_found[rep.id], src_ok[rep.id], now)
        state.finish_run(now)

    return RunResult(records, reports, timings, per_round_ok, n_targets, started, geo.available)
