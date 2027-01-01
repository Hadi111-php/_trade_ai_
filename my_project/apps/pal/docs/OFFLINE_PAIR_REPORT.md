# PAL lab: offline Bitunix ↔ Bybit pair run (BTC, Aug–Nov 2026)

Status: **research output, not a trading result.** Every number below is after costs, from one dataset, with default parameters and no parameter search. Nothing here is a validated edge.

## 1. Scope and permissions
- Offline historical 1-minute files from Bitunix and Bybit, read-only, sha256-verified against the manifests.
- No online connections, APIs, WebSockets, or live execution. `online_feeds_enabled` and `live_execution_enabled` are `false`; the config loader refuses `true`.
- No new data source. Hyperliquid is not a PAL source. Three-source algorithms are `NOT_TESTABLE_YET` until a valid third source is approved.
- Hedge v2 is the research hypothesis HYP-HEDGE-01. Base and hedged arms are recorded separately, under identical signals and costs.
- spoof_trap and stop_hunt are out of this experiment (INSUFFICIENT_EVIDENCE, historical label SUSPECTED_LEAKAGE). Not touched here.
- RRL Stage 2 groups A–E were not run in this session.

## 2. Commits (branch `arena/13f0ba93-trade-ai`)
| commit | content |
|---|---|
| `ccd85d2` | Previous lab baseline: registry, SDK, causal execution, hedged evaluation v2, experiments, 7 sample algorithms, replication (137 tests). |
| `657f0a3` | Offline read-only REAL loader (`offline.py`), `lab_eval_v3_two_arm`, triple-source gate, 1.1.0 ranges for 1m bars, SYN-ALG-07@1.2.0, `offline-build` CLI, config guards, tests (148 OK). |
| `2678b2b` | Architecture doc (LAB_ARCHITECTURE.md §7, §8, §12) with the offline pair results. |

`experiments/`, `reports/`, and `data/` are git-ignored and were not committed. The raw experiment records and the built dataset exist only in the local workspace.

## 3. What changed in the lab
- **Offline loader** (`pal/lab/offline.py`): each file's sha256 must match the manifest before any row is read. Availability of a bar is `open + 60 s` (its close). Bad OHLC and non-positive rows are counted and dropped, never repaired. Identical duplicates are counted; conflicting duplicates are counted and dropped. Multi-month ranges are supported (`2026-08..2026-11`).
- **Evaluation `lab_eval_v3_two_arm`**: each run stores `base` (primary leg) and `hedged` (primary + opposite equal-notional leg) on the same signals. A `paired_comparison` block gives the difference. Horizons below the data resolution (60 s for these files) are `NOT_TESTABLE_YET`. v1 and v2 records stay as they were.
- **Triple-source gate**: `REQUIRED_ROLES` on each algorithm. If the dataset lacks a required role, the run is stored as `NOT_TESTABLE_YET` (kept, not deleted). SYN-ALG-03 (A↔C lead structure) and SYN-ALG-04 (A, B, C) are gated this way.
- **Registry**: `1.0.0` records are unchanged. `1.1.0` widens `sample_s` to [1, 900] for 1-minute bars. `SYN-ALG-07@1.1.0` was `REJECTED` (its own range literal was still [1, 10]); it is kept. `SYN-ALG-07@1.2.0` was registered with the fixed range. The registry is append-only.
- **Config**: `lab.real_data_enabled=true` now means only "offline read-only files are allowed". Online and live flags stay `false`.

## 4. Data
Dataset `offline_btc_bitunix_bybit_2026_08_11`, fingerprint `db198a8ef0cffcc0…`, 343,700 observations.

| venue | month | rows | bad_ohlc (dropped) | kept |
|---|---|---|---|---|
| Bitunix BTC | 2026-08 | 44,640 | 1,606 | 43,034 |
| Bitunix BTC | 2026-09 | 43,200 | 1,801 | 41,399 |
| Bitunix BTC | 2026-10 | 44,640 | 2,014 | 42,626 |
| Bitunix BTC | 2026-11 | 43,200 | 2,239 | 40,961 |
| Bybit BTC | 2026-08…11 | 44,640 / 43,200 / 44,640 / 43,200 | 0 | all |

Checks: counts match the manifest audit. Bar alignment verified from raw CSV (open 1785542400 s → available 1785542460000 ms). One-minute log-returns (Bitunix): mean −0.003 bps, SD 5.87 bps. Provenance of the manifests is **UNVERIFIED** (integrity only).

## 5. Results (net after costs, bps; round-trip cost 22 bps base, 43 bps hedged)
Run configuration: `sample_s=60`, `window_s=900`, default z/other params, causal check on. Roles: A=Bitunix, B=Bybit.

