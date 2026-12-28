from tgproxy.readme import BEGIN, END, render

IDX = {"updated": "2026-01-01T00:00:00Z", "rounds": 3, "runner": {"loc": "DE", "colo": "FRA"},
       "funnel": {"links_collected": 10, "unique_servers_probed": 5, "verified_links": 4,
                  "verified_servers": 2, "verified_ips": 2, "top_ip_share": {"links": 3, "share": 0.75}},
       "tiers": {"verified": {"count": 4}}, "countries": {"DE": {"count": 4, "flag": "🇩🇪", "url": "u"}}}


def test_only_live_block_changes():
    tpl = f"head\n{BEGIN}\nold\n{END}\ntail"
    out = render(tpl, IDX, "en")
    assert out.startswith("head\n") and out.endswith("\ntail")
    assert "old" not in out and "75.0%" in out and "all 3 rounds" in out
    assert render(out, IDX, "en") == out  # idempotent


def test_farsi_block():
    out = render(f"{BEGIN}{END}", IDX, "fa")
    assert "همهٔ 3 دور" in out and "DE" in out


def test_labels_say_ip_and_network_not_operator():
    idx = {**IDX, "funnel": {**IDX["funnel"], "top_network_share": {"network": "AS24940", "links": 4, "share": 1.0}}}
    en = render(f"{BEGIN}{END}", idx, "en")
    fa = render(f"{BEGIN}{END}", idx, "fa")
    assert "operator" not in en and "اپراتور" not in fa
    assert "single IP" in en and "`AS24940`" in en and "100.0%" in en
    assert "پرتکرارترین IP" in fa and "`AS24940`" in fa


def test_old_index_without_network_share_still_renders():
    assert "network" not in render(f"{BEGIN}{END}", IDX, "en")


def test_russian_block():
    out = render(f"{BEGIN}{END}", IDX, "ru")
    assert "всех 3 раундах" in out and "DE" in out and "75.0%" in out


def test_remembered_links_are_shown_apart_in_every_language():
    idx = {**IDX, "funnel": {**IDX["funnel"], "links_remembered": 1234}}
    for lang, word in (("en", "remembered"), ("fa", "به‌یادمانده"), ("ru", "из памяти")):
        with_, without = render(f"{BEGIN}{END}", idx, lang), render(f"{BEGIN}{END}", IDX, lang)
        assert word in with_ and "1,234" in with_ and word not in without, lang


def test_source_count_and_credits_match_the_registry():
    """The prose said "24 sources" and thanked a repository that had been gone for weeks."""
    import re
    from pathlib import Path
    from tgproxy.sources import SOURCES
    gh = [s for s in SOURCES if s.kind == "github"]
    tg = [s for s in SOURCES if s.kind == "telegram"]
    west = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
    root = Path(__file__).resolve().parent.parent / "templates"
    for name, head in (("README.md", "1. **Fetch**"), ("README_FA.md", "1. **دانلود**"), ("README_RU.md", "1. **Загрузка**")):
        s = (root / name).read_text(encoding="utf-8")
        at = s.index(head) + len(head)
        step = s[at:s.index("\n2. ", at)].translate(west)
        assert [int(n) for n in re.findall(r"\d+", step.replace("404", ""))] == [len(SOURCES), len(gh), len(tg)], name
        credits = s[s.index("## 🙌"):s.index("## 📜")]
        for x in SOURCES:
            who = x.url.split("/")[3] if x.kind == "github" else x.url.rsplit("/", 1)[1]
            assert who in credits, (name, who)
        assert str(len(SOURCES)) in credits.translate(west), name
        for gone in ("tgproxypink", "whitegramseo", "Myporoxy"):
            assert gone not in credits, (name, gone)


def test_write_readmes_writes_every_language(tmp_path):
    from pathlib import Path
    from tgproxy.readme import LANGS, write_readmes
    root = Path(__file__).resolve().parent.parent
    write_readmes(IDX, root, tmp_path)
    for tpl, dst, _ in LANGS:
        assert (root / "templates" / tpl).exists(), tpl
        txt = (tmp_path / dst).read_text(encoding="utf-8")
        assert BEGIN in txt and END in txt
        assert IDX["updated"] in txt   # the live block was actually rendered


