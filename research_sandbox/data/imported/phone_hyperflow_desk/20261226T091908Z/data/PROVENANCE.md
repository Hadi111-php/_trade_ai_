# Exchange Data Provenance Inventory

> **Rule:** Never label Hyperliquid CVD/aggressor_delta data as Bitunix data.

## Files on `main` (`hyperflow-desk/data/`)
- **`ohlcv_1m_{BTC,ETH,SOL,HYPE}_2026-{08,09,10,11}.csv`** (16 files, ~702k rows total)
  - Source: **Hyperliquid** (`HYPERLIQUID_SIGNALS_AND_FLOW` / `HYPERLIQUID_OHLCV_APPROXIMATION`)
  - Range: `2026-08-01 00:00:00` → `2026-11-30 23:59:00 UTC`
  - Columns: `time, coin, open, high, low, close, volume, buy_vol, sell_vol, aggressor_delta, cvd, trade_count, unique_takers, vwap, total_fees, taker_fees, maker_fees, taker_open_long_vol, taker_open_short_vol, taker_close_long_vol, taker_close_short_vol, closed_pnl_long, closed_pnl_short, funding_rate, bootstrap_source`
- **`bybit_BTCUSDT_1m.csv`**
  - Source: **Bybit** (`BYBIT_OHLCV`)
  - Columns: `timestamp, open, high, low, close, volume, turnover`

## Added on branch `arena/3181eac2-futures-scalp-lab-v2-2` (for merge to `main`)
- **`bitunix_futures_ETHUSDT_1m_2026-11-11_to_2026-11-30.csv`** (`2.0 MB`, `28,800` rows, `0` missing minutes)
  - Source: **Bitunix Futures** (`BITUNIX_OHLCV`)
  - Range: `2026-11-11 00:00:00` → `2026-11-30 23:59:00 UTC`
  - Columns: `ts, datetime_utc, open, high, low, close, volume` (NO `aggressor_delta`, NO `cvd`, NO trades/L2)
  - SHA-256: `7b686b965185770a49b8271f3de29fef72099d8b4a17fc58474cf0c85cb8cc6a`

*(Note: uploaded `ohlcv_1m_HYPE_2026-{09,10,11}.csv` were SHA-256 verified byte-identical to `origin/main` and NOT duplicated.)*

## GitHub Releases (large archives — keep out of Git tree)
- **`hist-data-v1`** (`history.sqlite3.gz`, `83.68 MB`): Bitunix BTC (~1y) + ETH (~11m) + HL/Bybit 1m OHLCV
- **`hist-1m-202608-to-202612-exclusive`** (draft, `history.sqlite3.gz`, `11.50 MB`): Bitunix BTC (`175,680` bars, complete) + ETH (`146,880` bars, missing `2026-11-11..30` filled by the CSV above)

## Missing / Unavailable Historical Data
- Historical `l2Book`, raw tick `trades`, and `1m OI` are **NOT** available for any symbol/venue.
- Historical Bitunix data for `SOL`, `HYPE`, `XRP`, `DOGE` is **NOT** present in GitHub yet; collect on Termux/local using `python3 -m core.bitunix_collector`.
