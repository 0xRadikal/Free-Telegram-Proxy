# Operations

Everything runs on **GitHub Actions** (US runners). The always-on server only sends a trigger.

## Pipelines

| Workflow | When | What |
|---|---|---|
| `update.yml` | `repository_dispatch: update-now` (server, every 15 min) · cron `4,19,34,49` (fallback) · manual | collect → probe ×3 → validate → size budget → rolling-squash publish → jsDelivr purge |
| `ci.yml` | every PR / push touching code | unit + TDLib differential + live integration (`test`) and full pipeline dry-run with validators (`e2e`) |
| `pages.yml` | push to `docs/**` | deploys the dashboard |
| `publication-health.yml` | cron `17,47` · manual (`max_age_minutes`) | read-only freshness/consistency check; opens one `stale-output` issue on failure, closes it on recovery |
| CodeQL (default setup) | GitHub-managed | code scanning for Python and Actions |

**Freshness gate:** cron runs are skipped if `index.json` on `main` is < 13 min old; dispatch runs if < 8 min old.
Back-to-back triggers therefore collapse into one run. `force=true` on manual runs bypasses it.
A run that still waited in the queue starts from the commit of its trigger event, so it first moves to the newest `main` when the two differ only in output files (`state.json` history must never go back); if source changed in between, it keeps its checkout.

**GeoIP:** DB-IP Lite is cached per month (`dbip-v2-YYYY-MM`) and that key is saved only with that month's files. Before DB-IP publishes a new month (hours into the 1st), runs use the newest cached month without saving it under the new key.

## Load on the tested hosts

Two operators (AS200954 and AS215133) hold about half of all `(ip, port, secret)` targets. Measured on
2026-12-28 with evenly spaced connections, each of them answers about 20 new connections per second **per
tester**, no matter how many of its addresses share the load, and silently drops the rest:

| New connections per second to one of these networks | First packet lost |
|---:|---:|
| 2 – 16 | 0 % |
| 24 | 2 – 7 % |
| 32 | 37 – 39 % |
| 48 | 51 % |

The unpaced prober (12 at once per address, all addresses in all rounds) lost 52 % there and about 1 % on every
other network, and called 468 working links dead in one run. So `tgproxy/pipeline.py` now

- starts at most `net_rate` = 10 new connections per second to one /24 (/48), and never more than 12 at once to one address
  (a network with more than 900 targets in a round is dialled just fast enough to finish in `lane_seconds` = 90 s);
- dials every address of a hostname once per run, spread over the three rounds (it was every address in every round);
- gives a link **known to work** one second try in the same round.

When `reasons.multi-ip:some-addresses-fail` or `flaky` in `health.json` grows again, measure the first-packet
loss per network (connect time ≥ 1 s) before blaming the proxies.

## Memory of working links

Public lists rotate. Of 1,432 links that had been verified within 36 h and had left every source since, 1,314
still worked on 2026-12-28. A link of the previous release (`all/tg.txt`) that passed within the last **two days**
(`state.json`) is therefore tested again even when no source lists it, at most two such links per server.
`sources: ["memory"]` marks them; `funnel.links_remembered` counts them. They pass the same test as every other
link. It also bridges source outages: on 2026-12-20 GitHub answered `429` to 14 sources and the release shrank from
718 to 239 servers for one round; four smaller dips of the same kind followed on 2026-12-24 to 26.

Second line of defence: a run that finds fewer than **half** of the servers of a release younger than 45 min
exits with code 3 and publishes nothing. If the loss is real, the third run publishes it.

## About GitHub cron (measured, not assumed)

- GitHub documents `schedule` as best-effort: delayed under load, the top of the hour is the busiest time, and queued jobs may be dropped. Minimum interval 5 min. Disabled after 60 days without repository activity in a public repo (the bot's commits count as activity).
- Measured: this repo had **0** `schedule` runs in its first ~5 h; the sibling repo Free-v2ray-Configs gets one every 2–6 h. So the server trigger is the real clock and cron is only a fallback.
- Ticks are off the top of the hour. With the 13-min gate, `4,19,34,49` gives a 15-min cadence when cron does fire (`*/10` would give 20 min — simulated).
- If the server is down **and** cron is slow, `publication-health` opens an issue after 65 min of staleness — when it gets scheduled at all; it shares the same scheduler.

## Size control
- Output is replaced, not appended: `main` = source history + exactly **one** output commit (rolling squash).
- Measured output (2026-11-17): 4,039,355 B raw (~3.9 MiB, 1,023,140 B of it `state.json`), ~590 KiB compressed. `tools/check_size.py` fails above 8 MiB total / 2 MiB per file and warns at 80%.
- `verified/` is the only tier with every alias; other tiers keep one link per server IP; `all/` is text only.
- `state.json` tracks only proxies that passed at least once; history capped at 96 checks, entries forgotten after 7 days, at most 8,000 entries.

## Server trigger (`tools/server/`)
Any always-on machine can send the event. Today another service of the author does it with the same request;
`tools/server/` is the stand-alone version, a systemd timer isolated from everything else on the server.

```bash
sudo tools/server/install.sh /path/to/file-with-token   # copies token to /etc/tgproxy-trigger/token (600)
systemctl list-timers tgproxy-trigger.timer
journalctl -u tgproxy-trigger.service -n 20
sudo systemctl disable --now tgproxy-trigger.timer      # stop
```
The script refuses a token file readable by group/others and never puts the token on a command line.
Exit codes: `0` sent · `1` transient (after 4 tries) · `2` permanent (bad token / repo).

## Repository settings applied
- Pages: source = GitHub Actions
- Ruleset `main`: no deletion, linear history (force-with-lease from the bot still allowed — same as Free-v2ray-Configs)
- Ruleset tags: no delete / update / force-push
- Squash + rebase merges only, delete branch on merge, wiki and projects off, squash commit = PR title + body, "update branch" button on
- Security: secret scanning + push protection, Dependabot alerts + security updates, private vulnerability reporting, CodeQL default setup
- Actions: default `GITHUB_TOKEN` read-only, Actions may not approve PRs, workflows from all outside contributors' PRs need approval, artifacts/logs kept 30 days
- Not available on this plan (API accepted the request but the value stayed `disabled`): secret-scanning non-provider patterns and validity checks
