# Archive — before Bybit/Bitunix-only redesign (2026-12-19)

Files moved here (not deleted; git history kept via `git mv`). Nothing here is used by the active pipeline.

## results_synthetic_demo/
Reports produced from synthetic or demo data (incl. report_20260830-212132) (`data_mode=synthetic` or demo ids).
Not valid as performance evidence. Kept only for audit.

## old_result_docs/
- `RESULTS_REAL_DATA.md`: results on an older Bybit 1h set with unverified provenance.
- `RESULTS_1YEAR_ANALYSIS.md`: one-year analysis on `btcusdt_1h_lastyear.csv` (provenance not recorded in the repo). Conclusions not re-verified.

## Still in place (intentionally, not archived)
- `data/*.csv` and `data/splits/`: referenced by configs/scripts; provenance is UNVERIFIED and tracked in the Phase 0 audit.
- `results/` (other files): unaudited; see PHASE0_AUDIT.md.
- `research_sandbox/data/`: new validated/quarantined data layer.

## results_pre_redesign_unverified/ (added in phase 2A cleanup)
144 result files (trader_report_*, trader_signals_*, csv-mode runs) produced by the pre-redesign pipeline on local
UNVERIFIED CSV data. Kept for audit only; not performance evidence for the Bybit/Bitunix three-brain system.
`apps/futures-scalp-lab/results/` is kept empty (`.gitkeep`) so CI report output still has a target.
