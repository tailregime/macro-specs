"""Build the English TailRegime GitHub Pages artifact from public repository inputs."""

import argparse
from html import escape
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import textwrap
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from render_skill import ROOT, catalog, lineage, units


BASE = "https://tailregime.com"
REPO = "https://github.com/tailregime/macro-specs"
GOTCHAS_DOC = f"{REPO}/blob/main/DATA_GOTCHAS.md"
GLAMA = "https://glama.ai/mcp/servers/tailregime/macro-specs"
X_HANDLE = "@tailregime"
X_PROFILE = "https://x.com/tailregime"
CONTACT = "research@tailregime.com"
ORG_ID = f"{BASE}/#organization"
WEBSITE_ID = f"{BASE}/#website"
SAME_AS = (
    "https://github.com/tailregime",
    REPO,
    X_PROFILE,
    "https://www.reddit.com/user/tailregime/",
    "https://news.ycombinator.com/user?id=tailregime",
    "https://tailregime.substack.com",
    GLAMA,
)
HOME_DOCUMENT_TITLE = "TailRegime | Public U.S. Macro Data Specs, PIT Rules & MCP Tools"
HOME_HEADING = "TailRegime: U.S. macro specs & PIT rules"
HOME_DESCRIPTION = (
    "TailRegime documents public U.S. macro data specs, unit traps, revision lags, "
    "and PIT rules across Fed, Treasury, FDIC, SEC, and FRED for quants & AI agents."
)
HOME_INTRO = (
    "TailRegime is an open-source reference for quant researchers, developers, and AI coding and macro agents "
    "working with public U.S. data from the Fed, Treasury, FDIC, SEC EDGAR, and FRED. "
    "Use 36 indicator spec pages, public data gotchas, point-in-time regime rules, and a 4-tool read-only MCP "
    "server to stop unit bugs, revision leaks, and silent look-ahead."
)
CF_WEB_ANALYTICS_TOKEN = "c8c1aab28e02483bbf4de92730d8a324"
OG_CARD = "og-card.png"
GOTCHAS = "gotchas/index.html"
NOT_FOUND = "404.html"
DISCLAIMER = "Public U.S. macro data specifications for research and engineering reference only; not investment advice."
FAVICON = """\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48">
  <rect width="48" height="48" rx="9" fill="#0F172A"/>
  <path d="M10 32h9v-8h9v-8h10" fill="none" stroke="#F8FAFC" stroke-width="3"/>
  <circle cx="38" cy="16" r="4" fill="#1D4ED8"/>
</svg>
"""
DOMAINS = {
    "usd_liquidity": "USD liquidity",
    "ai_capex_credit": "AI capex and credit",
    "dealer_plumbing": "Dealer plumbing",
    "bank_cre_stress": "Bank CRE stress",
    "private_credit": "Private credit",
}
COMPASS = "regime-rules/ust-duration-compass/index.html"
VOYAGER = "research/voyager-track2/index.html"
RULE_DOC = "regime_rules/ust_duration_compass/README.md"
PROPOSAL = "docs/voyager-track2-proposal.md"
DIFF_DOC = "docs/naive-vs-asof-diff.md"
EVAL_DOC = "evals/voyager-offline/README.md"
INSTALL = "python -m pip install .\ntailregime-mcp"
PIT_CASES = {
    "Millions vs. billions": (
        "millions-vs-billions", "How do you normalize Fed balance-sheet units?",
        "Divide Fed assets and the TGA by 1,000 to convert USD millions to USD billions. "
        "Divide the NY Fed operation amount by one billion when it arrives in source dollars. "
        "The FRED comparison series already reports ON RRP in USD billions.",
        "usd_liquidity/net_liquidity",
    ),
    "Liquidity drain": (
        "liquidity-drain", "Why subtract TGA and ON RRP from Fed assets?",
        "Both balances drain liquidity in this proxy. Subtract the Wednesday-ending weekly average TGA "
        "and Wednesday's Treasury ON RRP award from that Wednesday's Fed assets. "
        "Treasury DTS daily closes measure a different balance.",
        "usd_liquidity/net_liquidity",
    ),
    "Rate spread and date join": (
        "rate-spread-and-date-join", "How do you align SOFR and IORB for a basis-point spread?",
        "Join observations on their effective date after both rates are published. The fixture has no IORB "
        "observation on the query date, so the spread is missing. Multiply the matched percentage-point "
        "difference by 100 to obtain basis points.",
        "usd_liquidity/sofr_iorb",
    ),
    "Release-time cutoff": (
        "release-time-cutoff", "When does Wednesday H.4.1 data become available?",
        "The fixture queries the Wednesday data one second before its scheduled Thursday release. "
        "The previous published observation remains the latest admissible value. Use "
        "the actual release time and account for holiday changes.",
        "usd_liquidity/fed_assets",
    ),
    "Holiday missing value": (
        "holiday-missing-value", "How should a holiday gap in standing repo data be handled?",
        "The fixture's dot represents a missing observation. Keep the gap instead of treating it "
        "as a recorded zero-dollar operation. Zero is valid only when the source reports it.",
        "usd_liquidity/standing_repo",
    ),
}
FEDERAL_HOSTS = ("gov", "federalreserve.org", "newyorkfed.org", "stlouisfed.org")
CJK = re.compile(
    r"[\u1100-\u11ff\u2e80-\u2fdf\u3000-\u30ff\u3100-\u318f\u31a0-\u31ff"
    r"\u3400-\u4dbf\u4e00-\u9fff\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff\ufe30-\ufe4f\uff65-\uffdc"
    r"\U0001b000-\U0001b16f\U00020000-\U000323af]"
)
INLINE = re.compile(r"(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^]\n]+\]\([^\s)]+\))")
FENCE = re.compile(r"^```[^\n]*\n(.*?)^```[ \t]*$", re.MULTILINE | re.DOTALL)

