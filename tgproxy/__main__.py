"""python -m tgproxy --out . [--rounds 3] [--gap 20]"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .links import Proxy, extract_text
from .pipeline import Config, run, runner_location
from .publish import write_outputs
from .readme import write_readmes
from .state import State


COLLAPSE = 0.5               # of the servers in the previous release
COLLAPSE_WINDOW = 45 * 60    # after that, a smaller list is the new reality


def previous_links(out: Path) -> list[Proxy]:
    """Everything the last release collected; pipeline.run() remembers what still worked."""
    try:
        return extract_text((out / "all" / "tg.txt").read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return []


def collapsed(index: Path, servers: int, now: int) -> str | None:
    """Why this run must not replace the release described by `index`, or None.

    On 2026-12-20 one bad run replaced 718 verified servers by 239 for everybody.
    A sudden loss of half the servers is a problem of the run, not of the world;
    if it lasts, the next runs publish it. Servers, not links: one operator
    adding or removing 1,000 aliases of a single machine is normal.
    """
    try:
        prev = json.loads(index.read_text(encoding="utf-8"))
        before, age = prev["funnel"]["verified_servers"], now - prev["updated_unix"]
        if 0 <= age < COLLAPSE_WINDOW and servers < COLLAPSE * before:
            return f"{servers} verified servers after {before} in the release {age // 60} min ago"
    except (OSError, ValueError, KeyError, TypeError):
        pass  # no usable previous release: nothing to protect
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tgproxy")
    ap.add_argument("--out", default=".")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--gap", type=float, default=20.0)
    ap.add_argument("--timeout", type=float, default=8.0)
    ap.add_argument("--concurrency", type=int, default=Config.concurrency)
    ap.add_argument("--min-verified", type=int, default=20,
                    help="refuse to write outputs if fewer verified links (fail-closed)")
    a = ap.parse_args(argv)
    out = Path(a.out)
    state = State.load(out / "state.json")
    previous = previous_links(out)
    cfg = Config(rounds=a.rounds, gap=a.gap, timeout=a.timeout, concurrency=a.concurrency)

    async def go():
        loc, res = await asyncio.gather(runner_location(), run(cfg, state, previous=previous))
        return loc, res

    loc, res = asyncio.run(go())
    n_ver = sum(r.verified for r in res.records)
    n_srv = len({(r.ip, r.proxy.port) for r in res.records if r.verified})
    print(f"collected={len(res.records)} targets={res.targets} rounds_ok={res.per_round_ok} verified={n_ver} "
          f"timings={res.timings}", file=sys.stderr)
    if n_ver < a.min_verified:
        print(f"refusing to publish: only {n_ver} verified (< {a.min_verified}); previous outputs untouched",
              file=sys.stderr)
        return 2
    if why := collapsed(out / "index.json", n_srv, res.started):
        print(f"::error title=Collapsed run::{why} - not publishing, previous outputs untouched", file=sys.stderr)
        return 3
    r = write_outputs(res, out, loc, state.dump())
    write_readmes(r["index"], Path(__file__).resolve().parent.parent, out)
    print(json.dumps(r["index"]["funnel"], indent=1), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
