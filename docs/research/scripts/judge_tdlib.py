"""Independent judge: does Telegram's own library connect through the published links?

    python docs/research/scripts/judge_tdlib.py verified/proxies.json [older/proxies.json] [--sample 300]

TDLib `testProxy` (no login) on a random sample, with the hostname as published
and one second try. With an older file only links that are new since then are
judged. 2026-12-28: 97.7 % and 96.3 % of new links, 98.5 % of the old list.
"""
import argparse
import collections
import json
import random
import time

import tdjson

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("new")
ap.add_argument("old", nargs="?")
ap.add_argument("--sample", type=int, default=300)
ap.add_argument("--parallel", type=int, default=4)  # testProxy does a full DH exchange; more only measures the CPU
a = ap.parse_args()
key = lambda r: (r["server"], r["port"], r["secret"])  # noqa: E731
rows = json.load(open(a.new))
if a.old:
    known = {key(r) for r in json.load(open(a.old))}
    rows = [r for r in rows if key(r) not in known]
sample = random.sample(rows, min(a.sample, len(rows)))
tdjson.td_execute(json.dumps({"@type": "setLogVerbosityLevel", "new_verbosity_level": 0}).encode())
client = tdjson.td_create_client_id()


def ask(todo, tag):
    queue, live, out, t0 = list(todo), set(), {}, time.time()
    while (queue or live) and time.time() - t0 < 1800:
        while queue and len(live) < a.parallel:
            i = queue.pop()
            live.add(i)
            tdjson.td_send(client, json.dumps({
                "@type": "testProxy", "@extra": f"{tag}{i}", "dc_id": 2, "timeout": 10,
                "proxy": {"@type": "proxy", "server": sample[i]["server"], "port": sample[i]["port"],
                          "type": {"@type": "proxyTypeMtproto", "secret": sample[i]["secret"]}}}).encode())
        if got := tdjson.td_receive(0.3):
            o = json.loads(got)
            if str(o.get("@extra", "")).startswith(tag):
                i = int(o["@extra"][len(tag):])
                live.discard(i)
                out[i] = "ok" if o["@type"] == "ok" else o.get("message", "")
    return out


first = ask(range(len(sample)), "a")
second = ask([i for i, m in first.items() if m != "ok"], "b")
ok = sum(m == "ok" for m in [*first.values(), *second.values()])
print(f"{ok} of {len(sample)} connect ({100 * ok / max(1, len(sample)):.1f} %); "
      f"still failing: {collections.Counter(m for m in second.values() if m != 'ok').most_common(5)}")
tdjson.td_send(client, json.dumps({"@type": "close"}).encode())  # an open client aborts the interpreter at exit
t0 = time.time()
while time.time() - t0 < 20 and "authorizationStateClosed" not in str(tdjson.td_receive(0.5)):
    pass
