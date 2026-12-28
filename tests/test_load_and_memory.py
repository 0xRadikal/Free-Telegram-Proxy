"""Regressions for losses measured on live data on 2026-12-28 (docs/research/05-bugs-found.md, round 8).

Offline: fake probers, fake resolvers and a local HTTP server. Every test here
failed on the code before the fix.
"""
import asyncio
import socket
import time

import pytest
from aiohttp import web

from tgproxy import netinfo, pipeline
from tgproxy.fetch import SourceReport, _get
from tgproxy.links import Proxy
from tgproxy.pipeline import Config, Record, probe_records
from tgproxy.probe import ProbeResult
from tgproxy.secret import Secret
from tgproxy.sources import Source
from tgproxy.state import State, proxy_id

OK = ProbeResult("dc", None, 5, 40)
BAD = ProbeResult("none", "tcp:timeout", None, None)


def sec(i=0):
    return Secret.from_link(f"{i:032x}")


def rec(server, addrs, secret=None, port=443):
    p = Proxy(server, port, secret or sec(), frozenset({"src"}))
    r = Record(p, proxy_id(p.key), addrs[0] if addrs else None, None)
    r.targets = [(a, port, p.secret) for a in addrs]
    r.target = r.targets[0] if addrs else None
    return r


# ── 1. our own tests must not overload a network ───────────────────────────

class Limiter:
    """The behaviour measured on two operator networks: about 20 new connections
    per second per tester are answered, the rest are dropped."""

    def __init__(self, rate=20, burst=8):
        self.rate, self.tokens, self.burst, self.t = rate, burst, burst, None
        self.starts, self.dropped = [], 0

    async def __call__(self, ip, port, secret, *, dc, timeout, connect_host):
        now = time.monotonic()
        if self.t is not None:
            self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
        self.t = now
        self.starts.append((now, ip))
        if self.tokens < 1:
            self.dropped += 1
            return BAD
        self.tokens -= 1
        await asyncio.sleep(0.01)
        return OK


def test_a_busy_network_is_paced_and_its_links_survive():
    """60 secrets on 6 addresses of one /24 (as on 193.23.213.0/24): the old
    code opened 60 connections at once and called the dropped ones dead."""
    net = Limiter()
    recs = [rec(f"h{i}", [f"193.23.213.{1 + i % 6}"], sec(i)) for i in range(60)]
    asyncio.run(probe_records(recs, Config(rounds=1, gap=0), net))
    assert net.dropped == 0
    assert all(r.verified for r in recs)


def test_other_networks_do_not_wait_for_a_busy_one():
    started = {}

    async def prober(ip, port, secret, **_):
        started.setdefault(ip, time.monotonic())
        await asyncio.sleep(0.05)
        return OK
    busy = [rec(f"b{i}", ["193.23.213.1"], sec(i)) for i in range(20)]
    free = [rec(f"f{i}", [f"5.{i}.1.1"]) for i in range(20)]
    # 6 slots in total, 1 per address: waiting for a busy address must not use a slot
    t0 = time.monotonic()
    asyncio.run(probe_records(busy + free, Config(rounds=1, gap=0, concurrency=6, per_ip=1), prober))
    assert max(started[f"5.{i}.1.1"] for i in range(20)) - t0 < 0.4


def test_every_address_is_dialled_once_per_run_and_every_round_has_a_test():
    calls = []

    async def prober(ip, port, secret, **_):
        calls.append(ip)
        return OK
    addrs = [f"9.9.{i}.9" for i in range(8)]
    r = rec("multi", addrs)
    asyncio.run(probe_records([r], Config(rounds=3, gap=0), prober))
    assert sorted(calls) == sorted(addrs)            # was 24 dials
    assert r.verified and len(r.rounds) == 3


def test_a_known_proxy_gets_one_more_try_a_stranger_does_not():
    calls = []

    async def prober(ip, port, secret, **_):
        calls.append(ip)
        return BAD if calls.count(ip) == 1 else OK
    known, stranger = rec("known", ["1.1.1.1"]), rec("stranger", ["8.8.8.8"])
    asyncio.run(probe_records([known, stranger], Config(rounds=1, gap=0, retry_gap=0), prober, known={known.id}))
    assert known.verified and not stranger.verified
    assert calls.count("1.1.1.1") == 2 and calls.count("8.8.8.8") == 1


def test_one_crashing_probe_costs_one_target_not_the_run():
    async def prober(ip, port, secret, **_):
        if ip == "1.1.1.1":
            raise ValueError("boom")
        return OK
    a, b = rec("a", ["1.1.1.1"]), rec("b", ["8.8.8.8"])
    asyncio.run(probe_records([a, b], Config(rounds=1, gap=0), prober))
    assert not a.verified and "ValueError" in a.fail_reason and b.verified