def test_every_rendered_readme_is_a_publishable_output():
    """The publisher refuses to touch files outside OUTPUT_PATHS; a README the
    renderer writes but the workflow does not list would be silently dropped."""
    import re
    from pathlib import Path
    from tgproxy.readme import LANGS
    wf = (Path(__file__).resolve().parent.parent / ".github/workflows/update.yml").read_text()
    paths = re.search(r'OUTPUT_PATHS: "([^"]+)"', wf).group(1).split()
    for _, dst, _ in LANGS:
        assert dst in paths, dst


# ------------------------------------------------------------------ template links
def _slugs(md):
    """GitHub heading anchors: lower-case, keep letters/marks/numbers/connectors, '-' and spaces
    (spaces -> '-'), drop everything else. Marks matter: in '🛡️ Security' the emoji is dropped
    but its variation selector U+FE0F (a mark) stays, so GitHub's id starts with U+FE0F -
    verified on a rendered preview branch; a plain '-security' link does not jump there."""
    import re
    import unicodedata
    md = re.sub(r"```.*?```", "", md, flags=re.S)
    out = set()
    for h in re.findall(r"(?m)^#{1,6}\s+(.+?)\s*$", md):
        t = re.sub(r"[`*_]", "", h).strip().lower()
        t = "".join(c for c in t if c in "- " or unicodedata.category(c)[0] in "LMN" or unicodedata.category(c) == "Pc")
        out.add(t.replace(" ", "-"))
    return out


def _anchors(md):
    """Heading slugs plus explicit <a id=...> / <a name=...> anchors (GitHub keeps both)."""
    import re
    return _slugs(md) | set(re.findall(r'<a (?:id|name)="([^"]+)"', md))


def test_slugs_match_github_rendering():
    # ids observed on GitHub's render of the V15 template (preview branch, 2026-10-28)
    assert _slugs("## \U0001f6e1\ufe0f Security, privacy and honest limitations") == {"\ufe0f-security-privacy-and-honest-limitations"}
    assert _slugs("# \U0001f9ea Does it actually work?") == {"-does-it-actually-work"}
    assert _slugs("# \U0001f4ca Live metadata \u2014 `index.json`") == {"-live-metadata--indexjson"}
    assert _slugs("## Frequently asked questions") == {"frequently-asked-questions"}


