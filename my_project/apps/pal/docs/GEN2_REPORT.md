# PAL Lab, Generation 2: report

Status: research result, negative. No Generation 2 algorithm is net-positive after costs on the closed holdout.
Scope: offline historical Bitunix and Bybit BTC 1m, read-only. No online, live, or third source. Hyperliquid is not a PAL source.

## 1. What was run

| Item | Value |
|---|---|
| Plan | `GEN2-PLAN-2026-12-30-01` (`config/gen2_research_run.json`, plan file sha256 `ac385379…`) |
| Dataset | `offline_btc_bitunix_bybit_2026_08_11.json.gz`, file sha256 `30ec179c…`, fingerprint `db198a8e…`, 343,700 observations |
| Roles | A = bitunix BTC, B = bybit BTC |
| Periods | train 2026-08-01..10-01, validation 10-01..11-01, **test (holdout) 11-01..12-01** |
| Purge / embargo | 900 s / 900 s |
| Selection horizon | 60 s, min_trades 30 |
| Multiple testing | Holm over (algorithm x horizon x arm) tests |

Candidates: ALG-G2-01..08 (ratio, relative return, rolling beta, out-of-sample spread, cointegration, lead-lag, adaptive relationship, vote ensemble), the independent null BASELINE-NULL-01 (random side, fixed seed), and the SYN-ALG baselines. Both arms (base and hedged) are recorded separately under identical costs. Hedge v2 is a separate hypothesis (HYP-HEDGE-01) and is not part of this result.

## 2. Holdout result (1.0.0, evaluated once)

Source: `docs/repro/gen2/gen2_summary.json` (committed) and `docs/repro/gen2/gen2_results.md` (regenerated from the summary by `scripts/build_gen2_summary.py --from-summary`).

- Net-positive cells across all evaluated (algorithm, arm, horizon) cells: **0 of 96**.
- No-signal baseline (buy and hold, gross, same interval): long A -2631 bps, long B -2630 bps, A minus B -1.5 bps.
- The random-side null BASELINE-NULL-01 at 60 s: 20,460 trades, net -22.0 bps, t -392. The cost model (about 22 bps round trip at base) dominates, so any strategy that trades often is pushed to that floor.
- Same-horizon comparison against the null: 22 of 88 comparisons are above the null, but all of those are still net-negative. The margins are 0.01 to 3.69 bps, and those cells sit between -22.47 and -18.97 bps net. This is not a relationship finding; it means the candidate loses slightly less than random trading.
- ALG-G2-05@1.0.0 and ALG-G2-07@1.0.0: NO_SIGNALS at every horizon. This is a mechanical defect, not a negative result (section 3).

## 3. Defect found and corrected: ALG-G2-05 and ALG-G2-07

The 1.0.0 records could never decide:

- ALG-G2-05: `Cointegration.decide` returns None when n < min_samples. Window 1800 s at sample 60 s gives n = 31, against min_samples = 60.
- ALG-G2-07: a decision needs the current model version to hold at least min_segment points. Window 900 s gives 16 points, against min_segment = 30.

Correction, recorded as new versions (1.0.0 is kept, not deleted):

- `ALG-G2-05@1.1.0` and `ALG-G2-07@1.1.0`: window 3600 s (n = 61 at 60 s). Thresholds, tests and signal rules are unchanged. Only `window_s` differs (enforced by a test).
- `VERSION_OVERRIDES` and `KNOWN_NO_DECISION` in `pal/lab/gen2.py` record this.

The 1.1.0 versions were evaluated on **development data only** (`config/gen2_dev_run_1_1_0.json`, label `DEVELOPMENT_ONLY_NOT_HOLDOUT`, train and validation). Results in `docs/repro/gen2_dev/gen2_dev_summary.json`:

| Algorithm | Period | Signals | n | Net mean (bps) |
|---|---|---|---|---|
| ALG-G2-05@1.1.0 | train | 10,674 | 1,649 | -22.00 |
| ALG-G2-05@1.1.0 | validation | 5,862 | 916 | -21.97 |
| ALG-G2-07@1.1.0 | train | 8,322 | 1,310 | -22.16 |
| ALG-G2-07@1.1.0 | validation | 4,326 | 686 | -21.85 |

Both now trade and both lose after costs on development data. Their holdout status is **not** evaluated (section 4).

## 4. Holdout accounting (why 1.1.0 was not run on November)

