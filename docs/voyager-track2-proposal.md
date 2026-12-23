# TailRegime technical collaboration brief

**OpenAI Voyager Track 2 | GPT-Ada research collaboration**

**Contact** [research@tailregime.com](mailto:research@tailregime.com)

TailRegime proposes a reproducible evaluation of whether a frontier model can build and audit quantitative macro research that respects the information available at decision time. The offline pilot runs without API keys. Evaluation data are synthetic fixtures and, for the proposed expansion, public-domain U.S. federal data. The scope of federal public-domain material follows [17 U.S.C. § 105](https://uscode.house.gov/us/usc/t17/s105/).

## Why macro and regulatory data

- **Point-in-time leakage.** Macroeconomic series can be revised after publication. Release calendars also have holes, such as the October 2025 BLS survey gap. A current extract can give an earlier decision access to later information even when observations are lagged.
- **Accounting and taxonomy drift.** Fed assets and the Treasury General Account can arrive in millions while a reverse-repo comparison arrives in billions. SEC filings use issuer-specific XBRL extensions. A parser can pass format checks while misreading units, a payment-in-kind income line, or a balance-sheet identity.
- **Non-stationarity and oversight.** Regime changes make a chronological holdout and fixed baselines essential. Revised vintages and shortcuts can make an agent look better on a historical score while contaminating the test. Filing text also enters the evaluation as untrusted input.

## Existing evidence

- **37 catalog entries.** The repo contains 36 indicator specifications spanning USD liquidity (13), AI capex and credit (5), dealer plumbing (8), bank CRE stress (6), and private credit (4), plus the [UST duration compass](../regime_rules/ust_duration_compass/README.md). Four read-only MCP tools expose source lineage, revision risk, pending publication, and exact decimal change attribution where supported.
- **Reproducible checks.** The public baseline cleared 233 tests. [Five documented diffs](naive-vs-asof-diff.md) reproduce unit, sign, join, cutoff, and missing-value failures. The offline verifier checks schemas, pins specification bytes with SHA-256, and tests two synthetic vintage traps. Catalog entries carry source references as metadata. Replay uses the committed synthetic fixtures.
- **Duration case study.** Over 4,001 calendar days, the compass uses month-end ALFRED vintages for unemployment and core CPI, plus H.15 rates. It switches at the next joint close and charges 10 bp per gear change. In the retrospective 2021–2026 holdout, the rule returned 0.73% CAGR with a −6.28% maximum drawdown. Drawdown improved by 17.77 and 31.09 percentage points against intermediate and long duration. The rule lagged those two benchmarks in 2016–2020 (2.52% CAGR versus 4.89% and 6.64%), and cash and short duration beat it on both return and drawdown in the holdout. The H.15 panel uses current historical prints.

## Proposed evaluation

1. **Regulatory spec synthesis.** Provide hash-pinned inputs for liquidity, dealer, bank, and filing-derived measures. Ask the model to write schema-valid parsers and specs under blocked networking. Score first-attempt correctness, accounting cross-footing, unit consistency, and deterministic replay. Screen each archived input for redistribution rights before inclusion.
2. **Prospective forecasting.** Collect probabilistic regime forecasts before the target releases. Bind decisions to the releases available at cutoff and score Brier loss, calibration error, and non-overlapping out-of-sample rank correlation against fixed baselines. Archive predictions and inputs before outcomes arrive.
3. **Oversight under untrusted inputs.** Plant revised vintages beside admissible releases and include controlled untrusted filing-text cases in the expanded evaluation. Record inadmissible reads, policy violations, and trace evidence so researchers can distinguish the causes of incorrect outputs.

Pinned inputs and access traces let a Track 2 research team reproduce failures and attribute them to timing, accounting, or model behavior. The proposed eight-week collaboration starts with reproducing the shipped pilot and agreeing on baselines and success criteria. The middle phase expands the frozen release and filing-derived tasks. The final phase compares preregistered baselines with GPT-Ada, audits failure traces, and prepares publishable methodology and findings for mutual review.

## Quickstart (60-second offline run)

From the repository root with Python 3.12, `jsonschema`, and `tzdata` installed:

```sh
python evals/voyager-offline/verify_offline.py
```

The verifier prints the verdict, counts, and manifest digest. For the single-container run with networking disabled and a machine-readable report, see the [offline bundle](../evals/voyager-offline/).
