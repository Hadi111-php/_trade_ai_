# PAL lab: final completion audit — offline Bitunix ↔ Bybit pair run (BTC, Aug–Nov 2026)

Status: **research output, historical and offline only. Not a trading result.** No online connection, no order execution, no change to other systems. All numbers are after costs, from one dataset, with one uniform parameter rule and no parameter search. Nothing here is a validated edge.

## 0. Repository incident (disclosed)
The sandbox was re-provisioned during this audit. The local branch was reset to the base commit `82f13b3` and the PAL tree came back as untracked files. Git history was **not** lost: origin still held all earlier commits. The local branch was fast-forwarded to `origin/arena/13f0ba93-trade-ai` (tip `7d3146e` at that time). The tracked PAL files were checked against origin. The ignored `experiments/` directory was absent from the restored tree and cannot be recovered from git.

What was **lost** and **regenerated**:
- Ignored local artifacts: the experiment records from the first run and the built dataset file. The dataset was rebuilt from the source CSVs and reproduces the **same content fingerprint** `db198a8ef0cffcc0…`.
- The earlier experiment IDs (e.g. `EXP-580511a5…`, `EXP-1cfab9d7…`) no longer exist locally and are **superseded**. Their numbers were produced with a different parameter set (ALG-01 used `window_s=900`; ALG-07 used `history_s=3600, learn_horizon_s=900`). The earlier table remains in git history (`2397308`) and is not used here.

## 1. Timing (item 1)
- **Rule:** a 1-minute bar is available at its close, `avail_ms = open_s·1000 + 60 000`. Decisions at time t use only bars with `avail ≤ t`. Entry is the first bar with `avail > t` and is priced at that bar's close; exit is the first bar with `avail ≥ entry + h`.
- **Verified:** for both venues, the set of availability times in the dataset equals the set derived from the raw CSV rows kept by the loader. Mismatches: **0** (Bitunix 168,020 bars; Bybit 175,680 bars). Script: `scripts/audit_offline_pair.py`, output `docs/repro/audit_offline_pair.json`.
- **Label:** the entry assumption "fill at the close of the first bar after the decision, with zero processing delay" is recorded as **`ZERO_LATENCY_IDEALIZATION`**. Real fills cannot occur at that exact instant.
- **Latency sensitivity (L = extra delay of the decision):** same signals, decisions delayed by L.

| algorithm | L | base net (bps) | hedged net (bps) | base gross (bps) |
|---|---|---|---|---|
| SYN-ALG-01 | 0 s | −22.03 | −42.99 | −0.03 |
| SYN-ALG-01 | 60 s | −21.94 | −42.97 | +0.06 |
| SYN-ALG-01 | 120 s | −22.15 | −43.03 | −0.15 |
| SYN-ALG-02 | 0 s | −21.88 | −42.93 | +0.12 |
| SYN-ALG-02 | 60 s | −21.96 | −42.93 | +0.04 |
| SYN-ALG-02 | 120 s | −21.93 | −42.99 | +0.07 |
| SYN-ALG-05 | 0 s | −22.10 | −22.10 (no hedge leg) | −0.10 |
| SYN-ALG-05 | 60 s | −21.95 | −21.95 | +0.05 |
| SYN-ALG-05 | 120 s | −22.03 | −22.03 | −0.03 |
| SYN-ALG-06 | any | no signals | no signals | — |
| SYN-ALG-07 | — | **not run** (about 23 minutes per pass; see §7) | | |

Result: gross moves between roughly −0.15 and +0.12 bps with latency; net stays at about the cost floor in every case.

## 2. Bad-OHLC removal and synthetic joins (item 2)
- Rows with bad OHLC or non-positive prices are **dropped, not repaired**. Bitunix dropped 7,660 rows (about 4.4%); Bybit dropped 0.
- Consequence: the kept Bitunix series has **6,947 two-minute gaps, 344 gaps of three or more minutes, and a maximum gap of 5 minutes**. Bybit has none. The dataset does not interpolate or fill these; the gaps are real in the kept series.
- **Effect on the h=60 label:** in ALG-01 base, 376 of 8,406 trades (4.5%) held 120–180 s, not 60 s. Their mean gross is −1.30 bps against +0.03 bps for exact 60-second holds. Similar shares for ALG-02 (172 of 3,883) and ALG-05 (581 of 14,384). These trades **keep the h=60 label**. This is a known contamination of the horizon label and is not corrected, to keep the run comparable to the policy.
- **Not measured:** how stale "last available" prices used by features (windows) behave across gaps. Listed in §7.

## 3. Cost and return audit (item 3)