| algorithm (record) | experiment | arm | h=60 n | h=60 net | h=60 gross | h=900 net | h=900 gross |
|---|---|---|---|---|---|---|---|
| SYN-ALG-01@1.1.0 ratio z | EXP-580511a5b7424ccc | base | 10,117 | −22.02 | −0.02 | −22.35 | −0.35 |
| | | hedged | 10,117 | −42.95 | +0.05 | −42.81 | +0.19 |
| SYN-ALG-02@1.1.0 β residual | EXP-617216ddc78447e6 | base | 3,883 | −21.88 | +0.12 | −21.47 | +0.53 |
| | | hedged | 3,883 | −42.93 | +0.07 | −42.84 | +0.16 |
| SYN-ALG-05@1.1.0 corr-momentum | EXP-30c6ced939f044d8 | base | 14,384 | −22.10 | −0.10 | −22.23 | −0.23 |
| | | hedged | 14,384 | −22.10 | −0.10 | −22.23 | −0.23 |
| SYN-ALG-06@1.1.0 EWMA z | EXP-df95672b193845ee | both | 0 signals | — | — | — | — |
| SYN-ALG-07@1.2.0 ML logistic | EXP-1cfab9d701994c5d | base | 65,102 | −22.04 | −0.04 | −22.25 | −0.25 |
| | | hedged | 65,102 | −43.00 | +0.00 | −42.97 | +0.03 |
| SYN-ALG-03 (1.0.0, 1.1.0) | EXP-9e0a1d6434e34a65, EXP-1eb32c765a874334 | — | NOT_TESTABLE_YET | | | | |
| SYN-ALG-04 (1.0.0, 1.1.0) | EXP-2c0f5a632d654c8e, EXP-68eec7dfe20a4d98 | — | NOT_TESTABLE_YET | | | | |
| SYN-ALG-07@1.1.0 | EXP-0e21670a4444410f | — | REJECTED (range) | | | | |

Reading the table:
- No algorithm is net-positive in any arm or horizon (60, 180, 300, 900 s were all checked).
- Gross is within about ±0.5 bps of zero. Costs (22 bps base) are roughly four times the one-minute standard deviation.
- Hedge v2 roughly doubles cost and adds no gross edge, so the hedged arm is worse on every algorithm that emits a hedge leg.
- SYN-ALG-05 emits no hedge leg, so its hedged arm equals its base arm. This is expected.
- SYN-ALG-06 emitted zero signals at default parameters. That is a negative result, not a pipeline error.

A gross value near zero was checked against the raw data before being reported (see §4). The earlier 0.0 bps result (1-minute vs 1-hour) has **not** been re-run and is **not** cited here.

## 6. Tests
- `python3 -m unittest discover -s tests` from `my_project/apps/pal`: **148 tests OK** (`tests/test_lab.py` 31, `tests/test_lab_offline.py` 9, plus existing suites).
- Offline tests cover: sha256 mismatch raises; missing file raises; bar availability = open + 60 s; bad OHLC counted and dropped, not repaired; identical duplicates counted; period ranges; both arms share entries and costs; sub-60 s horizons `NOT_TESTABLE_YET`; triple-source gate; REAL refused when flag off; REAL allowed when flag on; online/live flags refused.

## 7. Remaining limitations
1. One dataset, one period (BTC, Aug–Nov 2026), one parameter set per algorithm. No replication across months or symbols, and no sub-sampling.
2. No parameter search was run. If one is run, multiple-testing correction is required before any claim.
3. Bitunix drops about 4.4% of bars as bad OHLC. Gaps and stale prices from this removal have not been measured for their effect on returns.
4. Manifest provenance is UNVERIFIED. File integrity is confirmed; origin is not.
5. `max_drawdown` is computed on cumulative additive bps, not compounded returns. Its absolute value is misleading and is not used in conclusions.
6. Raw experiment records and the offline dataset are ignored by git and live only in the local workspace.
7. Three-source algorithms (SYN-ALG-03, SYN-ALG-04) cannot run until a valid third source is approved.
8. The 1.0.0 `sample_s` range cannot be used for 1-minute data; only `1.1.0`/`1.2.0` are meaningful on these files.
9. HYP-HEDGE-01 is not validated: on this data the hedge adds cost without gross edge.
10. Stage 2 RRL groups A–E and the spoof_trap / stop_hunt items are out of scope for this run and have not been executed.
11. Earlier synthetic replication (v2 hedged) remains synthetic-only evidence and says nothing about markets.
