# Naive Script vs. As-Of Diff

Synthetic offline fixtures. Both columns use the same input series and query.
The NY Fed repo fixture uses source dollars, displayed in USD billions.
The spread's naive result is in percentage points (pp). The spec returns
basis points only for matched dates. The release fixture models the
[H.4.1 release schedule](https://www.federalreserve.gov/releases/h41/).
It illustrates cutoff logic with fixture timestamps. The latest-vintage MCP
service does not expose historical as-of queries.

| Check | Query | Naive Script | TailRegime Spec / As-Of | Error source |
| --- | --- | ---: | ---: | --- |
| Millions vs. billions | `2026-12-16` | 5,699,950 USD bn | 5,650 USD bn | H.4.1 USD millions require division by 1,000 |
| Liquidity drain | `2026-12-16` | 7,350 USD bn | 5,650 USD bn | TGA and ON RRP both drain liquidity |
| Rate spread and date join | `2026-12-17` | 0.05 pp | No observation | Convert percentage points to bp and join equal dates |
| Release-time cutoff | `2026-12-17T16:29:59-05:00` | 6,550 USD bn | 6,500 USD bn | Wednesday data becomes visible Thursday at 16:30 ET |
| Holiday missing value | `2026-12-25` | 0 USD bn | No observation | A dot is missing data, never a new zero balance |

![Naive Script vs. As-Of Diff](assets/naive-vs-asof-diff.svg)
