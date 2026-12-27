"""Contracts for the isolated TailRegime Pages artifact."""

from html import escape, unescape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

from PIL import Image
import pytest

from build_site import CJK, HOME_DESCRIPTION, HOME_DOCUMENT_TITLE, ORG_ID, SAME_AS, WEBSITE_ID, X_HANDLE
from render_skill import ROOT, catalog, lineage, units


BASE = "https://tailregime.com/"
GOTCHAS = ("millions-vs-billions", "liquidity-drain", "rate-spread-and-date-join",
           "release-time-cutoff", "holiday-missing-value")
COMPASS = "regime-rules/ust-duration-compass/index.html"
VOYAGER = "research/voyager-track2/index.html"
SCRIPT = ROOT / "build_site.py"
TOKEN_ENV = "TAILREGIME_CF_WEB_ANALYTICS_TOKEN"
BEACON = "https://static.cloudflareinsights.com/beacon.min.js"
BOOKKEEPING = {"CNAME", ".nojekyll", "robots.txt", "sitemap.xml", "llms.txt", "favicon.svg", "og-card.png"}
DISCLAIMER = "Public U.S. macro data specifications for research and engineering reference only; not investment advice."


class Page(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.links = []
        self.ids = set()
        self.metadata = {}
        self.properties = {}
        self.icons = []
        self.canonical = None
        self.h1_count = 0
        self.feed(source)
        self.title = unescape(re.search(r"<title>(.*?)</title>", source)[1])
        data = re.search(r'<script type="application/ld\+json">(.*?)</script>', source)
        self.structured = json.loads(data[1]) if data else None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "html":
            self.language = attrs["lang"]
        if tag == "link":
            if attrs.get("rel") == "canonical":
                self.canonical = attrs["href"]
            if attrs.get("rel") == "icon":
                self.icons.append((attrs.get("type"), attrs["href"]))
        if tag == "meta" and "content" in attrs:
            if "name" in attrs:
                self.metadata[attrs["name"]] = attrs["content"]
            if "property" in attrs:
                self.properties[attrs["property"]] = attrs["content"]
        if tag == "a":
            self.links.append(attrs["href"])
        if "id" in attrs:
            self.ids.add(attrs["id"])
        if tag == "h1":
            self.h1_count += 1


@pytest.fixture(scope="module")
def site_env():
    env = os.environ.copy()
    env.pop(TOKEN_ENV, None)
    return env


@pytest.fixture(scope="module")
def site(tmp_path_factory, site_env):
    output = tmp_path_factory.mktemp("tailregime-site")
    subprocess.run([sys.executable, "-S", str(SCRIPT), "--output", str(output)], cwd=output, env=site_env, check=True)
    return output


def file_bytes(output):
    return {path.relative_to(output).as_posix(): path.read_bytes() for path in output.rglob("*") if path.is_file()}


def html_outputs():
    specs = {f"specs/{module}/{key}/index.html" for key, (module, _) in catalog().items()
             if key != "ust_duration_compass"}
    traps = {f"gotchas/{slug}/index.html" for slug in GOTCHAS}
    return {"index.html", "gotchas/index.html", "404.html", COMPASS, VOYAGER} | specs | traps


def test_build_is_offline_and_deterministic(site, site_env, tmp_path):
    # An audit hook fails the build on any socket action, even with a dependency-free interpreter.
    guard = """
import runpy
import sys
from pathlib import Path

def reject_network(event, args):
    if event.startswith("socket."):
        raise RuntimeError(f"Network access during site build: {event}")

sys.addaudithook(reject_network)
sys.path.insert(0, str(Path(sys.argv[1]).parent))
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    env = dict(site_env, PYTHONHASHSEED="47")
    subprocess.run([sys.executable, "-S", "-c", guard, str(SCRIPT), "--output", str(tmp_path)],
                   cwd=tmp_path, env=env, check=True)
    assert file_bytes(site) == file_bytes(tmp_path)

    check = [sys.executable, "-S", str(SCRIPT), "--output", str(tmp_path), "--check"]
    subprocess.run(check, env=site_env, check=True)
    (tmp_path / "robots.txt").write_text("stale", encoding="utf-8")
    result = subprocess.run(check, env=site_env, capture_output=True, text=True)
    assert result.returncode == 1
    assert "Missing or stale site file: robots.txt" in result.stderr
    assert (tmp_path / "robots.txt").read_text(encoding="utf-8") == "stale"


def test_routes_metadata_and_internal_links(site):
    paths = html_outputs()
    assert len(paths) == 46
    assert file_bytes(site).keys() == paths | BOOKKEEPING
    pages = {path: Page((site / path).read_text(encoding="utf-8")) for path in paths}
    home = pages["index.html"]
    assert {path.removesuffix("index.html") for path in paths - {"index.html", "404.html"}} <= set(home.links)
    assert {"https://github.com/tailregime/macro-specs",
            "https://github.com/tailregime/macro-specs/blob/main/DATA_GOTCHAS.md",
            "https://glama.ai/mcp/servers/tailregime/macro-specs",
            "https://x.com/tailregime",
            "llms.txt", "mailto:research@tailregime.com"} <= set(home.links)
    assert home.title == HOME_DOCUMENT_TITLE
    assert home.metadata["description"] == HOME_DESCRIPTION
    assert {"/", "/#catalog", "/gotchas/", "/llms.txt"} <= set(pages["404.html"].links)

    for name, page in pages.items():
        assert page.language == "en" and page.metadata["description"] and page.h1_count == 1
        if name == "404.html":
            assert page.metadata["robots"] == "noindex, nofollow"
            assert page.canonical is None and page.structured is None
            page_url = BASE + "missing/nested/route/"
        elif name == "index.html":
            page_url = BASE
            assert page.canonical == page_url
            graph = {node["@type"]: node for node in page.structured["@graph"]}
            assert set(graph) == {"Organization", "WebSite"}
            org = graph["Organization"]
            website = graph["WebSite"]
            assert org["@id"] == ORG_ID and org["name"] == "TailRegime" and org["url"] == page_url
            assert org["description"] == HOME_DESCRIPTION
            assert "TailRegime Labs" in org["alternateName"] and X_HANDLE in org["alternateName"]
            assert org["sameAs"] == list(SAME_AS)
            assert website["@id"] == WEBSITE_ID and website["name"] == "TailRegime" and website["url"] == page_url
            assert website["publisher"] == {"@id": ORG_ID}
        else:
            page_url = BASE + name.removesuffix("index.html")
            assert page.canonical == page_url == page.structured["url"]
            page_type = "WebSite" if name == "gotchas/index.html" else "TechArticle"
            assert page.structured["@type"] == page_type
            assert page.structured["publisher"] == {"@id": ORG_ID}
        for href in page.links:
            url = urlsplit(href)
            assert not url.path.endswith("index.html"), (name, href)
            if href.startswith("#"):
                assert url.fragment in page.ids, (name, href)
                continue
            if url.scheme or url.netloc:
                assert url.scheme in {"https", "mailto"}
                if url.netloc != urlsplit(BASE).netloc:
                    continue
            destination = urlsplit(urljoin(page_url, href))
            target = site / destination.path.lstrip("/")
            if destination.path.endswith("/"):
                target /= "index.html"
            assert target.is_file(), (name, href)
            if url.fragment:
                resolved = target.relative_to(site).as_posix()
                assert url.fragment in pages[resolved].ids, (name, href)


def test_social_metadata_favicon_and_footer(site):
    image = BASE + "og-card.png"
    for name in html_outputs():
        html = (site / name).read_text(encoding="utf-8")
        page = Page(html)
        description = page.metadata["description"]
        og = {"title": page.title, "description": description, "url": BASE + name.removesuffix("index.html"),
              "type": "website" if name in {"index.html", "gotchas/index.html", "404.html"} else "article",
              "site_name": "TailRegime", "image": image, "image:width": "1200", "image:height": "630"}
        twitter = {"card": "summary_large_image", "site": X_HANDLE,
                   "title": page.title, "description": description, "image": image}
        assert {key: page.properties[f"og:{key}"] for key in og} == og
        assert {key: page.metadata[f"twitter:{key}"] for key in twitter} == twitter
        assert page.icons == [("image/svg+xml", "/favicon.svg")]
        assert re.search(r"<footer>.*?" + re.escape(DISCLAIMER) + r".*?</footer>", html, re.DOTALL)

    card = site / "og-card.png"
    assert card.stat().st_size > 0
    assert card.read_bytes() == (ROOT / "docs/assets/og-card.png").read_bytes()
    with Image.open(card) as png:
        assert png.format == "PNG" and png.size == (1200, 630)
        png.load()
        assert not png.text
    assert ET.parse(site / "favicon.svg").getroot().tag == "{http://www.w3.org/2000/svg}svg"


@pytest.mark.parametrize("token", ["", "example-beacon-token"])
def test_cloudflare_analytics_token_override(site, site_env, tmp_path, token):
    env = {**site_env, TOKEN_ENV: token}
    command = [sys.executable, "-S", str(SCRIPT), "--output", str(tmp_path)]
    subprocess.run(command, env=env, check=True)
    subprocess.run([*command, "--check"], env=env, check=True)

    def snippet(value):
        return ("<!-- Cloudflare Web Analytics -->"
                f"""<script type='module' src='{BEACON}' data-cf-beacon='{{"token": "{value}"}}'></script>"""
                "<!-- End Cloudflare Web Analytics -->\n")

    default = snippet("c8c1aab28e02483bbf4de92730d8a324")
    for name in html_outputs():
        configured = (site / name).read_text(encoding="utf-8")
        overridden = (tmp_path / name).read_text(encoding="utf-8")
        assert configured.count(BEACON) == 1
        assert f"{default}</body>" in configured
        assert overridden == configured.replace(default, snippet(token) if token else "")
        if not token:
            assert "data-cf-beacon" not in overridden and BEACON not in overridden


def test_catalog_formula_units_lineage_and_revision_metadata(site):
    specs = catalog()
    for key, (module, spec) in specs.items():
        if key == "ust_duration_compass":
            continue
        html = (site / f"specs/{module}/{key}/index.html").read_text(encoding="utf-8")
        assert f"<pre><code>{escape(spec['formula'])}</code></pre>" in html
        assert f"<dt>Units</dt><dd>{escape(units(spec))}</dd>" in html
        revision_risk = spec.get("pit_profile", {}).get("revision_risk", "Unrated in the catalog")
        assert f"<dt>Revision risk</dt><dd>{revision_risk}</dd>" in html
        assert Page(html).structured["identifier"] == key
        for url in lineage(module, spec, specs)["urls"]:
            assert escape(url) in html
        assert f"&quot;indicator_id&quot;: &quot;{key}&quot;" in html


def test_research_and_exact_pit_outcomes(site):
    expected = [("5,699,950 USD bn", "5,650 USD bn"), ("7,350 USD bn", "5,650 USD bn"),
                ("0.05 pp", "No observation"), ("6,550 USD bn", "6,500 USD bn"),
                ("0 USD bn", "No observation")]
    for slug, (naive, as_of) in zip(GOTCHAS, expected, strict=True):
        html = (site / f"gotchas/{slug}/index.html").read_text(encoding="utf-8")
        assert f'<td class="numeric">{naive}</td><td class="numeric">{as_of}</td>' in html
    compass = (site / COMPASS).read_text(encoding="utf-8")
    for figure in ("IS 2016-2020", "OOS 2021-2026", "2.52% / -1.06%", "0.73% / -6.28%",
                   "4.89% / -9.97%", "6.64% / -17.73%", "gave up 2.37 and 4.13 annual percentage points"):
        assert figure in compass
    proposal = (site / VOYAGER).read_text(encoding="utf-8")
    assert "Pinned inputs and access traces" in proposal
    assert "docker run --rm --network=none tailregime-voyager-eval" in proposal


def test_sitemap_machine_index_and_generated_english(site):
    raw = file_bytes(site)
    assert raw["CNAME"] == b"tailregime.com\n"
    assert raw[".nojekyll"] == b""
    root = ET.fromstring(raw["sitemap.xml"])
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = [loc.text for loc in root.findall("s:url/s:loc", ns)]
    html_urls = {BASE + path.removesuffix("index.html") for path in html_outputs() - {"404.html"}}
    assert len(urls) == len(set(urls))
    assert set(urls) == html_urls | {BASE + "llms.txt"}
    assert BASE + "404.html" not in urls
    llms = raw["llms.txt"].decode("utf-8")
    assert llms.startswith("# TailRegime\n")
    assert "## MCP installation" in llms and "python -m pip install .\ntailregime-mcp" in llms
    assert set(re.findall(r"\]\((https://tailregime\.com/[^)]*)\)", llms)) == html_urls
    assert f"Sitemap: {BASE}sitemap.xml\n" in raw["robots.txt"].decode("utf-8")

    sources = [SCRIPT, ROOT / ".gitignore", ROOT / ".github/workflows/pages.yml", Path(__file__),
               ROOT / "render_skill.py", ROOT / "mcp_server.py", ROOT / "docs/naive-vs-asof-diff.md",
               ROOT / "docs/voyager-track2-proposal.md", ROOT / "regime_rules/ust_duration_compass/README.md",
               ROOT / "evals/voyager-offline/README.md"]
    sources.extend(ROOT / module / "indicators" / f"{key}.json" for key, (module, _) in catalog().items())
    for name, content in [*raw.items(), *((str(path), path.read_bytes()) for path in sources)]:
        if name != "og-card.png":
            assert not CJK.search(content.decode("utf-8")), name
