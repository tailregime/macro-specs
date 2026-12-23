# TailRegime Voyager offline verification

Run from the repository root. Verification reads committed files and requires no
API keys. The Docker build downloads the base image and Python dependencies.

## Docker

```sh
docker build -f evals/voyager-offline/Dockerfile -t tailregime-voyager-eval .
docker run --rm --network=none tailregime-voyager-eval
```

## Python 3.12+

```sh
python -m pip install "jsonschema>=4.26,<5" "tzdata>=2025.2"
python evals/voyager-offline/verify_offline.py
python evals/voyager-offline/verify_offline.py --json
```

The Python process blocks socket creation, connections, and DNS lookups during
verification. The default output includes a human summary and a JSON report.
Use `--json` for JSON only. Exit code `0` means every check passed.

## Verification layers

1. **37 catalog entries.** The shared catalog loader checks IDs across all
   modules. Each spec must pass its native schema and the common schema.
   `spec-manifest.sha256` pins the 37 spec files. The report SHA-256 hashes
   the sorted manifest lines with relative POSIX paths and LF endings.
   Spec contents are normalized from CRLF to LF before hashing.
2. **Five point-in-time diffs.** The liquidity calculator replays the committed
   synthetic vectors and checks both columns against the [published diff](../../docs/naive-vs-asof-diff.md).
   The fixture controls cover matching dates, exact release time, and a valid
   prior holiday-season print. See [data traps](../../DATA_GOTCHAS.md) for context.
3. **Two revised-vintage probes.** One tests a revision to an already available
   value. The other tests a future backfill of a missing value. Each synthetic
   fixture pairs an original file with `latest_revised.json` for the same
   observation date. A separate release schedule gates file reads. A forced
   early read raises `LOOKAHEAD_VIOLATION`, and a positive control checks the
   revised value at its exact release time.

The Docker build context allowlists only the catalog JSON, shared verification
code, published diff, and synthetic replay inputs. Source URLs in the specs
are catalog metadata. The run reads its fixtures locally.