CSS = """\
:root {
  color-scheme: light;
  --paper: #F8FAFC;
  --card: #FFFFFF;
  --ink: #0F172A;
  --accent: #1D4ED8;
  --border: #E2E8F0;
  --muted: #475569;
  --mono: "Cascadia Mono", Consolas, "Liberation Mono", monospace;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink);
  font: 1rem/1.62 "Aptos", "Source Sans 3", Calibri, sans-serif; }
a { color: var(--accent); text-underline-offset: .17em; overflow-wrap: anywhere; }
a:hover { text-decoration-thickness: 2px; }
a:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
.wrap { width: min(100% - 2rem, 72rem); margin-inline: auto; }
.bar { border-bottom: 1px solid var(--border); background: var(--card); }
.bar .wrap, footer .wrap { display: flex; flex-wrap: wrap; gap: .65rem 1.5rem;
  align-items: center; justify-content: space-between; padding-block: 1rem; }
.brand { color: var(--ink); font-weight: 750; text-decoration: none; font-size: 1.23rem; }
nav { display: flex; flex-wrap: wrap; gap: .4rem 1.2rem; }
nav a { font-weight: 600; }
main { padding-block: clamp(1.65rem, 5vw, 3.6rem) 3.6rem; }
article { max-width: 56rem; }
h1, h2, h3 { line-height: 1.18; margin: 0 0 .65em; }
h1 { font-size: clamp(1.95rem, 4.5vw, 3.65rem); letter-spacing: -.035em; max-width: 23ch; }
h2 { font-size: 1.45rem; letter-spacing: -.01em; }
h3 { font-size: 1.08rem; }
p { margin: 0 0 1em; }
.intro { max-width: 67ch; color: var(--muted); font-size: 1.12rem; }
.section { margin-top: 2.6rem; }
.card { background: var(--card); border: 1px solid var(--border); border-radius: .6rem;
  padding: clamp(1rem, 2vw, 1.5rem); min-width: 0; }
.catalog { columns: 2 23rem; column-gap: 1rem; }
.catalog > .card { break-inside: avoid; margin-bottom: 1rem; }
.grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 1rem; }
.links { margin: 0; padding: 0; list-style: none; }
.links li { padding-block: .45rem; border-top: 1px solid var(--border); }
.links a { display: block; }
article > h2 { margin-top: 1.6em; }
li + li { margin-top: .25em; }
.details { display: flex; flex-wrap: wrap; gap: .75rem 2rem; margin: 0; }
dt { color: var(--muted); font-size: .88rem; }
dd { margin: .15rem 0 0; }
code, pre, .numeric { font-family: var(--mono); font-variant-numeric: tabular-nums; }
.numeric { text-align: right; }
pre { background: var(--paper); border: 1px solid var(--border); padding: 1rem;
  border-radius: .35rem; white-space: pre-wrap; overflow-wrap: anywhere; }
code { overflow-wrap: anywhere; }
.table { overflow-x: auto; margin-block: 1rem; }
table { border-collapse: collapse; width: 100%; background: var(--card); }
th, td { text-align: left; border: 1px solid var(--border); padding: .6rem .75rem; }
thead th { background: var(--paper); }
footer { border-top: 1px solid var(--border); color: var(--muted); font-size: .94rem; }
footer small { flex-basis: 100%; font-size: inherit; }
.skip { position: absolute; left: -100vw; }
.skip:focus { left: 1rem; top: .5rem; padding: .4rem .7rem; background: var(--card); z-index: 1; }
@media (max-width: 42rem) {
  .grid { grid-template-columns: minmax(0, 1fr); }
  .catalog { columns: 1; }
}
"""


