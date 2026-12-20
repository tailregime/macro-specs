# TailRegime — Agent-Native USD Liquidity Specifications

Machine-readable specifications, primary federal data refreshers, golden tests
for units and look-ahead, and a local stdio MCP server for 13 core USD liquidity indicators.

![Naive Script vs. As-Of Diff](docs/assets/naive-vs-asof-diff.svg)

See [docs/naive-vs-asof-diff.md](docs/naive-vs-asof-diff.md) for the five
reproducible examples. Browse the [JSON specs](usd_liquidity/indicators/) and
their shared [JSON Schema](usd_liquidity/indicator.schema.json).

## Data sources and time conventions

The Federal Reserve Bank of St. Louis offers the official, free
[FRED MCP Connector](https://fred.stlouisfed.org/help/data/connecting-fred-to-ai-services/FRED-MCP-Connector)
at `https://mcp.stlouisfed.org` for general FRED series search and retrieval.
TailRegime complements it with agent-readable indicator specifications across
primary federal sources, explicit units and signs, release-time rules that
prevent look-ahead, and deterministic calculation checks.

This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis.

By enabling or using the optional FRED® API cross-check feature
(`FRED_API_KEY`), you agree to be bound by the
[FRED® API Terms of Use](https://fred.stlouisfed.org/docs/api/terms_of_use.html)
and [FRED® Legal Terms](https://fred.stlouisfed.org/legal/terms/).

- **Latest** uses the current published vintage, including revisions.
- **Vintage / point-in-time** asks what was visible at a historical cutoff,
  including the initially published value when captured. The local
  `collect_dts_forward.py` collector preserves raw, public-domain U.S.
  Treasury DTS responses prospectively from the time of actual capture.
  Capture time proves when this collector saw a response. The current MCP
  snapshot serves latest-vintage history, with no historical as-of query.

FRED API content is used only for optional local cross-checks. TailRegime
does not mirror FRED data or cache or package it for third-party redistribution.
Run `refresh.py` locally to build the Git-ignored snapshot, which retains
only aggregate FRED cross-check results.

Run `python usd_liquidity/generate_golden_diff.py` to regenerate the table and card.
Run `python usd_liquidity/collect_dts_forward.py` to capture the latest
[U.S. Treasury DTS](https://fiscaldata.treasury.gov/datasets/daily-treasury-statement/)
TGA closing observation and raw response. The collector writes each run to a
separate batch in the ignored `usd_liquidity/local/dts-forward/` directory,
or to the directory selected with `--out-dir`. It archives only U.S. Treasury
publication data under [17 U.S.C. § 105](https://www.law.cornell.edu/uscode/text/17/105).

## Quickstart

Use Python 3.12 or later. From the repository root, create and activate a
virtual environment. Use `source .venv/bin/activate` on macOS or Linux,
or `.\.venv\Scripts\Activate.ps1` in Windows PowerShell.

```sh
python -m venv .venv
```

With the environment active, install dependencies, validate the specs, run the
offline tests, and build a snapshot before starting the MCP server.

```sh
pip install -r requirements.txt
python usd_liquidity/refresh.py --validate
python -m unittest discover -s usd_liquidity -p "test_*.py"
python usd_liquidity/refresh.py
python usd_liquidity/mcp_server.py
```

Configure the MCP host to invoke the virtual environment's Python interpreter
with the absolute path to the server script as its argument. Use
[list and value examples](llms.txt) for tool names. The server reads the
gitignored file `usd_liquidity/local/snapshot.json` on each data call. It
makes no network requests. Verify the connection with
`python usd_liquidity/check_mcp.py` using the same interpreter.

The refresh defaults to observations from 2022-01-01 through the current New
York date. Use `--start YYYY-MM-DD` and `--end YYYY-MM-DD` for an inclusive
window. The file contains sorted history, the latest date and value for each
indicator, and the UTC retrieval timestamp. A failed complete refresh
preserves the previous file. An explicit `--allow-partial` writes a snapshot
with available values and explicit per-indicator errors, then exits 2 if
anything is missing. It can replace an existing snapshot.

The main sources are Federal Reserve Board release XML (H.4.1, H.15 and
Policy Rates), the New York Fed Markets API and Treasury Fiscal Data.
The Board release XML archives continue to be published outside the
retiring DDP package interface. The catalog uses the Board's machine-readable
IORB effective-date series. Standing repo covers the full-allotment regime
from 2025-12-11. Repo and reverse repo snapshots exclude the current
New York date while daily reporting may still be incomplete.

FRED is an optional comparison source. When `FRED_API_KEY` is set, refresh
records overlap and mismatch counts by series in the snapshot's
`fred_crosscheck` field. Without the key, the field reports `skipped_no_key`.
FRED results never replace primary observations. For DTS daily close,
WDTGAL compares Wednesday levels on common observation dates only.

The default `tga` observation is the Board's weekly-average balance ending
Wednesday. To read the Treasury DTS end-of-day balance, use `get_latest`
or `get_history` with `indicator_id="tga", variant="daily_close"`. The
variant appears under `variants.tga.daily_close` in the same snapshot.
Test it with `python usd_liquidity/check_mcp.py tga --variant daily_close`.

Net liquidity is the exact-Wednesday Fed asset level minus the TGA weekly
average and that day's Treasury ON RRP amount, all in USD billions. It
skips Wednesday dates missing any of these inputs. DTS daily close serves
a separate purpose. The snapshot reflects the current published vintage,
including revisions. Historical release vintages are outside its scope.
Apply the reuse conditions and source attribution recorded in the specs.
When maintaining specs, the `formula` field must match the canonical form
rendered from the structured components.

Each indicator spec (and variant) may include an optional declarative
`display_hint` object (`chart_type`, `unit_display`, `suggested_y_axis`,
`overlay_compatible_with`, `allow_dual_axis`, `reference_lines`, `polarity`,
`compare_hint`). The MCP server exposes `display_hint` alongside raw data
without altering numerical values or snapshot format. `reference_lines` are
populated only where an economically canonical boundary exists (such as `0` bps
parity on spread series) and left empty (`[]`) otherwise — warning thresholds
are never fabricated.
