"""How many new connections per second does one network answer?

    python docs/research/scripts/load_limit.py 193.23.212. 2,8,16,24,32 --seconds 20

Opens evenly spaced real probes to working proxies of verified/proxies.json whose
address starts with the prefix. A first packet that got lost shows up as a connect
time of a second or more (Linux retransmits after 1, 3 and 7 s). Compare with a
network you do not load: 0.7-0.9 % is the background. Measured on 2026-12-28:
AS200954 and AS215133 lose 0 % up to 16/s, 2-7 % at 24/s, 37-39 % at 32/s.
"""
import argparse
import asyncio
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tgproxy.probe import probe  # noqa: E402
from tgproxy.secret import Secret  # noqa: E402


async def level(targets, rate, seconds):
    async def one(t):
        r = await probe(t["ip"], t["port"], Secret.from_link(t["secret"]))
        done.append(r)
    done, tasks, t0 = [], [], time.monotonic()
    while (now := time.monotonic() - t0) < seconds:
        while len(tasks) <= now * rate:
            tasks.append(asyncio.create_task(one(random.choice(targets))))
        await asyncio.sleep(0.005)
    await asyncio.gather(*tasks)
    up = [r for r in done if r.tcp_ms is not None]
    lost = sum(r.tcp_ms >= 950 for r in up)
    print(f"{rate:5.0f}/s  probes {len(done):4}  relayed {sum(r.ok for r in done):4}  "
          f"first packet lost {100 * lost / max(1, len(up)):5.1f} %", flush=True)


async def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prefix")
    ap.add_argument("rates")
    ap.add_argument("--seconds", type=float, default=20)
    a = ap.parse_args()
    rows = json.loads((ROOT / "verified" / "proxies.json").read_text())
    targets = [r for r in rows if (r["ip"] or "").startswith(a.prefix)]
    print(len(targets), "verified links on", len({r["ip"] for r in targets}), "addresses")
    for rate in map(float, a.rates.split(",")) if targets else ():
        await level(targets, rate, a.seconds)
        await asyncio.sleep(12)


if __name__ == "__main__":
    asyncio.run(main())