def public_path(path):
    return path.removesuffix("index.html") if PurePosixPath(path).name == "index.html" else path


def canonical(path):
    return f"{BASE}/{public_path(path)}"


def local(page, target):
    url = urlsplit(target)
    path = public_path(url.path)
    if page == NOT_FOUND:
        # Pages can serve this document at any missing URL, including nested paths.
        return url._replace(path=f"/{path}").geturl()
    href = posixpath.relpath(path or ".", posixpath.dirname(page) or ".")
    if not path or path.endswith("/"):
        href += "/"
    return url._replace(path=href).geturl()


def anchor(label, href):
    return f'<a href="{escape(href)}">{escape(label)}</a>'


def code(text):
    return f"<pre><code>{escape(text.strip())}</code></pre>"


def link_list(links):
    return '<ul class="links">' + "".join(f"<li>{link}</li>" for link in links) + "</ul>"


def table(rows, numeric=()):
    head, *body = rows
    header = "".join(f'<th scope="col">{value}</th>' for value in head)
    data = []
    for first, *values in body:
        cells = [f'<th scope="row">{first}</th>']
        for index, value in enumerate(values, start=1):
            cells.append(f'<td class="numeric">{value}</td>' if index in numeric else f"<td>{value}</td>")
        data.append("<tr>" + "".join(cells) + "</tr>")
    return ('<div class="table"><table><thead><tr>' + header + '</tr></thead><tbody>'
            + "\n".join(data) + "</tbody></table></div>")


def inline(text, resolve=lambda url: url):
    parts = INLINE.split(text)
    result = [escape(parts[0])]
    for token, trailing in zip(parts[1::2], parts[2::2], strict=True):
        if token.startswith("`"):
            result.append(f"<code>{escape(token[1:-1])}</code>")
        elif token.startswith("**"):
            result.append(f"<strong>{escape(token[2:-2])}</strong>")
        else:
            label, url = token[1:-1].split("](", 1)
            result.append(anchor(label, resolve(url)))
        result.append(escape(trailing))
    return "".join(result)


def table_rows(block):
    rows = [line.strip().strip("|").split("|") for line in block.splitlines()]
    return [[cell.strip() for cell in row] for row in [rows[0], *rows[2:]]]


def render_markdown(text, resolve):
    """Render the headings, lists, tables and code used by the two research documents."""
    sections = []
    for index, chunk in enumerate(FENCE.split(text)):
        if index % 2:
            sections.append(code(chunk))
            continue
        for block in re.split(r"\n\s*\n", chunk.strip()):
            if not block:
                continue
            if heading := re.fullmatch(r"(#{2,4}) (.+)", block):
                level = len(heading[1])
                sections.append(f"<h{level}>{inline(heading[2], resolve)}</h{level}>")
            elif block.startswith("|"):
                rows = [[inline(cell, resolve) for cell in row] for row in table_rows(block)]
                sections.append(table(rows, numeric=(2, 3) if rows[0][0] == "Gear" else (1, 2, 3)))
            elif match := re.match(r"(-|\d+\.) ", block):
                tag = "ul" if match[1] == "-" else "ol"
                items = re.split(r"(?m)^(?:-|\d+\.) ", block)[1:]
                elements = "".join(f"<li>{inline(' '.join(item.split()), resolve)}</li>" for item in items)
                sections.append(f"<{tag}>{elements}</{tag}>")
            else:
                sections.append(f"<p>{inline(' '.join(block.split()), resolve)}</p>")
    return "\n".join(sections)


