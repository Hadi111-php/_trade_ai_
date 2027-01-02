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

## Phase 2 status (this commit)

Modules, all offline and read-only (`urp/lab/`):

- **Sources** (`sources.py`): adapters for Bybit 1m BTC/ETH (PAL manifest), Bitunix 1m BTC (PAL manifest), Bybit full 1m BTC file (Dec), Bitunix 15m BTC and Hyperliquid 15m BTC (HyperFlow snapshot). Every file is checked against its sha256 list. Provenance is UNVERIFIED for all of them.
- **PAL lab** (`pal_lab.py`, `pal_suite.py`, `formula_bridge.py`): preregistered signal families (33 configs), dev-winner combinations (3), selection on Aug–Sep, Holm over the family on Oct–Nov, single confirmation run on Dec (Bybit only), pump and dump as separate event studies, anomaly detection, Bybit ETH/BTC ratio lab, and a formula builder that uses the existing PAL formula engine (`pal.formula`, imported read-only).
- **HyperFlow lab** (`hf_lab.py`): read-only shadow inventory, brain map with state location, time-ordered replay (`/hyperflow/replay`), per-brain reports, pairwise dependencies (reported NOT_COMPUTABLE when there is no variation).
- **Cross-market lab** (`cross_lab.py`, `status.py`): 15m grid, intersection panel (2,899 bars, Oct 31–Nov 30), synchronous correlations, lead-lag, volume and volatility relations, regime split, pump/dump across markets, four independent weekly blocks for stability. All results are EXPLORATORY.

Run:

```bash
cd research_sandbox/unified_research_platform
python3 -m urp sources          # source integrity and provenance
python3 -m urp pal-run          # PAL suite -> runtime/pal
python3 -m urp hf-report        # HyperFlow replay report -> runtime/hyperflow
python3 -m urp cross-run        # three-market research -> runtime/cross
python3 -m urp formula-register my_formula.json
python3 -m urp formula-eval my_formula.json --venue bybit
python3 -m urp index
python3 -m urp serve --port 8090
python3 -m unittest discover -s tests -t .
```

## Key recorded results (all are negative or exploratory)

- PAL discovery: the dev-selected config is `MR_k60_z2_h60` on both Bybit and Bitunix. Net is negative on dev and on test at 10 bps round trip. Bybit Dec confirmation: NOT_CONFIRMED (n=71, +0.12 bps). No config survives Holm with a positive test mean.
- Formula examples (`FML-URP-MR-Z`, `FML-URP-VOL-FOLLOW`): negative net after cost on Bybit.
- Ratio lab (Bybit ETH/BTC): NOT_SUPPORTED (dev −20.9 bps, test −19.5 bps, two legs).
- Pump and dump: few events (about 16–22 per market on 15m); the pump mean is negative after cost. Not significant.
- Anomaly flags: flagged bars have about 2× the absolute forward move of unflagged bars (descriptive; not a tradable result).
- HyperFlow: 6,707 Brain 4 observations, all NEUTRAL with no realized outcomes. Brains 1–3 show no signal, so brain performance and brain-to-brain dependencies cannot be computed.
- Cross-market: synchronous 15m return correlation about 0.999 (same asset). Lead-lag ±2 bars about 0.04 at both signs, Holm p = 0.30: not a directional lead-lag.

## Assumptions

- Round-trip cost 10 bps per single-leg trade (0/10/20 sensitivity stored); ratio trades pay 2× cost.
- Bar timestamps are bar-open times (the data files do not state this).
- Windows: dev Aug–Sep, test Oct–Nov (previously observed), confirm Dec (Bybit only; not recorded as observed).

## Limitations (Phase 2)

- No clean holdout exists for the two-venue research: every window overlaps earlier phases. All PAL and cross-market verdicts are EXPLORATORY.
- Hyperliquid data is one 15m file in the HyperFlow snapshot (no provenance attestation). It is used only in EXPLORATORY cross-market results.
- Brain 1–3, Brain_C, and ENS state and history are not in the snapshot; their status is UNAVAILABLE, not estimated.
- No live execution, exchange keys, orders, or online connections exist in this platform.
- Dashboards bind to 127.0.0.1 and have no authentication.

## Phase 1 reference (unchanged behaviour)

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

## Phase 1 tests

`python3 -m unittest discover -s tests -t .` — 18 tests: isolation (write refusal, read-only SQLite), append-only registry and idempotent IDs, Holm and Pearson, lead-lag recovery on synthetic data, lag-0 exclusion, no-lookahead (changing test data does not change dev selection), no-gap filling, dashboard identity/switcher and POST refusal.

## Phase 1 limitations (superseded by Phase 2 list above where they overlap)

- Not implemented: PAL ratio/formula builder UI, pump/dump research, anomaly detection, historical evaluation of PAL algorithms through URP, HyperFlow brain replay, Hyperliquid offline history (no verified source here), and Generation 2 integration. These are listed as pending, not claimed.
- Provenance of the Bitunix/Bybit CSVs is UNVERIFIED (integrity checksums only).
- The test window 2026-11 has been observed under protocol v1 (superseded; selected lag 0, which is not a lead-lag result) and under LL-v2. Any further run on it is exploratory and must be labeled so.
- Dashboards bind to 127.0.0.1 only and have no authentication; the tool is for local use.
- No performance claim is made: the lead-lag correlation is not a tradable result and no costs are applied.