# ── 2. working proxies are remembered when a source drops them ─────────────

def _run(monkeypatch, listed, previous, state, works=lambda ip: True, now=1_000_000):
    """pipeline.run() with fake sources, DNS and prober."""
    async def fetch_all(sources):
        rep = SourceReport("s", "u", "github", "ok" if listed is not None else "fail")
        rep.proxies = [Proxy(p.server, p.port, p.secret, frozenset({"s"})) for p in listed or []]
        return [rep]

    async def resolve_all(hosts, **_):
        return {h: [h] for h in hosts}

    async def prober(ip, port, secret, **_):
        return OK if works(ip) else BAD
    monkeypatch.setattr(pipeline, "fetch_all", fetch_all)
    monkeypatch.setattr(pipeline, "resolve_all", resolve_all)
    monkeypatch.setattr(pipeline.time, "time", lambda: now)
    return asyncio.run(pipeline.run(Config(rounds=2, gap=0, retry_gap=0, net_rate=1000), state, previous=previous, prober=prober))


def _known(*proxies, last_ok=999_000, last_run=999_100):
    s = State()
    for p in proxies:
        s.record(proxy_id(p.key), True, last_ok, 40)
    s.finish_run(last_run)
    return s


def P(ip, i=0, port=443):
    return Proxy(ip, port, sec(i), frozenset())


def test_a_source_outage_does_not_empty_the_list(monkeypatch):
    """2026-12-20 10:05 UTC: HTTP 429 on 14 sources, 1,397 -> 315 links."""
    known = [P(f"5.{i}.1.1") for i in range(30)]
    res = _run(monkeypatch, None, known, _known(*known))
    assert sum(r.verified for r in res.records) == 30
    assert all(r.proxy.sources == {"memory"} for r in res.records)


def test_a_listed_link_keeps_its_real_sources(monkeypatch):
    p = P("5.1.1.1")
    res = _run(monkeypatch, [p], [p], _known(p))
    assert [sorted(r.proxy.sources) for r in res.records] == [["s"]]


def test_links_that_never_worked_or_died_long_ago_are_not_remembered(monkeypatch):
    never, old, good = P("5.1.1.1"), P("5.2.1.1"), P("5.3.1.1")
    s = _known(good)
    s.record(proxy_id(old.key), True, 999_100 - 3 * 86400, 40)
    res = _run(monkeypatch, [], [never, old, good], s)
    assert [r.proxy.server for r in res.records] == ["5.3.1.1"]


def test_the_memory_keeps_few_aliases_per_server(monkeypatch):
    many = [P("5.1.1.1", i) for i in range(40)]
    res = _run(monkeypatch, [], many, _known(*many))
    assert len(res.records) == pipeline.MEMORY_PER_SERVER


def test_an_outage_of_our_own_does_not_wipe_the_memory(monkeypatch):
    """2026-10-16: the trigger was dead for 69 h. Age counts from the last run."""
    p = P("5.1.1.1")
    res = _run(monkeypatch, [], [p], _known(p), now=999_100 + 5 * 86400)
    assert len(res.records) == 1


def test_memory_does_not_hide_what_a_source_brings_alone():
    from tgproxy.publish import _source_health
    a = rec("a", ["1.1.1.1"])
    b = rec("alias", ["1.1.1.1"], sec(1))
    a.proxy = Proxy("a", 443, sec(), frozenset({"A"}))
    b.proxy = Proxy("alias", 443, sec(1), frozenset({"memory"}))
    a.rounds = b.rounds = [OK]
    assert _source_health(SourceReport("A", "u", "github"), [a, b])["exclusive_verified_servers"] == 1


# ── 3. slow names must not make live names look dead ───────────────────────

def _resolver(slow, delay, fail_first=()):
    seen = []

    def getaddrinfo(host, *_a, **_k):
        seen.append(host)
        if host in slow:
            time.sleep(delay)
            raise socket.gaierror(socket.EAI_NONAME, "no such name")
        if host in fail_first and seen.count(host) == 1:
            raise socket.gaierror(socket.EAI_AGAIN, "temporary failure")
        if host.startswith("gone"):
            raise socket.gaierror(socket.EAI_NONAME, "no such name")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3.4", 0))]
    return getaddrinfo, seen


def test_slow_names_do_not_time_out_the_names_queued_behind_them(monkeypatch):
    slow = {f"slow{i}" for i in range(40)}
    live = [f"live{i}" for i in range(20)]
    fake, _ = _resolver(slow, 0.5)
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    got = asyncio.run(netinfo.resolve_all(sorted(slow) + live, concurrency=64, timeout=0.8))
    assert [h for h in live if not got[h]] == []