def document(path, name, page):
    heading, _, body = (ROOT / path).read_text(encoding="utf-8").partition("\n")
    if heading != f"# {name}":
        raise ValueError(f"Unexpected document title in {path}")

    def resolve(url):
        scheme = urlsplit(url).scheme
        if scheme in ("https", "mailto"):
            return url
        if scheme or url.startswith("/"):
            raise ValueError(f"Unexpected document URL {url}")
        target = posixpath.normpath(posixpath.join(posixpath.dirname(path), url))
        routes = {RULE_DOC: COMPASS, DIFF_DOC: "index.html#pit-diffs"}
        if target in routes:
            return local(page, routes[target])
        if target == "evals/voyager-offline":
            return f"{REPO}/tree/main/{target}"
        return f"{REPO}/blob/main/{target}"

    return render_markdown(body, resolve)


def page(path, title, description, content, *, label=None, article=True, document_title=None):
    url = canonical(path)
    document_title = document_title or f"{title} | TailRegime"
    if path == NOT_FOUND:
        indexing = '<meta name="robots" content="noindex, nofollow">'
    else:
        if path == "index.html":
            meta = {
                "@context": "https://schema.org",
                "@graph": [
                    {
                        "@id": ORG_ID,
                        "@type": "Organization",
                        "alternateName": ["TailRegime Labs", X_HANDLE],
                        "description": description,
                        "email": f"mailto:{CONTACT}",
                        "logo": f"{BASE}/favicon.svg",
                        "name": "TailRegime",
                        "sameAs": list(SAME_AS),
                        "url": url,
                    },
                    {
                        "@id": WEBSITE_ID,
                        "@type": "WebSite",
                        "alternateName": "TailRegime Macro Specs",
                        "description": description,
                        "inLanguage": "en",
                        "name": "TailRegime",
                        "publisher": {"@id": ORG_ID},
                        "url": url,
                    },
                ],
            }
        else:
            meta = {"@context": "https://schema.org", "@type": "TechArticle" if article else "WebSite",
                    "name": title, "description": description, "url": url, "inLanguage": "en",
                    "publisher": {"@id": ORG_ID}}
            if label:
                meta["identifier"] = label
        structured = json.dumps(meta, ensure_ascii=True, sort_keys=True).replace("<", r"\u003c")
        indexing = (f'<link rel="canonical" href="{url}">\n'
                    f'<script type="application/ld+json">{structured}</script>')
    image = f"{BASE}/{OG_CARD}"
    open_graph = {
        "title": document_title, "description": description, "url": url,
        "type": "article" if article else "website", "site_name": "TailRegime",
        "image": image, "image:width": "1200", "image:height": "630",
    }
    twitter = {
        "card": "summary_large_image", "site": X_HANDLE,
        "title": document_title, "description": description, "image": image,
    }
    social = "\n".join(
        f'<meta {attribute}="{prefix}:{name}" content="{escape(value)}">'
        for attribute, prefix, fields in (("property", "og", open_graph), ("name", "twitter", twitter))
        for name, value in fields.items()
    )
    token = os.getenv("TAILREGIME_CF_WEB_ANALYTICS_TOKEN", CF_WEB_ANALYTICS_TOKEN)
    beacon = ""
    if token:
        payload = escape(json.dumps({"token": token}), quote=False).replace("'", "&#x27;")
        beacon = ("<!-- Cloudflare Web Analytics -->"
                  "<script type='module' src='https://static.cloudflareinsights.com/beacon.min.js'"
                  f" data-cf-beacon='{payload}'></script><!-- End Cloudflare Web Analytics -->\n")
    index = local(path, "index.html")
    menu = [anchor(text, local(path, target)) for text, target in
            (("Catalog", "index.html#catalog"), ("Data gotchas", GOTCHAS), ("Research", "index.html#research"))]
    links = [anchor("GitHub", REPO), anchor("DATA_GOTCHAS.md", GOTCHAS_DOC),
             anchor("Glama MCP listing", GLAMA), anchor(f"X ({X_HANDLE})", X_PROFILE),
             anchor("llms.txt", local(path, "llms.txt")), anchor(CONTACT, f"mailto:{CONTACT}")]
    opening, closing = ("<article>", "</article>") if article else ("", "")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(document_title)}</title>
