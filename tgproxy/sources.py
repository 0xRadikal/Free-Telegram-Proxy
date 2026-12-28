"""Upstream registry.

Every entry was fetched and measured before it was added, most of them on
2026-10-26 (docs/research/03-sources.md has the full table). Columns there:
listed / verified-working / unique servers / *exclusive* verified servers —
the last one is the only number that justifies a source's place here.

Sources that were measured and NOT added are listed at the bottom with the
reason, so nobody re-adds them by accident.

Fields
  id      short stable identifier (appears in proxies.json `sources`)
  url     raw URL (GitHub raw / t.me/s preview)
  kind    "github" | "telegram"
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    id: str
    url: str
    kind: str = "github"


# Pseudo source of a link that no source lists right now, tested again because it
# worked recently (tgproxy/pipeline.py). Never fetched, never in health.json `sources`.
MEMORY = "memory"

GH = "https://raw.githubusercontent.com/"
TG = "https://t.me/s/"

SOURCES: tuple[Source, ...] = (
    # ── GitHub lists (ordered by exclusive verified servers, measured) ──────
    Source("tgmtproxy", GH + "tgmtproxy/telegram-mtproto-proxy-list/main/proxies.txt"),
    Source("weltimistar", GH + "weltimistar777-crypto/MTProxy/refs/heads/main/proxy.txt"),
    Source("vestranet", GH + "MustafaBaqer/VestraNet-Nodes/main/protocols/mtproto.txt"),
    Source("weltimistar-archive", GH + "weltimistar777-crypto/MTProxy/refs/heads/main/archives.txt"),
    Source("dubblebyte", GH + "dubblebyte/free-mtproto-proxies/main/all_proxies.txt"),
    Source("ryazhapov", GH + "ryazhapov/tg-proxy-list/main/proxy.txt"),
    Source("therealwh-eu", GH + "Therealwh/MTPproxyLIST/refs/heads/main/verified/proxy_eu_verified.txt"),
    Source("surfboard", GH + "Surfboardv2ray/TGProto/refs/heads/main/proxies.txt"),
    Source("argh94-scraper", GH + "Argh94/telegram-proxy-scraper/refs/heads/main/proxy.txt"),
    Source("airuop", GH + "Airuop/MTProtoCollector/main/proxy/mtproto.json"),
    Source("solispirit", GH + "SoliSpirit/mtproto/master/all_proxies.txt"),
    Source("argh94", GH + "Argh94/Proxy-List/main/MTProto.txt"),
    Source("onlymeoneme", GH + "onlymeoneme/mtproto/refs/heads/main/all_proxies_list.txt"),
    Source("shablin", GH + "shablin/mtproto-proxy/refs/heads/main/data/valid_proxy.txt"),
    # ── added 2026-12-28; working servers that were not in our pool that day ─
    Source("mtproto-auto", GH + "moshraheem-sudo/mtproto-auto-proxies/main/proxies.txt"),              # 126
    Source("yamraj0077", GH + "yamraj0077/telegram-proxy-bot/main/mtpro_proxies.txt"),                 # 47
    Source("subharvest", GH + "Ashollii/SubHarvest/main/output/proxies.txt"),                         # 42
    Source("kort0881-history", GH + "kort0881/telegram-proxy-collector/main/data/proxy_history.json"),  # 28
    Source("good-proxies", GH + "Iliya3ProX/good_proxies/main/proxies.txt"),                          # 24
    # ── Telegram channels (public web preview, no login, no API key) ───────
    Source("tg-proxy_telegramt", TG + "proxy_telegramt", "telegram"),
    Source("tg-ProxyMTProto", TG + "ProxyMTProto", "telegram"),
    Source("tg-proxy_mtm", TG + "proxy_mtm", "telegram"),
    Source("tg-MTPROTO_MTPROXY_Telegram", TG + "MTPROTO_MTPROXY_Telegram", "telegram"),
    Source("tg-TelMTProto", TG + "TelMTProto", "telegram"),
    Source("tg-TProxyRU", TG + "TProxyRU", "telegram"),
    Source("tg-mtp4tg", TG + "mtp4tg", "telegram"),
)

# Measured and deliberately NOT included (2026-10-26):
#   ALIILAPRO/MTProtoProxy mtproto.txt   byte-identical to SoliSpirit (`cmp`)
#   Grim1313/mtproto-for-telegram        commits say "sync proxies from SoliSpirit"; 0 exclusive
#   darkvibez456/mtproto-proxy-auto      identical counts to Grim1313; 0 exclusive
#   ferhatacer90/mtproxy-list            same 900 entries as tgmtproxy (different header only)
#   kort0881/telegram-proxy-collector    0 exclusive verified servers in its proxy_*.txt (its history file has some)
#   Therealwh proxy_all_*                superset of proxy_eu with 0 extra exclusive
#   Telegram-FZ-LLC/Telegram-Proxy       0 exclusive
#   TETRIX8/mtproxy-list-updater         last updated 2026-08-31; 0 exclusive servers
#   nellimonix/mtproxy_list              AES-GCM encrypted payload
#   mtpro.xyz API                        Cloudflare 403 to non-browsers
#   V2RAYCONFIGSPOOL/TELEGRAM_PROXY_SUB  404 (repository gone)
#   several t.me channels                0 proxies in the public preview at test time
#
# Removed 2026-12-28, after 1,416 runs (2026-12-14..28) in health.json:
#   tgproxypink/telegram-proxy-list      404 in every run (repository gone)
#   whitegramseo/mtproxy-list            3 links, never a server that no other source had
#   t.me/Myporoxy                        1 link, never working