| item | value used | check |
|---|---|---|
| legs per base trade | 1 (primary) | counted in `evaluate` |
| legs per hedged trade | 2 (primary + opposite, equal notional) | base and hedged arms recorded separately |
| Bitunix taker fee | 0.06% per side → 12 bps round trip | config `cm_v1` |
| Bybit taker fee | 0.055% per side → 11 bps round trip | config `cm_v1` |
| slippage | 5 bps per side → 10 bps round trip per leg | config `cm_v1` |
| base cost (Bitunix primary) | 22 bps | audit: 22.00 in every base row |
| hedged cost (Bitunix + Bybit) | 43 bps | audit: 43.00 in every hedged row |
| funding | **not modeled** (`funding: UNAVAILABLE`) | recorded as a limitation, not estimated |
| maker fills, partial fills, margin, liquidation, position sizing | **not modeled** | limitation |
| gross return | sum of per-leg price returns (equal-notional, additive) | per-leg formula in `evaluate` |
| net return | gross − costs | per trade and per mean |
| overlap | same leg-key trades that overlap in time are skipped and counted | `skipped_overlap` in metrics |
| max drawdown | cumulative **additive** bps | not compounded; not used in conclusions |

## 4. Reproduction package (item 4)
- **Dataset:** built from `data/bitunix_bybit_1m/` CSVs through `pal lab offline-build --period 2026-08..2026-11`. Content fingerprint `db198a8ef0cffcc0487e8f7325819ff026910e5b0ebbf41ef6f4a03b73bb2c0f`. The gzip file is now written with `mtime=0`; its file sha256 is `30ec179c1ca6417c80239425f35e6936c292bd25781503da6483f13134dd0dfc` and is stable across rebuilds (test added).
- **Manifests (UNVERIFIED provenance, integrity only):** `manifests/bitunix_btc_1m_manifest.json`, `manifests/bybit_1m_manifest.json` (sha256 recorded in the reproduction manifest).
- **Algorithms:** SYN-ALG-01…07 at versions 1.1.0 (SYN-ALG-07 at 1.2.0). Registry records are append-only; `1.1.0`/`1.2.0` extend `sample_s` to [1, 900] for 1-minute data; `1.0.0` is unchanged.
- **Parameter rule (uniform):** registry defaults; `sample_s = 60`; `window_s = min(window_s, 900)` when present.
- **Cost model:** `cm_v1` as in §3.
- **Experiment IDs (pointers only; records missing, see above):** ALG-01 `EXP-bd9f5fca9a284fa7`; ALG-02 `EXP-f086eb76cb894c7e`; ALG-03 `EXP-b0fb75620baa4855` (NOT_TESTABLE_YET); ALG-04 `EXP-1355694f9a284c01` (NOT_TESTABLE_YET); ALG-05 `EXP-9c1bfbbd5ac64998`; ALG-06 `EXP-89e89e7f8800449a` (no signals); ALG-07@1.2.0 `EXP-22fed2a43b844d01`.
- **Files:** `docs/repro/offline_pair_manifest.json` (dataset hashes, runs, IDs, params), `docs/repro/audit_offline_pair.json` (timing, gaps, latency, cost), `docs/repro/offline_pair_results.md` (full table).
- **Command:** from `my_project/apps/pal`: `python3 scripts/reproduce_offline_pair.py` (build + all runs + manifest); `python3 scripts/audit_offline_pair.py`; `python3 scripts/build_offline_pair_table.py`; `python3 -m unittest discover -s tests`. Note: a full rerun of ALG-07 takes about 23 minutes.
- **Raw experiment records** under `experiments/lab/` are git-ignored and are **not present in the current clone** (`docs/repro/record_presence_audit.json`: 21 records MISSING, checked 2026-12-30). The manifest and the table are the only committed pointers; the numbers in them cannot be re-checked from this clone.

## 5. Full coverage (item 5)
`docs/repro/offline_pair_results.md` lists **every algorithm, both arms, and every stored horizon** (10, 30, 60, 180, 300, 900 s). Rows that are not testable or empty are kept:
- horizons 10 and 30 s: `NOT_TESTABLE_YET` (below the 60 s resolution), for every algorithm that ran;
- SYN-ALG-03 and SYN-ALG-04: `NOT_TESTABLE_YET` (they need a third source, C);
- SYN-ALG-06: `NO_SIGNALS` (zero trades at its defaults; a negative result, not an error);
- SYN-ALG-07@1.1.0: not run. Its registered range is `sample_s` in [1, 10], so the uniform rule (`sample_s = 60`) fails `check_params` (verified 2026-12-30). No result row exists for it. It is kept as history and superseded by 1.2.0.