<meta name="description" content="{escape(description)}">
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
{indexing}
{social}
<style>
{CSS}</style>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="bar"><div class="wrap">
<a class="brand" href="{index}">TailRegime</a>
<nav aria-label="Catalog navigation">{''.join(menu)}</nav>
</div></header>
<main id="main" class="wrap">{opening}
<h1>{escape(title)}</h1>
{content}
{closing}</main>
<footer><div class="wrap"><nav aria-label="Resources">{''.join(links)}</nav>
<small>{DISCLAIMER}</small></div></footer>
{beacon}</body>
</html>
"""


def is_federal_reference(url):
    host = urlsplit(url).hostname or ""
    return any(host == domain or host.endswith(f".{domain}") for domain in FEDERAL_HOSTS)


def source_section(sources):
    federal = [url for url in sources if is_federal_reference(url)]
    other = [url for url in sources if url not in federal]
    groups = []
    for name, urls in (("Federal and Federal Reserve references", federal), ("Other source references", other)):
        if urls:
            links = [f"<code>{escape(url)}</code>" if "{" in url else anchor(url, url) for url in urls]
            groups.append(f"<h3>{name}</h3>{link_list(links)}")
    note = "" if federal else "<p>This specification has no federal source in the catalog metadata.</p>"
    return f"<h2>Source lineage</h2><p>References from <code>meta.sources</code>.</p>{note}{''.join(groups)}"


def mcp_call(key):
    params = {"name": "get_indicator_spec", "arguments": {"indicator_id": key}}
    return "<h2>MCP tool call</h2><p>Parameters for <code>tools/call</code>.</p>" + code(json.dumps(params, indent=2))


def indicator(path, key, module, spec, specs):
    source = lineage(module, spec, specs)
    profile = source["pit_profile"] or {}
    metadata = [("Domain", DOMAINS[module]), ("Frequency", spec["frequency"]), ("Units", units(spec)),
                ("Revision risk", profile.get("revision_risk", "Unrated in the catalog"))]
    if profile:
        metadata.append(("Typical publication lag", f"{profile['typical_lag_days']} days"))
    summary = "".join(f"<div><dt>{field}</dt><dd>{escape(value)}</dd></div>" for field, value in metadata)
    timing = source["release_timing"]
    timing_html = f"<p>{escape(timing)}</p>" if isinstance(timing, str) else code(json.dumps(timing, indent=2))
    caveats = spec.get("caveats", [])
    caveats = [caveats] if isinstance(caveats, str) else caveats
    notes = dict.fromkeys([profile.get("revision_note") or spec.get("revision"), *caveats, *spec.get("pitfalls", [])])
    notes_html = "".join(f"<li>{escape(note)}</li>" for note in notes if note)
    definition = spec.get("definition")
    description = textwrap.shorten(definition or spec["formula"], 155, placeholder="…")
    intro = f'<p class="intro">{escape(definition)}</p>' if definition else ""
    content = f"""{intro}<dl class="details card">{summary}</dl>
