"""Rewrite the dated example run in templates/README*.md from a real release.

    python docs/research/scripts/readme_snapshot.py index.json health.json

Every number in that section (funnel, tiers, reasons, JSON excerpt, in three
languages) is computed here from the two files of ONE release; none is typed.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LANGS = {"README.md": "en", "README_FA.md": "fa", "README_RU.md": "ru"}
FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def number(v, lang, digits=None):
    s = f"{v:,.{digits}f}" if digits is not None else f"{v:,}"
    if lang == "fa":
        return s.replace(",", "٬").replace(".", "٫").translate(FA)
    if lang == "ru":
        return s.replace(",", " ").replace(".", ",")
    return s


def percent(a, b, lang, digits=1):
    s = number(100 * a / b, lang, digits)
    return f"{s}٪" if lang == "fa" else f"{s} %"


def between(s, start, end, new):
    """Replace from `start` up to (not including) `end`; both must occur exactly once from there on."""
    assert s.count(start) == 1, (s.count(start), start)
    i = s.index(start)
    j = s.index(end, i + len(start))
    return s[:i] + new + s[j:]


def section(i, h, lang):
    f, t, r, top = i["funnel"], i["tiers"], i["runner"], i["top100_info"]
    n = lambda v, d=None: number(v, lang, d)  # noqa: E731
    pool, ver, ips = f["links_collected"], f["verified_links"], f["verified_ips"]
    share = lambda v: percent(v, pool, lang, 0 if v == pool else 1)  # noqa: E731
    ip, net = f["top_ip_share"], f["top_network_share"]
    flaky, ok = h["reasons"].get("flaky", 0), f["dc_ok_any_round"]
    rounds = " / ".join(n(v) for v in h["per_round_ok_targets"])
    src = h["sources"]
    gh = sum(s["kind"] == "github" for s in src)
    back = sum(s["status"] == "ok" for s in src)
    own = sum(s["exclusive_verified_servers"] > 0 for s in src)
    sizes = " · ".join(f"`{k}` {n(v)}" for k, v in sorted(
        [*((k, m["count"]) for k, m in t.items()), ("top100", top["count"])], key=lambda x: (-x[1], x[0])))
    reasons = " · ".join(f"`{k}` {n(v)}" for k, v in sorted(h["reasons"].items(), key=lambda x: (-x[1], x[0])))
    rejected = sum(h["reasons"].values())
    assert rejected == pool - ver, "the reasons must add up to every link that was not verified"
    ts = h["timings_s"]
    mem = f.get("links_remembered", 0)
    row = lambda *c: "| " + " | ".join(c) + " |"  # noqa: E731
    cells = [(n(pool), share(pool)), (n(f["dns_ok"]), share(f["dns_ok"])), (n(f["tcp_ok"]), share(f["tcp_ok"])),
             (n(ok), share(ok)), (f"**{n(ver)}**", f"**{share(ver)}**"), (n(f["verified_servers"]), "—"), (f"**{n(ips)}**", "—")]
    if lang == "en":
        names = [f"{len(src)} sources and the memory of working links, deduplicated", "hostname resolved", "TCP connection accepted",
                 "relayed to a Telegram DC **at least once**", "relayed in **all 3** rounds → `verified/`",
                 "… as distinct servers (IP:port)", "… as distinct IPs → `resilient/`"]
        head = f'''**The two rows that matter are "verified links" and "real servers".** In the run of
`{i["updated"]}` (tested from 🇺🇸 {r["loc"]}, Cloudflare colo `{r["colo"]}`), **{n(ver)}** verified links
pointed at only **{n(f["verified_servers"])}** servers on **{n(ips)}** IPs — and a single IP held **{n(ip["links"])}** of them
(**{percent(ip["links"], ver, lang)}**). Counting links alone would have overstated the number of distinct server IPs
**{n(ver / ips, 1)}×**. That gap is the entire reason `resilient/` (one link per server IP) and the Top 100
network cap exist.
'''
        stages = ["| Stage | Links | Share of pool |", "|:--|--:|--:|"]
        notes = f'''Rounds run 20 s apart. The addresses of a hostname are spread over them and a link that fails
is not dialled again, so the distinct targets that passed (**{rounds}**) are not one set
counted three times. Only **{n(flaky)}** links ({percent(flaky, ok, lang)} of everything that ever worked) passed a round
and then failed a later one — that is the `flaky` count. For this pool, flakiness is a small
effect; aliasing is the large one.
'''
        facts = [("Tier sizes", sizes),
                 ("Top 100", f"{n(top['proven'])} of {n(top['count'])} proven (the `stable` bar) · {n(top['networks'])} networks · network cap {n(top['network_cap'])}"
                  + (" (not raised)" if top["network_cap"] == top["base_network_cap"] else " (raised to fill the list)")),
                 ("Concentration", f"largest IP {n(ip['links'])} links ({percent(ip['links'], ver, lang)} of verified) · largest network `{net['network']}`, {n(net['links'])} links ({percent(net['links'], ver, lang)})"),
                 ("Rejected** (links)", f"{reasons} — **{n(rejected)} total, exactly every link that was not verified**"),
                 ("Probing", f"{n(f['unique_targets_probed'])} distinct `(ip, port, secret)` targets · {n(f['unique_servers_probed'])} distinct servers"),
                 ("Sources", f"{len(src)} configured ({gh} GitHub + {len(src) - gh} Telegram channels) · {back} returned proxies · {own} contributed servers no other source had · {n(mem)} links came from the memory"),
                 ("Server countries", f"{n(len(i['countries']))} (by DB-IP Lite)"),
                 ("Stage timings", f"fetch {n(ts['fetch'], 2)} s · DNS {n(ts['dns'], 2)} s · probe {n(ts['probe'], 2)} s")]
    elif lang == "fa":
        names = [f"{n(len(src))} منبع و حافظهٔ لینک‌های سالم، بدون تکرار", "دامنه resolve شد", "اتصال TCP قبول شد",
                 "**دست‌کم یک بار** به دیتاسنتر تلگرام رسید", "در **هر ۳** دور رسید ← `verified/`",
                 "… به‌عنوان سرور متمایز (IP:پورت)", "… به‌عنوان IP متمایز ← `resilient/`"]
        head = (f'**دو ردیف مهم «لینک‌های تأییدشده» و «سرورهای واقعی» است.** در اجرای `{i["updated"]}` (تست از 🇺🇸 آمریکا، colo کلادفلر `{r["colo"]}`)، '
                f'**{n(ver)}** لینک تأییدشده فقط به **{n(f["verified_servers"])}** سرور روی **{n(ips)}** IP می‌رسیدند — و یک IP به‌تنهایی **{n(ip["links"])}** تا از آن‌ها را داشت '
                f'(**{percent(ip["links"], ver, lang)}**). شمردن لینک به‌تنهایی تعداد IPهای متمایز سرور را **{n(ver / ips, 1)} برابر** بیشتر نشان می‌داد. '
                'همین فاصله کل دلیل وجود `resilient/` (از هر IP یک لینک) و سقف شبکه در Top 100 است.\n')
        stages = ["| مرحله | لینک | سهم از کل |", "|:--|--:|--:|"]
        notes = (f"دورها با فاصلهٔ ۲۰ ثانیه اجرا می‌شوند. نشانی‌های هر دامنه بین دورها پخش می‌شوند و لینکی که یک دور را رد شود دوباره تست نمی‌شود؛ پس هدف‌های متمایزِ موفق در هر دور (**{rounds}**) "
                 f"یک مجموعهٔ ثابت نیستند که سه بار شمرده شده باشد. فقط **{n(flaky)}** لینک ({percent(flaky, ok, lang)} از همهٔ آن‌هایی که حتی یک بار کار کردند) یک دور را پاس کردند و در دور بعدی رد شدند — "
                 "این همان شمارهٔ `flaky` است. در این مجموعه ناپایداری اثر کوچکی است؛ اسم مستعار اثر بزرگ است.\n")
        facts = [("اندازهٔ دسته‌ها", sizes),
                 ("Top 100", f"{n(top['proven'])} از {n(top['count'])} اثبات‌شده (معیار `stable`) · {n(top['networks'])} شبکه · سقف شبکه {n(top['network_cap'])}"
                  + (" (بالا نرفت)" if top["network_cap"] == top["base_network_cap"] else " (برای پر شدن لیست بالا رفت)")),
                 ("تمرکز", f"بزرگ‌ترین IP با {n(ip['links'])} لینک ({percent(ip['links'], ver, lang)} لینک‌های تأییدشده) · بزرگ‌ترین شبکه `{net['network']}` با {n(net['links'])} لینک ({percent(net['links'], ver, lang)})"),
                 ("رد شده** (لینک)", f"{reasons} — **جمعاً {n(rejected)}، دقیقاً همهٔ لینک‌هایی که تأیید نشدند**"),
                 ("تست", f"{n(f['unique_targets_probed'])} هدف متمایز `(ip, port, secret)` · {n(f['unique_servers_probed'])} سرور متمایز"),
                 ("منابع", f"{n(len(src))} منبع ({n(gh)} فایل GitHub + {n(len(src) - gh)} کانال تلگرام) · {n(back)} منبع پروکسی برگرداندند · {n(own)} منبع سرورهایی آوردند که هیچ منبع دیگری نداشت · {n(mem)} لینک از حافظه آمد"),
                 ("کشور سرورها", f"{n(len(i['countries']))} (بر اساس DB-IP Lite)"),
                 ("زمان مراحل", f"دانلود {n(ts['fetch'], 2)} ثانیه · DNS {n(ts['dns'], 2)} ثانیه · تست {n(ts['probe'], 2)} ثانیه")]
    else:
        names = [f"источники ({len(src)}) и память о рабочих ссылках, без дубликатов", "имя хоста зарезолвилось", "TCP-соединение принято",
                 "передано в DC Telegram **хотя бы раз**", "передано во **всех 3** раундах → `verified/`",
                 "… в виде различных серверов (IP:порт)", "… в виде различных IP → `resilient/`"]
        head = f'''**Главные строки — «проверенные ссылки» и «реальные серверы».** В запуске
`{i["updated"]}` (проверка из 🇺🇸 {r["loc"]}, Cloudflare colo `{r["colo"]}`) проверенных ссылок —
**{n(ver)}**, а серверов за ними — только **{n(f["verified_servers"])}** на **{n(ips)}** IP; на один-единственный IP
приходится **{n(ip["links"])}** ссылок (**{percent(ip["links"], ver, lang)}**). Если считать только ссылки, число различных IP серверов
было бы завышено в **{n(ver / ips, 1)} раза**. Этот разрыв — вся причина существования `resilient/` (одна ссылка
на IP сервера) и ограничения по сетям в Top 100.
'''
        stages = ["| Этап | Ссылки | Доля пула |", "|:--|--:|--:|"]
        notes = f'''Раунды идут с интервалом 20 с. Адреса одного хоста распределены по раундам, а ссылку, провалившую
раунд, больше не набирают, поэтому прошедшие уникальные цели (**{rounds}**) — это не одно
и то же множество, посчитанное трижды. Прошли раунд, а потом провалили следующий, — это счётчик
`flaky` — лишь **{n(flaky)}** ссылок ({percent(flaky, ok, lang)} от всего, что хоть раз сработало). Для этого пула нестабильность —
малый эффект; дублирование — большой.
'''
        facts = [("Размеры уровней", sizes),
                 ("Top 100", f"{n(top['proven'])} из {n(top['count'])} доказанных (планка `stable`) · сетей: {n(top['networks'])} · ограничение {n(top['network_cap'])} на сеть"
                  + (" (не повышалось)" if top["network_cap"] == top["base_network_cap"] else " (повышено, чтобы заполнить список)")),
                 ("Концентрация", f"крупнейший IP — ссылок: {n(ip['links'])} ({percent(ip['links'], ver, lang)} проверенных) · крупнейшая сеть `{net['network']}` — ссылок: {n(net['links'])} ({percent(net['links'], ver, lang)})"),
                 ("Отброшено** (ссылки)", f"{reasons} — **всего {n(rejected)}, ровно все непроверенные ссылки**"),
                 ("Проверка", f"уникальных целей `(ip, port, secret)`: {n(f['unique_targets_probed'])} · различных серверов: {n(f['unique_servers_probed'])}"),
                 ("Источники", f"настроено {len(src)} (GitHub: {gh}, Telegram-каналы: {len(src) - gh}) · вернули прокси: {back} · дали серверы, которых не было ни у кого другого: {own} · ссылок из памяти: {n(mem)}"),
                 ("Страны серверов", f"{n(len(i['countries']))} (по DB-IP Lite)"),
                 ("Время этапов", f"загрузка {n(ts['fetch'], 2)} с · DNS {n(ts['dns'], 2)} с · проверка {n(ts['probe'], 2)} с")]
    table = "\n".join(stages + [row(a, *c) for a, c in zip(names, cells)]) + "\n"
    fact = "\n".join(["| | |", "|:--|:--|"] + [row(f"**{k}**" if "**" not in k else f"**{k}", v) for k, v in facts]) + "\n"
    return head, table, notes, fact, rejected


def excerpt(h):
    s = next(x for x in h["sources"] if x["id"] == "tgmtproxy")
    top = sorted(h["reasons"].items(), key=lambda x: (-x[1], x[0]))
    shown = top[:5] + [(k, v) for k, v in top[5:] if k == "flaky"]
    pairs = [f'"{k}": {v}' for k, v in shown]
    o, ts = h["operators"][0], h["timings_s"]
    return f'''```jsonc
{{
  "updated": "{h["updated"]}",
  "runner": {{ "loc": "{h["runner"]["loc"]}", "colo": "{h["runner"]["colo"]}" }},        // where the test ran from (never its IP)
  "per_round_ok_targets": {json.dumps(h["per_round_ok_targets"])},       // distinct targets that passed, per round
  "timings_s": {{ "fetch": {ts["fetch"]}, "dns": {ts["dns"]}, "probe": {ts["probe"]} }},
  "reasons": {{ {", ".join(pairs[:3])},
               {", ".join(pairs[3:])} /* … */ }},
  "sources": [
    {{ "id": "{s["id"]}", "kind": "{s["kind"]}", "status": "{s["status"]}", "http": {s["http"]}, "attempts": {s["attempts"]},
      "ms": {s["ms"]}, "found": {s["found"]}, "verified": {s["verified"]}, "exclusive_verified_servers": {s["exclusive_verified_servers"]},
      "error": {json.dumps(s["error"])} }}
    /* … {len(h["sources"]) - 1} more … */
  ],
  "operators": [ {{ "asn": {json.dumps(o["asn"])}, "org": {json.dumps(o["org"], ensure_ascii=False)}, "links": {o["links"]} }} /* … */ ],
  "geoip": "{h["geoip"]}"
}}
```
'''


def rewrite(s, i, h, lang):
    head, table, notes, fact, rejected = section(i, h, lang)
    pct = number(round(100 * i["funnel"]["verified_links"] / i["funnel"]["links_collected"]), lang)
    s = between(s, {"en": "**The two rows that matter", "fa": "**دو ردیف مهم", "ru": "**Главные строки"}[lang], "\n<details>", head)
    s = between(s, {"en": "| Stage | Links |", "fa": "| مرحله | لینک |", "ru": "| Этап | Ссылки |"}[lang], "\n</details>", table + "\n" + notes)
    s, k = re.subn({"en": r"> \*\*\d+ % is not a constant", "fa": r"> \*\*[۰-۹]+٪ یک عدد ثابت نیست", "ru": r"> \*\*\d+ % — не константа"}[lang],
                   {"en": f"> **{pct} % is not a constant", "fa": f"> **{pct}٪ یک عدد ثابت نیست", "ru": f"> **{pct} % — не константа"}[lang], s)
    assert k == 1, k
    s = between(s, "| | |\n|:--|:--|\n| **" + {"en": "Tier sizes", "fa": "اندازهٔ دسته‌ها", "ru": "Размеры уровней"}[lang], "\n</details>", fact)
    s = between(s, "```jsonc\n{\n  \"updated\"", "\n", "@@EXCERPT@@")
    s = re.sub(r"@@EXCERPT@@.*?\n```\n", lambda _: excerpt(h), s, count=1, flags=re.S)
    s, k = re.subn({"en": r"(exactly the )[\d,]+( links that were not verified)", "fa": r"(جمعشان دقیقاً )[۰-۹٬]+( لینکی است)",
                    "ru": r"(сумме дают ровно )[\d ]+( непроверенн)"}[lang], lambda m: m[1] + number(rejected, lang) + m[2], s)
    assert k == 1, (lang, k)
    return s


def main(index, health):
    i, h = json.loads(Path(index).read_text(encoding="utf-8")), json.loads(Path(health).read_text(encoding="utf-8"))
    assert i["updated"] == h["updated"], "both files must come from the same release"
    for name, lang in LANGS.items():
        p = ROOT / "templates" / name
        p.write_text(rewrite(p.read_text(encoding="utf-8"), i, h, lang), encoding="utf-8")
        print("rewritten:", p.relative_to(ROOT))


if __name__ == "__main__":
    main(*sys.argv[1:3])
