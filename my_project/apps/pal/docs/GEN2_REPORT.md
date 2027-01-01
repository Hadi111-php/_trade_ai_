# Generation 2 relationship algorithms: plan run report

**Plan:** `GEN2-PLAN-2026-12-30-01` (`config/gen2_research_run.json`, sha256 `ac385379…`), frozen before any result was seen.
**Dataset:** `offline_btc_bitunix_bybit_2026_08_11.json.gz` (REAL, read-only offline, sha256 `30ec179c…`, fingerprint `db198a8e…`). BTC 1-minute bars, A = Bitunix, B = Bybit. Manifest provenance is UNVERIFIED (integrity only).
**Holdout (test) period:** 2026-11-01 00:00 to 2026-12-01 00:00 UTC, evaluated once.
**Summary data:** `docs/repro/gen2/gen2_summary.json` (168 rows, sha256 of each of the 14 full records) and `docs/repro/gen2/gen2_results.md` (every algorithm, both arms, every horizon).

## 1. Bottom line

- **No Generation 2 algorithm is accepted.** Across all 96 tested rows (8 gen2 algorithms plus the null, 2 arms, horizons 60 to 900 s), **none has a non-negative net return after costs**.
- The best net value is **ALG-G2-06 (lead-lag), base arm, 900 s: −18.97 bps** (n = 746, gross +2.03 bps). It is still negative.
- The independent null, **BASELINE-NULL-01**, nets **−22.02 bps at 60 s** (n = 20,460). Several gen2 algorithms are less negative than the null at some horizons, but **none is positive**, and the plan's acceptance rule requires beating both baselines and being positive after costs.
- **ALG-G2-05 (cointegration) and ALG-G2-07 (adaptive CUSUM) were not tested.** Their registered defaults conflict internally: the window gives too few points for their own minimum-sample gates (ALG-G2-05: 31 points, `min_samples` 60; ALG-G2-07: 16 points, `min_segment` 30). They made zero decisions on the test period and on the full period. This is a defect in my preregistered parameters, not evidence against either idea. They were **not** tuned on the holdout (see §4 and §8).
- Gross returns are small: the largest gross value in any row is +2.56 bps (ALG-G2-02, 900 s), against a ~22 bps round-trip cost on the base arm and ~43 bps hedged.

## 2. What was run

| item | setting |
|---|---|
| algorithms | ALG-G2-01 ratio, -02 relative return, -03 rolling beta, -04 out-of-sample spread, -05 cointegration, -06 lead-lag, -07 adaptive relationship, -08 vote ensemble (all 1.0.0) |
| null | BASELINE-NULL-01 1.0.0 (seeded random side per decision, no price read) |
| comparison baselines | SYN-ALG-01 1.1.0, -02 1.1.0, -05 1.1.0, -06 1.1.0, -07 1.2.0 (same data, same costs, same test period) |
| not testable | SYN-ALG-03, -04: need a third venue (role C). NOT_TESTABLE_YET until a valid third source is approved |
| parameters | **one preregistered set per algorithm** (the registered defaults). No grid, no selection, no tuning |
| costs | lab `cost_model` from `config/pal.json` (unchanged). Funding not modeled |
| evaluation | `evaluate()` (base = one round trip; hedged = primary plus opposite equal-notional leg). Horizons below the 60 s bar resolution are NOT_TESTABLE_YET |
| causality | `causal_check` (truncation at 35% and 70% of the test grid): **OK for every algorithm** |
| multiple testing | Holm step-down over algorithm × horizon × arm (plan: `declared_trials = 8`) |
| holding | per-trade holding time compared with the horizon; the share of trades whose holding differs from the horizon is ≤ 1.7% in every tested cell |

Execution: `python3 -m pal lab gen2 run --execute` (from `my_project/apps/pal`), then `python3 scripts/build_gen2_summary.py`. Roughly one hour, most of it the bootstrap in `evaluate()` on the large SYN-ALG-05 and SYN-ALG-07 signal sets.

## 3. Results at 60 s (the selection horizon of the plan)

Net and gross in bps, after costs for net. n = number of non-overlapping trades in the arm.