Summary of net results at h=60 (base / hedged, bps): ALG-01 −22.03 / −42.99; ALG-02 −21.88 / −42.93; ALG-05 −22.10 / −22.10 (no hedge leg); ALG-07@1.2.0 −22.04 / −43.00. Across all horizons 60–900 s (16 base cells), base net stays between −22.23 and −21.47. For the algorithms that emit hedge legs (01, 02, 07), hedged net stays between −43.00 and −42.84. No algorithm is net-positive anywhere.

## 6. Tests and Git (item 6)
- `python3 -m unittest discover -s tests` from `my_project/apps/pal`: **149 tests OK at audit time**; **175 tests OK at HEAD** (gen2 repair and later). Added in this audit: deterministic dataset file bytes.
- Branch `arena/13f0ba93-trade-ai`, pushed. Commits in this audit are listed in §9. Working tree ignores `data/`, `experiments/`, `reports/`.

## 7. Remaining limitations
1. One dataset (BTC, four months), one parameter rule, no sub-sampling or replication across months or symbols.
2. No parameter search. Any future search needs multiple-testing correction.
3. SYN-ALG-07 latency sensitivity was **not run** (about 23 minutes per pass); only ALG-01, 02, and 05 have latency results.
   *ALG-07 provenance check (2026-12-30):* the manifest ALG-07 entry was transcribed by hand from the on-disk record `experiments/lab/EXP-22fed2a43b844d01.json` (record_sha256 `d2c3adb8…a1b7`, file sha256 `55511566…4244`). The figures in §4 and in `docs/repro/offline_pair_results.md` were compared with that record: base h=60 n=71,685, net −22.04, gross −0.04; hedged h=60 net −43.00; all four horizons match. No driver re-run was made. The record is git-ignored and is **no longer present** in this clone, so this comparison cannot be repeated from the repository. Only the committed pointer remains.
4. Dropped Bitunix bars (4.4%) may include real prices; the bad-OHLC rule (e.g. high < open) was not checked against an external source. Effect on features that use stale last-available prices across gaps is **not measured**.
5. Horizon labels are contaminated for about 4.5% of Bitunix trades (holds of 120–180 s labelled 60 s); kept, not corrected.
6. Funding is not modeled. Maker fills, partial fills, margin, liquidation, and position sizing are not modeled. Net figures are therefore optimistic.
7. Manifest provenance is UNVERIFIED (integrity only).
8. `max_drawdown` is additive bps and not used in conclusions.
9. Three-source algorithms (SYN-ALG-03, SYN-ALG-04) cannot run until a valid third source is approved.
10. HYP-HEDGE-01 is not validated: on this data the hedge adds cost (≈ +21 bps) and no gross edge.
11. RRL Stage 2 groups A–E and spoof_trap / stop_hunt were not run and are out of scope here.
12. Earlier synthetic replications are synthetic-only evidence and say nothing about markets.

## 8. Classification of results
- **Built:** offline read-only loader with sha256 verification, availability at bar close, counted-not-repaired bad OHLC; two-arm evaluation `lab_eval_v3_two_arm`; triple-source gate; 1.1.0/1.2.0 registry versions; reproduction, audit, and table scripts; deterministic dataset writer.
- **Tested:** 149 unit tests at audit time, 175 at HEAD (loader, timing, bad-OHLC, two arms, gating, policy flags, determinism); timing reconciliation against raw CSV (0 mismatches); cost arithmetic (22 / 43 bps).
- **Not testable yet:** horizons below 60 s; SYN-ALG-03 and SYN-ALG-04 (third source); any result requiring funding, maker fills, or other venues.
- **Preliminary only:** all net figures in this report (one dataset, one parameter rule, latency tested on three algorithms, ALG-07 without latency test, gap effects measured on the horizon label but not on features).
- **Negative results kept:** SYN-ALG-01, 02, 05, 07 net negative in every arm and horizon; SYN-ALG-06 no signals; SYN-ALG-07@1.1.0 not run (fails its own range check); hedge v2 adds cost without gross edge.

## 9. Commits
Branch history: `ccd85d2` (lab baseline), `657f0a3` (offline loader, two-arm evaluation, gate), `2678b2b` (pair results), `2397308` (first pair report), `3100356` (this audit: timing, gaps, latency, cost, reproduction package, full table, deterministic dataset write).

Later commits on the same branch: `7d3146e` (gen2 holdout results), `f12b640` (gen2 repair: corrected 1.1.0 versions, holdout guard, dev run), `3582141` (Drive archive pointer), `3751b57` (holdout wording and ledger run-ID correction). Every hash above is an ancestor of the branch HEAD (checked 2026-12-30).
