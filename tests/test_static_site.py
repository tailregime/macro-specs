"""Contracts for the isolated TailRegime Pages artifact."""

from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import pytest

from render_skill import ROOT, catalog, lineage, units


BASE = "https://tailregime.com/"
GOTCHAS = ("millions-vs-billions", "liquidity-drain", "rate-spread-and-date-join",
           "release-time-cutoff", "holiday-missing-value")
COMPASS = "regime-rules/ust-duration-compass/index.html"
VOYAGER = "research/voyager-track2/index.html"
SCRIPT = ROOT / "build_site.py"
BOOKKEEPING = {"CNAME", ".nojekyll", "robots.txt", "sitemap.xml", "llms.txt"}


class Page(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.links = []
        self.ids = set()
        self.h1_count = 0
        self.feed(source)
        data = re.search(r'<script type="application/ld\+json">(.*?)</script>', source)
        self.structured = json.loads(data[1])

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "html":
            self.language = attrs["lang"]
        if tag == "link" and attrs.get("rel") == "canonical":
            self.canonical = attrs["href"]
        if tag == "meta" and attrs.get("name") == "description":
            self.description = attrs["content"]
        if tag == "a":
            self.links.append(attrs["href"])
        if "id" in attrs:
            self.ids.add(attrs["id"])
        if tag == "h1":
            self.h1_count += 1


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    output = tmp_path_factory.mktemp("tailregime-site")
    subprocess.run([sys.executable, "-S", str(SCRIPT), "--output", str(output)], check=True, cwd=output)
    return output


def file_bytes(output):
    return {path.relative_to(output).as_posix(): path.read_bytes() for path in output.rglob("*") if path.is_file()}


def html_outputs():
    specs = {f"specs/{module}/{key}/index.html" for key, (module, _) in catalog().items()
             if key != "ust_duration_compass"}
    traps = {f"gotchas/{slug}/index.html" for slug in GOTCHAS}
    return {"index.html", COMPASS, VOYAGER} | specs | traps


def test_build_is_offline_and_deterministic(site, tmp_path):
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
    env = dict(os.environ, PYTHONHASHSEED="47")
    subprocess.run([sys.executable, "-S", "-c", guard, str(SCRIPT), "--output", str(tmp_path)],
                   cwd=tmp_path, env=env, check=True)
    assert file_bytes(site) == file_bytes(tmp_path)

    check = [sys.executable, "-S", str(SCRIPT), "--output", str(tmp_path), "--check"]
    subprocess.run(check, check=True)
    (tmp_path / "robots.txt").write_text("stale", encoding="utf-8")
    result = subprocess.run(check, capture_output=True, text=True)
    assert result.returncode == 1
    assert "Missing or stale site file: robots.txt" in result.stderr
    assert (tmp_path / "robots.txt").read_text(encoding="utf-8") == "stale"


def test_routes_metadata_and_internal_links(site):
    paths = html_outputs()
    assert len(paths) == 44
    assert file_bytes(site).keys() == paths | BOOKKEEPING
    pages = {path: Page((site / path).read_text(encoding="utf-8")) for path in paths}
    home = pages["index.html"]
    assert paths - {"index.html"} <= set(home.links)
    assert {"https://github.com/tailregime/macro-specs", "https://glama.ai/mcp/servers/tailregime/macro-specs",
            "llms.txt", "mailto:research@tailregime.com"} <= set(home.links)

    for name, page in pages.items():
        assert page.language == "en" and page.description and page.h1_count == 1
        assert page.canonical == BASE + name.removesuffix("index.html") == page.structured["url"]
        assert page.structured["@type"] == ("WebSite" if name == "index.html" else "TechArticle")
        for href in page.links:
            url = urlsplit(href)
            if url.scheme:
                assert url.scheme in {"https", "mailto"}
                continue
            target = (site / name).parent / url.path if url.path else site / name
            resolved = target.resolve().relative_to(site).as_posix()
            assert target.is_file(), (name, href)
            if url.fragment:
                assert url.fragment in pages[resolved].ids, (name, href)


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
    html_urls = {BASE + path.removesuffix("index.html") for path in html_outputs()}
    assert len(urls) == len(set(urls))
    assert set(urls) == html_urls | {BASE + "llms.txt"}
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
        assert not re.search(r"[\u4e00-\u9fff]", content.decode("utf-8")), name