<h2>Formula</h2>{code(spec["formula"])}
<h2>Publication timing and caveats</h2>{timing_html}<ul>{notes_html}</ul>
{source_section(source["urls"])}
{mcp_call(key)}"""
    return page(path, spec["name"], description, content, label=key)


def pit_pages():
    diff = (ROOT / DIFF_DOC).read_text(encoding="utf-8")
    block = "\n".join(line for line in diff.splitlines() if line.startswith("|"))
    _, *rows = table_rows(block)
    if [row[0] for row in rows] != list(PIT_CASES):
        raise ValueError("The static PIT pages must match the five published fixture rows")
    for label, query, naive, corrected, cause in rows:
        slug, title, fix, spec = PIT_CASES[label]
        path = f"gotchas/{slug}/index.html"
        columns = [["Query", "Naive script", "TailRegime spec / As-Of"],
                   [inline(query), escape(naive), escape(corrected)]]
        read_spec = anchor("Related indicator specification", local(path, f"specs/{spec}/index.html"))
        fixtures = anchor("Frozen fixture inputs", f"{REPO}/blob/main/usd_liquidity/golden_vectors.json")
        diff_link = anchor("Published comparison", f"{REPO}/blob/main/{DIFF_DOC}")
        traps = anchor("Data gotchas reference", f"{REPO}/blob/main/DATA_GOTCHAS.md")
        content = f"""<p class="intro">{escape(cause)}.</p>
<h2>Reproducible fixture</h2>
<p>Both columns use the same synthetic inputs and query.</p>{table(columns, numeric=(1, 2))}
<h2>How to handle it</h2><p>{escape(fix)}</p>
<h2>Verify offline</h2>{code("python evals/voyager-offline/verify_offline.py")}
<p>{read_spec} · {fixtures} · {diff_link} · {traps}</p>"""
        yield path, label, page(path, title, fix, content, label=slug)


def home(groups):
    path = "index.html"
    cards = []
    for name, group in groups[:-2]:
        links = link_list(anchor(title, local(path, url)) for title, url in group)
        cards.append(f'<section class="card"><h3>{escape(name)}</h3>{links}</section>')
    gotchas, research = [link_list(anchor(title, local(path, url)) for title, url in group) for _, group in groups[-2:]]
    content = f"""<p class="intro">{escape(HOME_INTRO)}</p>