def test_links_to_readme_sections_point_at_existing_headings():
    """docs/, SUPPORT.md and the discussion forms deep-link into the README;
    renaming a heading silently turns those links into 'top of page'."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    anchors = _anchors((root / "templates" / "README.md").read_text(encoding="utf-8"))
    files = [*root.glob("docs/**/*.html"), root / "docs" / "llms.txt", *root.glob("*.md"),
             *root.glob(".github/**/*.yml"), *root.glob(".github/**/*.md")]
    bad = []
    for f in files:
        if f.name.startswith("README"):
            continue
        s = f.read_text(encoding="utf-8")
        # only real links (href / markdown), not JSON-LD "@id" identifiers
        for a in re.findall(r'(?:href="|\]\()https://github\.com/0xRadikal/Free-Telegram-Proxy#([\w-]+)', s):
            if a != "readme" and a not in anchors:   # #readme is GitHub's own README anchor
                bad.append((f.relative_to(root).as_posix(), a))
    assert not bad, bad


def test_readme_internal_fragment_links_resolve():
    """'#...' links inside every template must land on a heading or an explicit anchor."""
    import re
    from pathlib import Path
    tdir = Path(__file__).resolve().parent.parent / "templates"
    for name in ("README.md", "README_FA.md", "README_RU.md"):
        s = (tdir / name).read_text(encoding="utf-8")
        anchors = _anchors(s)
        frags = re.findall(r'\]\(#([^)\s]+)\)', s) + re.findall(r'href="#([^"]+)"', s)
        assert frags, name
        bad = [a for a in frags if a not in anchors]
        assert not bad, (name, bad)


def test_legacy_readme_anchors_are_kept():
    """Ids published by earlier READMEs (linked from docs, forms, chats) keep working - in every
    language, so a '#faq' link shared in a Persian or Russian chat jumps too (non-ASCII headings
    get non-ASCII slugs, hence explicit ASCII <a id> anchors in FA/RU)."""
    from pathlib import Path
    tdir = Path(__file__).resolve().parent.parent / "templates"
    for name in ("README.md", "README_FA.md", "README_RU.md"):
        anchors = _anchors((tdir / name).read_text(encoding="utf-8"))
        for a in ("start-here--one-line", "tiers", "how-a-proxy-is-tested", "machine-readable", "run-it-yourself",
                  "honest-limits", "faq", "frequently-asked-questions", "security-privacy-and-honest-limitations",
                  "how-verification-works", "quick-start", "choose-the-right-list", "live-verification-snapshot",
                  "publishing", "community-and-credits", "why-this-project-exists"):
            assert a in anchors, (name, a)


def test_translations_match_the_english_readme():
    """FA and RU are full translations: same images and the same set of data-file URLs as EN, so a
    tier, list or asset can't silently go missing from one language."""
    import re
    _, tpls = _templates()
    assets = lambda s: set(re.findall(r'assets/readme/[\w-]+\.svg', s))  # noqa: E731
    urls = lambda s: set(re.findall(r'https://raw\.githubusercontent\.com/0xRadikal/[^\s)"<`]+', s))  # noqa: E731
    en = tpls["README.md"]
    for name in ("README_FA.md", "README_RU.md"):
        s = tpls[name]
        assert assets(s) == assets(en), (name, assets(s) ^ assets(en))
        assert urls(s) == urls(en), (name, sorted(urls(s) ^ urls(en)))
        assert s.count("<!-- LIVE:BEGIN -->") == 1 and s.count("<!-- LIVE:END -->") == 1, name


_GROW = {"channel": "https://t.me/Raydikalx", "bot": "https://t.me/configexBot",
         "star": "https://github.com/0xRadikal/Free-Telegram-Proxy"}


def _cta_positions(s):
    import re
    out = {}
    for m in re.finditer(r'<a href="([^"]+)"><img src="assets/readme/cta-([a-z0-9]+)\.svg"', s):
        out.setdefault(m.group(2), []).append((m.start(), m.group(1)))
    return out


def test_channel_bot_and_star_lead_every_readme():
    """The owner's goals (channel joins, bot starts, stars) come first in every language:
    their three cards sit above the first heading, each linking to the right place."""
    import re
    _, tpls = _templates()
    for name, s in tpls.items():
        first_heading = re.search(r"(?m)^#{1,6} ", s).start()
        pos = _cta_positions(s)
        for card, url in _GROW.items():
            assert pos.get(card), (name, card)
            at, href = pos[card][0]
            assert at < first_heading, (name, card, "not above the first heading")
            assert href == url, (name, card, href)


def test_english_readme_card_layout():
    """EN: channel/bot/star on top and again in the closing block; dashboard + Top 100 with the quick start."""
    from pathlib import Path
    s = (Path(__file__).resolve().parent.parent / "templates" / "README.md").read_text(encoding="utf-8")
    pos = _cta_positions(s)
    start, live = s.index("Start here"), s.index("<!-- LIVE:BEGIN -->")
    closing = s.index("Three taps keep this running")
    for card in ("dashboard", "top100"):
        assert len(pos[card]) == 1 and start < pos[card][0][0] < live, card
    for card in _GROW:
        assert len(pos[card]) == 2, card
        assert pos[card][0][0] < start and pos[card][1][0] > closing, card


