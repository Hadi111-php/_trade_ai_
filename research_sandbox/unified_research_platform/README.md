# Unified Research Platform (URP) — Phase 1

Offline, historical, read-only, paper/shadow research. **No exchange connection, no API keys, no WebSocket, no orders, no LIVE activation.**

## Projects and isolation

| Project | Venues | Registry (only write location) | Original data |
|---|---|---|---|
| PAL Algorithm Research Lab | Bybit, Bitunix | `runtime/pal/registry.sqlite3` | PAL registry and manifests read-only |
| HyperFlow Brain Research Lab | Hyperliquid, Bitunix | `runtime/hyperflow/registry.sqlite3` | Shadow DBs opened with `mode=ro`; brains not trained or merged here |
| Cross-Market Research Engine | Bitunix, Bybit (Hyperliquid not used yet) | `runtime/cross/registry.sqlite3` | Offline CSVs read-only |

- All writes go through `urp/isolation.py::assert_platform_write`. Writes outside `runtime/`, or under a protected root (PAL data, manifests, registries, HyperFlow snapshot, original project roots), raise `IsolationError`.
- Registries are append-only (SQLite triggers refuse UPDATE and DELETE). Rows are content-hashed (`EXP-…`). Negative and weak results are kept.
- `runtime/experiment_index.json` lists every registry with its file sha256 (`python3 -m urp index`).

## Startup (from the repository root)

```bash
cd research_sandbox/unified_research_platform
python3 -m urp status                 # registry counts and paths
python3 -m urp inventory              # read-only inventory (PAL algorithms, manifests, HyperFlow shadow DBs)
python3 -m urp run-cross --n-null 200 # BTC Bitunix vs Bybit lead-lag (records one row in runtime/cross)
python3 -m urp index                  # writes runtime/experiment_index.json
python3 -m urp serve --port 8090      # dashboards on http://127.0.0.1:8090 (read-only, GET only)
python3 -m unittest discover -s tests -t .   # essential tests
```

Dashboards: `/` central (project switcher, safety panel), `/pal`, `/hyperflow`, `/cross`, `/api/status`. Every page shows the project banner and the switcher.

## Cross-market protocol (LL-v2)

- Lags −3..+3 minutes on 1-minute log returns. Lag 0 is reported as synchronous correlation and is never selected as a lead-lag.
- Dev window 2026-08-01 to 2026-11-01 selects the lag. Test window 2026-11 is evaluated once per protocol version.
- Both legs of each pair must lie inside the same window (no cross-window reads).
- Holm correction across tested lags. Circular-shift null (≥1 day shifts, seeded). Verdict `SUPPORTED_ON_TEST` requires Holm p < 0.05, null p < 0.05, and dev/test sign agreement. Otherwise `NOT_SUPPORTED`; a missing null gives `INCONCLUSIVE`.

## Tests

`python3 -m unittest discover -s tests -t .` — 18 tests: isolation (write refusal, read-only SQLite), append-only registry and idempotent IDs, Holm and Pearson, lead-lag recovery on synthetic data, lag-0 exclusion, no-lookahead (changing test data does not change dev selection), no-gap filling, dashboard identity/switcher and POST refusal.

## Limitations (Phase 1)

- Not implemented: PAL ratio/formula builder UI, pump/dump research, anomaly detection, historical evaluation of PAL algorithms through URP, HyperFlow brain replay, Hyperliquid offline history (no verified source here), and Generation 2 integration. These are listed as pending, not claimed.
- Provenance of the Bitunix/Bybit CSVs is UNVERIFIED (integrity checksums only).
- The test window 2026-11 has been observed under protocol v1 (superseded; selected lag 0, which is not a lead-lag result) and under LL-v2. Any further run on it is exploratory and must be labeled so.
- Dashboards bind to 127.0.0.1 only and have no authentication; the tool is for local use.
- No performance claim is made: the lead-lag correlation is not a tradable result and no costs are applied.