| algorithm | base n | base net | base gross | hedged net | hedged gross |
|---|---:|---:|---:|---:|---:|
| ALG-G2-01 ratio | 2385 | −22.29 | −0.29 | −42.95 | +0.05 |
| ALG-G2-02 relative return | 569 | −21.46 | +0.54 | −43.06 | −0.06 |
| ALG-G2-03 rolling beta | 2027 | −22.31 | −0.31 | −43.09 | −0.09 |
| ALG-G2-04 out-of-sample spread | 6194 | −22.05 | −0.05 | −42.98 | +0.02 |
| ALG-G2-05 cointegration | 0 | NOT_TESTED (no decisions) | | NOT_TESTED | |
| ALG-G2-06 lead-lag | 1097 | −21.10 | −0.10 | = base (unhedged) | |
| ALG-G2-07 adaptive | 0 | NOT_TESTED (no decisions) | | NOT_TESTED | |
| ALG-G2-08 vote ensemble | 1032 | −22.28 | −0.28 | = base (unhedged) | |
| BASELINE-NULL-01 | 20460 | −22.02 | −0.02 | = base (unhedged) | |
| SYN-ALG-01 (1.1.0) | 6652 | −22.16 | −0.16 | −43.00 | 0.00 |
| SYN-ALG-02 (1.1.0) | 10236 | −22.27 | −0.27 | −43.03 | −0.03 |
| SYN-ALG-05 (1.1.0) | 17337 | −22.11 | −0.11 | = base (no hedge leg) | |
| SYN-ALG-06 (1.1.0) | 7845 | −22.30 | −0.30 | −43.02 | −0.02 |
| SYN-ALG-07 (1.2.0) | 17035 | −21.97 | +0.03 | −43.01 | −0.01 |

All the rows above have CI95 net intervals entirely below zero. Full 10–900 s tables, CIs, Holm-adjusted p-values and holding statistics are in `docs/repro/gen2/gen2_results.md`.

**Longer horizons (base arm, net):** ALG-G2-06 −20.77 (180 s), −20.40 (300 s), −18.97 (900 s); ALG-G2-02 −21.22, −20.80, −19.44; ALG-G2-04 −21.98, −22.07, −21.85; ALG-G2-01 −22.32, −22.87, −23.15; ALG-G2-03 −22.53, −23.02, −23.00; ALG-G2-08 −22.52, −23.28, −23.48; null −22.12, −21.72, −22.67. The less-negative values at 900 s for ALG-G2-06 and ALG-G2-02 come with small samples (n = 746 and 479) and wide CIs (ALG-G2-06 at 900 s: [−21.0, −16.7]), and they remain negative.

## 4. Interpretation

1. **Costs dominate.** The base arm costs 22 bps and the hedged arm 43 bps. Every algorithm's gross return is within about ±2.6 bps of zero, so the net is set almost entirely by the cost. The null's net is the same.
2. **Nothing beats the null after costs.** ALG-G2-06 and ALG-G2-02 are less negative than the null at some horizons. That difference is small (a few bps), comes from a small number of trades, and is not positive. Under the plan rule, that is not acceptance.
3. **Hedging doubles the cost and does not add gross edge.** This matches the earlier offline pair result (HYP-HEDGE-01 stays unvalidated on this data).
4. **Two algorithms were not tested because of my preregistered defaults.** I checked the mechanism in code and by direct count:
   - ALG-G2-05: `decide()` returns no decision when `n < min_samples`. With `window_s` 1800 and `sample_s` 60 there are 31 points, and `min_samples` is 60. No decision is possible.
   - ALG-G2-07: a decision needs `usable` = the current model version holds at least `min_segment` points. With `window_s` 900 and `sample_s` 60 there are 16 points, and `min_segment` is 30. `usable` was False at every decision.
   So these two results say nothing about cointegration or adaptive relationships. A corrected version (1.1.0 or later, with consistent windows) would be a new record. **This dataset's only holdout has been used once for the registered 1.0.0 set, so any corrected version must be tested on train and validation only, and labelled as development, not holdout**, until a new period of data exists.
5. **Unhedged algorithms** (ALG-G2-06, ALG-G2-08, and the null) show the same value in both arms by design: their signals have no hedge leg. ALG-G2-08 is an unweighted vote over gen2 components and does not beat its best component.

## 5. Status of each algorithm

Under the plan's acceptance rule (positive after costs, beats the null and the no-signal baseline, corrected for multiple testing, at least four separate periods or a holdout): **no gen2 entry is accepted**. Labels:

- ALG-G2-01, -02, -03, -04, -06, -08: `NEGATIVE_AFTER_COSTS` (holdout). Kept as tested, with results.
- ALG-G2-05, -07: `NOT_TESTED` (parameter conflict in the preregistered 1.0.0 defaults; zero decisions). Kept as registered. Not a negative result about the idea.
- BASELINE-NULL-01: reference baseline, not an algorithm.

No status is deleted or overwritten. A corrected version is a new record, and its status starts fresh (see §4 item 4 for the holdout constraint).

## 6. Checks performed (before the run)