def test_sister_project_banner_is_prominent_and_correct():
    """The Free-v2ray-Configs banner links to the repo, has a mobile variant, and in English sits
    right after the quick start (before the long lists), not at the bottom of the page."""
    import re
    root, tpls = _templates()
    banner = re.compile(r'<a href="https://github\.com/0xRadikal/Free-v2ray-Configs"><picture><source media="\(max-width: 600px\)" '
                        r'srcset="assets/readme/promo-v2ray-mobile\.svg" /><img src="assets/readme/promo-v2ray\.svg"')
    for name, s in tpls.items():
        assert banner.search(s), name
    en = tpls["README.md"]
    assert en.index("Start here") < banner.search(en).start() < en.index('<a id="tiers">')
    svg = (root / "assets/readme/promo-v2ray.svg").read_text(encoding="utf-8")
    assert "Free V2Ray Configs" in svg


def test_template_relative_links_resolve():
    """Every relative link/image in the README templates is either a committed
    source file or a path the publisher writes (OUTPUT_PATHS)."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    wf = (root / ".github/workflows/update.yml").read_text()
    outputs = re.search(r'OUTPUT_PATHS: "([^"]+)"', wf).group(1).split()
    for tpl in (root / "templates").glob("README*.md"):
        s = tpl.read_text(encoding="utf-8")
        refs = re.findall(r'\]\((?!https?://|#|mailto:)([^)\s#]+)', s) + \
            re.findall(r'(?:src|href)="(?!https?://|#|mailto:)([^"#]+)"', s)
        for r in refs:
            top = r.split("/")[0]
            assert (root / r).exists() or top in outputs or r in outputs, (tpl.name, r)


# ------------------------------------------------------------------ README images (assets/readme)
_SVG_DIR = "assets/readme"


def _templates():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    return root, {p.name: p.read_text(encoding="utf-8") for p in (root / "templates").glob("README*.md")}


def test_template_srcset_targets_exist():
    """<source srcset> (mobile variants) is not covered by the src/href check."""
    import re
    root, tpls = _templates()
    for name, s in tpls.items():
        for ref in re.findall(r'srcset="([^"]+)"', s):
            assert not ref.startswith(("http://", "https://")), (name, ref)   # keep relative: works on forks/branches
            assert (root / ref).is_file(), (name, ref)


def test_no_orphan_readme_assets():
    import re
    root, tpls = _templates()
    used = set()
    for s in tpls.values():
        used |= set(re.findall(r'(?:src|srcset)="(assets/readme/[^"]+)"', s))
    files = {p.relative_to(root).as_posix() for p in (root / _SVG_DIR).glob("*")}
    assert files == used, {"unused files": sorted(files - used), "missing files": sorted(used - files)}


def test_readme_svgs_are_safe_and_described():
    """GitHub serves these with a sandbox CSP; keep them self-contained anyway."""
    import re
    import xml.etree.ElementTree as ET
    root, _ = _templates()
    for p in sorted((root / _SVG_DIR).glob("*.svg")):
        s = p.read_text(encoding="utf-8")
        svg = ET.fromstring(s)
        assert svg.tag == "{http://www.w3.org/2000/svg}svg" and svg.get("viewBox"), p.name
        assert svg.find("{http://www.w3.org/2000/svg}title") is not None, p.name
        assert not re.search(r"<script|<foreignObject|\son[a-z]+\s*=|javascript:|@import", s, re.I), p.name
        refs = re.findall(r'(?:href|src)\s*=\s*"([^"]+)"|url\(\s*["\']?([^)"\']+)', s)
        for ref in (a or b for a, b in refs):
            assert ref.startswith(("#", "data:image/png;base64,")), (p.name, ref[:60])


def test_every_readme_animation_stops_under_reduced_motion():
    """SMIL (<animate>) ignores CSS media queries, so each animated element needs a class
    whose rule inside @media (prefers-reduced-motion: reduce) pins the animated property with
    !important (an author !important declaration overrides SMIL - verified in Chromium with
    --force-prefers-reduced-motion). CSS keyframe animations need animation:none there."""
    import re
    import xml.etree.ElementTree as ET
    root, _ = _templates()
    NS = "{http://www.w3.org/2000/svg}"
    for p in sorted((root / _SVG_DIR).glob("*.svg")):
        s = p.read_text(encoding="utf-8")
        media = "".join(re.findall(r"@media\s*\(\s*prefers-reduced-motion\s*:\s*reduce\s*\)\s*\{((?:[^{}]*\{[^{}]*\})*)\s*\}", s))
        rules = dict(re.findall(r"\.([\w-]+)\s*\{([^}]*)\}", media))
        if "@keyframes" in s:
            assert "animation:none" in media.replace(" ", ""), p.name
        for el in ET.fromstring(s).iter():
            anims = [c for c in el if c.tag in (NS + "animate", NS + "animateTransform", NS + "animateMotion", NS + "set")]
            if not anims:
                continue
            decl = " ".join(rules.get(c, "") for c in (el.get("class") or "").split()).replace(" ", "")
            for a in anims:
                if a.tag == NS + "animateMotion":
                    raise AssertionError(f"{p.name}: animateMotion cannot be pinned by CSS")
                attr = a.get("attributeName")
                prop = {"cx": "opacity", "cy": "opacity"}.get(attr, attr)   # travelling dots are hidden instead
                assert f"{prop}:" in decl and "!important" in decl, (p.name, el.tag, attr, decl)


def test_qr_codes_point_where_their_link_points():
    """Each QR image's payload (stated in its <desc>, decoded with OpenCV when the files were added)
    must equal the href of the link that wraps it in the README."""
    import re
    root, tpls = _templates()
    seen = 0
    for name, s in tpls.items():
        for href, src in re.findall(r'<a href="([^"]+)"><img src="(assets/readme/qr-[^"]+)"', s):
            desc = re.search(r"<desc>Scannable QR: ([^<]+)</desc>", (root / src).read_text(encoding="utf-8"))
            assert desc and desc.group(1) == href, (name, src, href)
            seen += 1
    qrs = list((root / _SVG_DIR).glob("qr-*.svg"))
    assert seen >= len(qrs)


def test_donation_qr_cards_encode_exactly_the_printed_addresses():
    """Each donate-*.svg states its payload in <desc> (decoded with OpenCV from the SVG grid and from
    Chromium renders when the cards were added). Every template must show that exact address in a
    copyable code block and embed the card — so the QR and the text are two readings of one string."""
    import re
    root, tpls = _templates()
    cards = sorted((root / _SVG_DIR).glob("donate-*.svg"))
    assert len(cards) == 3, [c.name for c in cards]
    for card in cards:
        m = re.search(r"<desc>Donation address \(([^)]+)\): ([A-Za-z0-9_-]+)</desc>", card.read_text(encoding="utf-8"))
        assert m, card.name
        addr = m.group(2)
        for name, s in tpls.items():
            assert f"```text\n{addr}\n```" in s, (name, card.name)
            assert f'src="assets/readme/{card.name}"' in s, (name, card.name)


def test_funding_file_drives_the_sponsor_button_to_the_tip_section():
    """.github/FUNDING.yml (ASK#75): valid GitHub schema keys only, at most 4 custom URLs, and
    the link lands on the README tip section whose QR cards encode the printed addresses."""
    from pathlib import Path
    import yaml
    root = Path(__file__).resolve().parent.parent
    data = yaml.safe_load((root / ".github" / "FUNDING.yml").read_text(encoding="utf-8"))
    allowed = {"github", "patreon", "open_collective", "ko_fi", "tidelift", "community_bridge", "liberapay",
               "issuehunt", "lfx_crowdfunding", "polar", "buy_me_a_coffee", "thanks_dev", "custom"}
    assert set(data) <= allowed, set(data) - allowed
    custom = data["custom"] if isinstance(data["custom"], list) else [data["custom"]]
    assert 1 <= len(custom) <= 4
    anchors = _anchors((root / "templates" / "README.md").read_text(encoding="utf-8"))
    for url in custom:
        assert url.startswith("https://github.com/0xRadikal/Free-Telegram-Proxy#"), url
        assert url.split("#", 1)[1] in anchors, url