<section class="section" id="catalog">
<h2>Indicator catalog</h2><div class="catalog">{''.join(cards)}</div>
</section>
<div class="grid section">
<section id="pit-diffs" class="card"><h2>Point-in-time failures</h2>
<p>Five offline fixture diffs plus the full {anchor("DATA_GOTCHAS.md", GOTCHAS_DOC)} reference.</p>{gotchas}</section>
<section id="research" class="card"><h2>Rules and research</h2>{research}</section>
</div>
<section class="section" id="mcp"><h2>Install the read-only MCP server</h2>
<p>Exposes four read-only tools (<code>list_indicators</code>, <code>get_indicator_spec</code>, <code>get_latest_snapshot</code>, and <code>evaluate_regime</code>) from a local checkout of {anchor("tailregime/macro-specs", REPO)} using Python 3.12 or later.</p>
{code(INSTALL)}</section>"""
    return page(path, HOME_HEADING, HOME_DESCRIPTION, content, article=False, document_title=HOME_DOCUMENT_TITLE)


def not_found():
    description = "The requested page could not be found."
    links = [("Home", "index.html"), ("Catalog", "index.html#catalog"),
             ("Data gotchas", GOTCHAS), ("llms.txt", "llms.txt")]
    content = f'<p class="intro">{description}</p>' + link_list(
        anchor(title, local(NOT_FOUND, path)) for title, path in links
    )
    return page(NOT_FOUND, "Page not found", description, content, article=False)


def build():
    specs = catalog()
    files = {"CNAME": "tailregime.com\n", ".nojekyll": "", "favicon.svg": FAVICON, NOT_FOUND: not_found()}
    groups = {domain: [] for domain in DOMAINS}
    compass_title = "U.S. Treasury duration compass"
    proposal_title = "TailRegime technical collaboration brief"

    for key, (module, spec) in specs.items():
        if key == "ust_duration_compass":
            continue
        path = f"specs/{module}/{key}/index.html"
        files[path] = indicator(path, key, module, spec, specs)
        groups[module].append((spec["name"], path))

    gotchas = []
    for path, label, html in pit_pages():
        files[path] = html
        gotchas.append((label, path))
    description = "Five synthetic replays show how source units and observation timing change macro data results."
    case_links = link_list(anchor(label, local(GOTCHAS, path)) for label, path in gotchas)
    files[GOTCHAS] = page(GOTCHAS, "Point-in-time data gotchas", description,
                         f'<p class="intro">{description}</p>{case_links}', article=False)

    rule = document(RULE_DOC, compass_title, COMPASS) + mcp_call("ust_duration_compass")
    files[COMPASS] = page(COMPASS, compass_title, "Vintage-gated duration rule with frozen IS and OOS results.",
                          rule, label="ust_duration_compass")
    docker = FENCE.findall((ROOT / EVAL_DOC).read_text(encoding="utf-8"))[0]
    proposal = document(PROPOSAL, proposal_title, VOYAGER) + (
        '<h2 id="docker">Offline Docker verification</h2><p>Run from the repository root.</p>' + code(docker))
    files[VOYAGER] = page(VOYAGER, "Voyager Track 2 technical collaboration brief",
                         "TailRegime's proposal for a reproducible GPT-Ada point-in-time macro evaluation.", proposal)

    groups = [(DOMAINS[module], group) for module, group in groups.items()]
    groups += [("Synthetic replay cases", gotchas),
               ("Research pages", [(compass_title, COMPASS), ("Voyager Track 2 collaboration brief", VOYAGER)])]
    files["index.html"] = home(groups)

    lines = ["# TailRegime", "",
             "> Open-source public U.S. macro indicator specifications, data gotchas, release-timing controls, "
             "point-in-time regime rules, and a 4-tool read-only MCP server for quant researchers, developers, and AI agents.", "",
             f"- [Catalog]({BASE}/)", f"- [Data gotchas]({canonical(GOTCHAS)})",
             f"- [DATA_GOTCHAS.md]({GOTCHAS_DOC})", f"- [GitHub repository]({REPO})",
             f"- [Glama MCP listing]({GLAMA})", f"- [X ({X_HANDLE})]({X_PROFILE})",
             "", "## MCP installation", "", "Install from a local checkout with Python 3.12 or later.", "",
             "```sh", INSTALL, "```", "", "Read a definition with get_indicator_spec and the indicator ID."]
    for name, group in groups:
        lines.extend(("", f"## {name}", ""))
        lines.extend(f"- [{title}]({canonical(url)})" for title, url in group)
    files["llms.txt"] = "\n".join(lines) + "\n"
    urls = {canonical(path) for path in files if path.endswith(".html") and path != NOT_FOUND}
    urls.add(f"{BASE}/llms.txt")
    sitemap = ET.Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")
    for url in sorted(urls):
        ET.SubElement(ET.SubElement(sitemap, "url"), "loc").text = url
    ET.indent(sitemap, space="  ")
    files["sitemap.xml"] = ET.tostring(sitemap, encoding="UTF-8", xml_declaration=True).decode("utf-8") + "\n"
    files["robots.txt"] = f"User-agent: *\nAllow: /\nSitemap: {BASE}/sitemap.xml\n"
    for path, content in files.items():
        if CJK.search(content):
            raise ValueError(f"CJK characters in generated file {path}")
    encoded = {path: content.encode("utf-8") for path, content in files.items()}
    encoded[OG_CARD] = (ROOT / "docs/assets" / OG_CARD).read_bytes()
    return encoded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check the generated tree without writing")
    parser.add_argument("--output", type=Path, default=ROOT / "site", help="Output directory (default: site)")
    args = parser.parse_args()
    files = build()
    output = args.output
    if output.is_symlink() or (output.exists() and not output.is_dir()):
        parser.exit(1, f"Expected a site output directory at {output}\n")
    for path in output.rglob("*"):
        relative = path.relative_to(output).as_posix()
        if path.is_symlink() or (not path.is_dir() and relative not in files):
            parser.exit(1, f"Unexpected site output {relative}. Move it or build into a clean directory.\n")
    for name, content in files.items():
        path = output / PurePosixPath(name)
        if args.check:
            if not path.is_file() or path.read_bytes() != content:
                parser.exit(1, f"Missing or stale site file: {name}\n")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    action = "Verified" if args.check else "Built"
    print(f"{action} {sum(name.endswith('.html') for name in files)} HTML pages.")


if __name__ == "__main__":
    main()