- Every `build_record` output validates against the contract (9 of 9). The null record was failing validation (empty `invalidation_conditions`) until it was fixed; the fix is a stated condition, not a weakened rule.
- Each assumed helper (`_emit`, `HORIZONS`, `OUTPUT_SCHEMA`, `features.logs/zscore_last/std/mean/corr/ols/lead_lag`, `CausalView.grid/price_asof/t`) was checked against its source. One assumption was wrong and was fixed: the ensemble looked classes up by the wrong key.
- Unit tests (`tests/test_lab_gen2.py`, 15 tests): contract, record IDs, parameter defaults inside ranges, causal check for every algorithm, determinism, sandboxing (no network or process modules in `gen2.py` and `gen2_run.py`), null ignores prices, null uses both sides, purge and embargo bounds, Holm correction by hand, two-sided p-values, and lead-lag responding to a planted lead (258 signals with a planted lead vs 12 without).
- The full suite: **164 tests OK** (149 previous + 15 new).

## 7. Changes made to the lab (not PAL Core)

- `pal/lab/gen2.py`: 8 relationship algorithms and the null (new).
- `pal/lab/gen2_run.py`: plan validation (purge, embargo, chronological periods, registry, parameter ranges, declared trial count, dataset hash), the frozen run, and the Holm correction (new).
- `pal/lab/cli.py`: the lab catalog now merges the builtin and gen2 classes (name-clash check), and a new `pal lab gen2 {register|check|run --execute}` subcommand. Without this, gen2 records could not be registered or run through the lab CLI.
- `algorithms/registry/ALG-G2-*/1.0.0.json` and `BASELINE-NULL-01/1.0.0.json`: registered once, append-only. No existing entry was edited.
- `config/gen2_research_run.json`: the frozen plan.
- `scripts/build_gen2_summary.py`: builds the git-tracked summary.

## 8. Remaining limitations

1. **One holdout period of one month**, BTC only, one dataset. Not four separate periods. This meets the plan's "holdout" alternative but gives little power for small edges.
2. **t-statistics and p-values are not valid as stated.** Trades are overlapping in time (one trade per decision, held for up to 900 s), so the observations are dependent. The t-values are far too large to be taken literally. The sign of the net mean and the bootstrap CI (computed by the lab) are the usable evidence. Holm is applied to these t-based p-values, so its adjusted values are also too optimistic. They are reported as recorded, not as evidence.
3. **One parameter set per algorithm, no sensitivity analysis, and two algorithms with an internal parameter conflict** (§4 item 4). The holdout is spent for the 1.0.0 set, so a corrected version cannot be evaluated on it without contaminating the result. A negative result at one setting does not rule out other settings. Any search would need its own holdout and multiple-testing correction.
4. **The null is not count-matched.** The null trades at every decision (20,460 trades at 60 s), so its per-trade mean is a different sample from the algorithms' means. The plan asked for a null with the same count and direction; that is a known gap.
5. **Buy-and-hold baseline** is given as the no-signal return on the same interval (A: −2,631 bps, B: −2,630 bps, A − B log spread: −1.5 bps), not as a traded strategy. The A − B spread drift is negligible, which means a spread strategy has no trend to capture in this window.
6. **Funding not modeled.** Maker or partial fills, margin and liquidation are not modeled. Net figures are optimistic for every arm.
7. **Latency sensitivity is not run for Generation 2.** It was run for three SYN algorithms in the earlier offline pair work only.
8. **Bar-close timing.** `available = open + 60 s`, as in the earlier offline work. Bitunix has 7,660 bad-OHLC rows removed in the earlier pair run, and the same rule applies here, so gaps around those bars exist.
9. **Manifest provenance is UNVERIFIED.** The data is checked for integrity (sha256) only.
10. **Full records are git-ignored.** `experiments/lab/gen2/` holds the full records (with trades). Git holds the summary and the sha256 of each record. Reproducing the full records needs the same dataset file and the same code (plan sha256 `ac385379…`).
11. **Three-source algorithms** (SYN-ALG-03, -04) and Hyperliquid are out of scope; not run.
12. **spoof_trap and stop_hunt, RRL Stage 2 groups A to E** are not in this run.

## 9. Reproduce

```
cd my_project/apps/pal
python3 -m pal lab gen2 register                       # new records, write-once (already registered)
python3 -m pal lab gen2 check                          # plan + registry + dataset hash, no data rows read
python3 -m pal lab gen2 run --execute                  # frozen run; writes experiments/lab/gen2/GEN2-PLAN-2026-12-30-01/
python3 scripts/build_gen2_summary.py                  # docs/repro/gen2/
python3 -m unittest discover -s tests                  # 164 OK
```