The November holdout has been consumed once. Running 1.1.0 on it would be a second look at the same data, which would invalidate the holdout. `pal/lab/holdout_guard.py` and `docs/repro/holdout_ledger.json` now enforce this:

- Consumption is keyed on the holdout **period**, not on dataset hash or plan id. The same period with a different file or plan is refused.
- The ledger entry for the first consumption is retro-recorded from the committed summary, with the plan file hash. Its run ID is `UNRECORDED`; no run ID is stored in the summary.
- Development work calls `assert_dev_only`, which refuses the test period by name. It does not stop the dataset loader from reading November rows into memory.

No November decisions or results were produced for the dev run, so ALG-G2-05@1.1.0 and ALG-G2-07@1.1.0 have **no holdout result**. Any holdout result for them requires a new preregistered plan and a new, unused holdout period.

## 5. Same-horizon null and t-statistics

- The report now compares each candidate against BASELINE-NULL-01 at the same horizon and arm.
- t-statistics are overstated. Decisions are sampled at bar resolution, but each holding period spans the full horizon, so consecutive decisions overlap and are not independent. Conclusions rest on the net sign, the CI, and the null comparison. Holm p-values inherit this overstatement.

## 6. Limitations

1. **Experiment records are lost from this clone.** The full write-once records in `experiments/` (gen1 `EXP-*` and gen2 per-algorithm trade files) were not present at repair time. Only the committed summaries (`docs/repro/gen2/gen2_summary.json`, `docs/repro/gen2_dev/gen2_dev_summary.json`) remain, with record sha256 values. The summary hashes cannot be checked against the lost files. The holdout was **not** re-run to recover them, because that would be a second holdout read.
2. **Offline dataset is reproducible.** It was rebuilt from the tracked CSVs (`data/bitunix_bybit_1m/`) and matches the recorded sha256 and fingerprint exactly. Manifest provenance is UNVERIFIED (integrity checked, source not verified).
3. **Funding is not modeled.** Net figures are after the lab cost model only; funding and borrow are excluded.
4. **One preregistered parameter set per algorithm.** No grid search, so there is no selection bias from tuning, but also no robustness check over parameters.
5. **The 1.1.0 window choice was made from the algorithm's own gate** (the decision needs n at least min_samples), not from outcomes. The dev result is still development evidence, and the window was chosen before the dev run.
6. **Single pair, single asset, one holdout month.** BTC on two venues, November only. No generalization claim.
7. **Hyperliquid and any third source are out of scope.** Three-source algorithms stay NOT_TESTABLE_YET until a valid third source is approved.
8. **spoof_trap and stop_hunt** stay out of the main experiment. Status INSUFFICIENT_EVIDENCE, historical label SUSPECTED_LEAKAGE.
9. **Online and live are forbidden.** `online_feeds_enabled` and `live_execution_enabled` remain false. `lab_settings()` refuses them when true.

## 6a. Durable copy of the ignored data

The ignored development records and the offline dataset were archived outside the sandbox:

- File: `pal_gen2_dev_and_dataset_2026-12-30.tgz` (2,493,702 bytes)
- Contents: `experiments/lab/gen2_dev/GEN2-DEV-2026-12-30-01/` (2 records) and `data/lab/offline/offline_btc_bitunix_bybit_2026_08_11.json.gz`
- sha256: `672b86343a9010240f498f98a277a189bd2e0a0cc677dea0aa6a5b786d8eaf8a`
- Location: Google Drive, file id `1bCROgmuRxj0lfBv43zPWaF5fu1XeiX-j`

The full holdout records (`experiments/lab/gen2/`) are NOT in this archive. They were not present at repair time and cannot be rebuilt without a new holdout read.

## 7. Conclusion

No Generation 2 algorithm shows a net-positive, repeatable relationship after costs on the closed holdout. Two algorithms (ALG-G2-05, ALG-G2-07) were defective as recorded: they could not decide. Their corrected versions trade and lose after costs on development data. Negative results are kept, and no algorithm or version has been deleted.

## 8. Reproduction

- Rebuild the dataset: `python3 -m pal lab offline-build --period 2026-08..2026-11 --name offline_btc_bitunix_bybit_2026_08_11` (expect sha256 `30ec179c…`).
- Rebuild the holdout tables from the committed summary: `python3 scripts/build_gen2_summary.py --from-summary`.
- Development run (train and validation only): `python3 -m pal lab gen2 dev --plan config/gen2_dev_run_1_1_0.json --execute`.
- Registration: `python3 -m pal lab gen2 register`.