def test_a_lookup_given_up_on_does_not_hand_its_busy_thread_to_the_next_name(monkeypatch):
    slow = {f"slow{i}" for i in range(8)}
    live = [f"live{i}" for i in range(12)]
    fake, _ = _resolver(slow, 1.0)
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    got = asyncio.run(netinfo.resolve_all(sorted(slow) + live, concurrency=4, timeout=0.3))
    assert [h for h in live if not got[h]] == []


def _answers(monkeypatch, system, public):
    """`system`: host -> addresses or exception of getaddrinfo; `public`: host -> DoH JSON (or None: down)."""
    asked = {"system": [], "public": []}

    def getaddrinfo(host, *_a, **_k):
        asked["system"].append(host)
        got = system[host]
        if isinstance(got, Exception):
            raise got
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in got]

    async def go(hosts):
        async def handler(req):
            host = req.query["name"]
            asked["public"].append((host, req.query["type"]))
            if public.get(host) is None:
                return web.Response(status=503)
            status, answers = public[host]
            return web.json_response({"Status": status, "Answer": [
                {"name": host, "type": 5, "TTL": 60, "data": "alias.example."},
                *({"name": host, "type": 28 if ":" in ip else 1, "TTL": 60, "data": ip} for ip in answers)]})
        app = web.Application()
        app.router.add_get("/resolve", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        monkeypatch.setattr(netinfo, "DOH", f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/resolve")
        try:
            return await netinfo.resolve_all(hosts, timeout=1)
        finally:
            await runner.cleanup()
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return asyncio.run(go(list(system))), asked


def test_a_forged_answer_gets_a_second_opinion(monkeypatch):
    """Iran's filter answers 10.10.34.36 for names whose DNS servers are in Iran, and the runner's
    resolver caches it: 6-38 names on each of 8 runners (2026-12-28), half of them alive."""
    got, asked = _answers(monkeypatch,
                          {"alive.ir": ["10.10.34.36", "2001:4188:2:600:10:10:34:36"], "dead.ir": ["10.10.34.36"],
                           "parked.example": ["0.0.0.0"], "fine.example": ["1.2.3.4"]},
                          {"alive.ir": (0, ["85.133.194.9", "85.133.194.6"]), "dead.ir": (3, []), "parked.example": (0, ["0.0.0.0"])})
    assert got == {"alive.ir": ["85.133.194.6", "85.133.194.9"], "dead.ir": [], "parked.example": ["0.0.0.0"],
                   "fine.example": ["1.2.3.4"]}
    assert "fine.example" not in {h for h, _ in asked["public"]}


def test_an_ipv6_only_name_survives_the_second_opinion(monkeypatch):
    got, _ = _answers(monkeypatch, {"six.ir": socket.gaierror(socket.EAI_AGAIN, "x")}, {"six.ir": (0, ["2a01:4f8::1"])})
    assert got == {"six.ir": ["2a01:4f8::1"]}


def test_a_temporary_failure_is_asked_again_a_missing_name_is_not(monkeypatch):
    got, asked = _answers(monkeypatch, {"wobbly.ir": socket.gaierror(socket.EAI_AGAIN, "temporary"),
                                        "gone.ir": socket.gaierror(socket.EAI_NONAME, "no such name")},
                          {"wobbly.ir": (0, ["1.2.3.4"])})
    assert got == {"wobbly.ir": ["1.2.3.4"], "gone.ir": []}
    assert asked["system"].count("gone.ir") == 1 and {h for h, _ in asked["public"]} == {"wobbly.ir"}


def test_without_a_public_resolver_the_system_is_asked_again(monkeypatch):
    fake, seen = _resolver(set(), 0, fail_first={"wobbly"})
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    monkeypatch.setattr(netinfo, "DOH", "http://127.0.0.1:1/resolve")
    assert asyncio.run(netinfo.resolve_all(["wobbly"])) == {"wobbly": ["1.2.3.4"]} and seen.count("wobbly") == 2


def test_a_forged_answer_stays_rejected_when_nobody_knows_better(monkeypatch):
    got, _ = _answers(monkeypatch, {"x.ir": ["10.10.34.36"]}, {})
    assert pipeline.select_addresses(got["x.ir"]) == ([], "non-public-ip")


# ── 4. "too many requests" is not "dead URL" ───────────────────────────────

def _fetch(statuses, headers=None):
    hits = []

    async def main():
        async def handler(_):
            hits.append(time.monotonic())
            code = statuses[min(len(hits), len(statuses)) - 1]
            if code == 200:
                return web.Response(text=f"tg://proxy?server=a.b&port=443&secret={'00' * 16}")
            return web.Response(status=code, headers=headers or {})
        import aiohttp
        app = web.Application()
        app.router.add_get("/", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            async with aiohttp.ClientSession() as s:
                return await _get(s, Source("t", f"http://127.0.0.1:{port}/"), backoff=0.01)
        finally:
            await runner.cleanup()
    return asyncio.run(main()), hits


@pytest.mark.parametrize("code", [429, 408, 503])
def test_transient_refusals_are_retried(code):
    rep, hits = _fetch([code, code, code, 200])
    assert rep.status == "ok" and rep.found == 1 and len(hits) == 4


@pytest.mark.parametrize("code", [404, 410, 403])
def test_a_dead_url_is_asked_once(code):
    rep, hits = _fetch([code])
    assert rep.status == "fail" and rep.http == code and len(hits) == 1


def test_retry_after_is_respected_but_bounded():
    rep, hits = _fetch([429, 200], {"Retry-After": "1"})
    assert rep.status == "ok" and 0.9 < hits[1] - hits[0] < 3


# ── 5. a collapsed run must not replace a good release ─────────────────────

def _release(tmp_path, servers, age_min, now=1_000_000):
    import json
    f = tmp_path / "index.json"
    f.write_text(json.dumps({"updated_unix": now - age_min * 60, "funnel": {"verified_servers": servers}}))
    return f


@pytest.mark.parametrize("before,now_servers,age,blocked", [
    (718, 239, 15, True),       # the real event of 2026-12-20
    (718, 239, 46, False),      # it lasts: accept it
    (718, 480, 15, False),      # the four smaller dips of 2026-12-24..26
    (50, 24, 15, True),
])
def test_collapse_guard(tmp_path, before, now_servers, age, blocked):
    from tgproxy.__main__ import collapsed
    assert bool(collapsed(_release(tmp_path, before, age), now_servers, 1_000_000)) is blocked


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"funnel": 5}', '{"funnel": {"verified_servers": "x"}, "updated_unix": 1}'])
def test_collapse_guard_ignores_an_unusable_index(tmp_path, text):
    from tgproxy.__main__ import collapsed
    f = tmp_path / "index.json"
    f.write_text(text)
    assert collapsed(f, 1, 1_000_000) is None
    assert collapsed(tmp_path / "missing.json", 1, 1_000_000) is None


# ── 6. found while reviewing the fixes above ───────────────────────────────

def test_aliases_with_one_secret_share_their_dials():
    """65 names of one server set (`*.meli-n12.info`) must cost 7 dials a run, not 21."""
    calls = []

    async def prober(ip, port, secret, **_):
        calls.append(ip)
        return OK
    addrs = [f"9.9.{i}.9" for i in range(7)]
    recs = [rec(f"alias{i}", addrs, sec(5)) for i in range(65)]
    asyncio.run(probe_records(recs, Config(rounds=3, gap=0), prober))
    assert all(r.verified for r in recs) and sorted(calls) == sorted(addrs)


def test_links_with_different_secrets_spread_over_the_addresses():
    first = []

    async def prober(ip, port, secret, **_):
        first.append(ip)
        return OK
    addrs = [f"9.9.{i}.9" for i in range(8)]
    recs = [rec(f"h{i}", addrs, Secret.from_binary(proxy_id(("x", i, b"")).encode()[:12] + b"abcd")) for i in range(80)]
    asyncio.run(probe_records(recs, Config(rounds=1, gap=0), prober))
    # one round tests every address of every link: 80 dials each, whatever the start
    assert {first.count(a) for a in addrs} == {80}
    starts = {pipeline._targets_of_round(r, 0, 3)[0][0] for r in recs}
    assert len(starts) == 8


def test_a_remembered_faketls_link_is_not_dropped_for_classic_ones(monkeypatch):
    tls = Proxy("5.1.1.1", 443, Secret.from_binary(b"\xee" + bytes(16) + b"a.b"), frozenset())
    plain = [P("5.1.1.1", i) for i in range(1, 4)]
    res = _run(monkeypatch, plain, [tls], _known(tls, *plain))
    assert [r.proxy.secret.kind for r in res.records if "memory" in r.proxy.sources] == ["faketls"]


def test_a_damaged_source_entry_costs_its_history_not_the_run():
    s = State({"version": 1, "sources": {"a": {"found": [1], "working": [1], "last": "yesterday"},
                                         "b": {"found": [1], "working": [1], "last": 1_000}}})
    s.finish_run(2_000)
    assert set(s.sources) == {"b"}


def test_state_stays_below_its_size_cap(monkeypatch):
    from tgproxy import state
    monkeypatch.setattr(state, "MAX_TRACKED", 3)
    s = State()
    for i in range(5):
        s.record(f"p{i}", True, 1_000 + i, 5)
    s.finish_run(2_000)
    assert set(s.proxies) == {"p2", "p3", "p4"}          # the longest silent ones went
