"""CLI: python -m scalplab [run] … | python -m scalplab selftest"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import LabConfig, load_config
from .runner import run_lab


def _fetch_bybit_command(argv):
    parser = argparse.ArgumentParser(prog="scalplab fetch_bybit")
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--tf", dest="timeframe", choices=("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "1d"), default="15m")
    parser.add_argument("--candles", type=int, default=5000)
    parser.add_argument("--category", default="linear")
    parser.add_argument("--out", default=None, help="CSV output path (default: data/<symbol>_<tf>_bybit.csv)")
    args = parser.parse_args(argv)
    path = args.out or str(Path("data") / f"{args.symbol.lower()}_{args.timeframe}_bybit.csv")
    cfg = LabConfig(data_mode="bybit", symbol=args.symbol, timeframe=args.timeframe,
                    candles=args.candles, bybit_category=args.category)
    from .data import fetch_bybit
    candles = fetch_bybit(cfg, count=args.candles, output_path=path)
    print(f"Downloaded {len(candles)} candles: {candles[0].ts} .. {candles[-1].ts}")
    return 0


def _oos_command(argv):
    parser = argparse.ArgumentParser(prog="scalplab oos")
    parser.add_argument("--source", choices=("bybit", "csv"), default="bybit")
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--tf", dest="timeframe", choices=("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "1d"), default="15m")
    parser.add_argument("--candles", type=int, default=5000)
    parser.add_argument("--csv", dest="csv_path", default=None)
    parser.add_argument("--hl-features-csv", default="",
                        help="optional Hyperliquid record_hl feature CSV")
    parser.add_argument("--train-ratio", type=float, default=0.70)
    parser.add_argument("--horizon", type=int, default=12)
    parser.add_argument("--fee-bps", type=float, default=4.0)
    parser.add_argument("--cooldown", type=int, default=5)
    parser.add_argument("--agree-min", type=int, default=2)
    parser.add_argument("--ml-weights", default="ml_weights.json")
    parser.add_argument("--ml-learning-rate", type=float, default=0.015)
    parser.add_argument("--ml-min-probability", type=float, default=0.55)
    parser.add_argument("--out", dest="out_dir", default="results")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--category", default="linear")
    args = parser.parse_args(argv)
    if args.candles < 5000:
        parser.error("OOS سخت‌گیرانه حداقل 5000 کندل لازم دارد")
    if args.source == "csv" and not args.csv_path:
        parser.error("برای --source csv مسیر --csv لازم است")
    if args.source == "csv":
        from .data import csv_candles
        check_cfg = LabConfig(data_mode="csv", csv_path=args.csv_path)
        if len(csv_candles(check_cfg)) < 5000:
            parser.error("فایل CSV برای OOS باید حداقل 5000 کندل داشته باشد")
    run_id = args.run_id or f"oos-{args.symbol.lower()}-{args.timeframe}-{args.candles}"
    csv_path = args.csv_path
    if args.source == "bybit" and not csv_path:
        csv_path = str(Path("data") / f"{args.symbol.lower()}_{args.timeframe}_bybit.csv")
    cfg = LabConfig(data_mode=args.source, symbol=args.symbol,
                    timeframe=args.timeframe, candles=args.candles,
                    csv_path=csv_path or "", hl_features_csv=args.hl_features_csv,
                    bybit_category=args.category,
                    horizon=args.horizon, fee_bps=args.fee_bps,
                    cooldown=args.cooldown, agree_min=args.agree_min,
                    ml_weights_path=args.ml_weights,
                    ml_learning_rate=args.ml_learning_rate,
                    ml_min_probability=args.ml_min_probability,
                    out_dir=args.out_dir,
                    run_id=run_id, seeds=[42])
    from .oos import run_oos
    report = run_oos(cfg, train_ratio=args.train_ratio)
    execution = report["execution"]
    print("\nManaged OOS results (holdout only):")
    print(f"SL={execution['initial_stop_atr']:.1f} ATR; BE at "
          f"{execution['break_even_trigger_atr']:.1f} ATR (+/-{execution['break_even_fee_bps']:.1f} bps); "
          f"trail at {execution['trailing_trigger_atr']:.1f} ATR / "
          f"{execution['trailing_distance_atr']:.1f} ATR; "
          f"reverse exit; max hold={execution['max_holding_bars']} bars")
    print(f"{'model':<22} {'n':>6} {'hit_net':>9} {'avg_net_bps':>13} {'profit_factor':>14}")
    for model_id, result in sorted(report["test_metrics"].items()):
        print(f"{model_id:<22} {result['n']:>6} {result['hit_net']:>9.4f} "
              f"{result['avg_net_bps']:>13.2f} {result['profit_factor']:>14.2f}")
    print("\nHoldout candle counts by regime:", report["test_regime_candles"])
    print("Adaptive ML holdout by regime:")
    for regime, model_rows in sorted(report["test_metrics_by_regime"].items()):
        result = model_rows.get("adaptive_ml", {"n": 0})
        if result["n"]:
            print(f"  {regime}: n={result['n']} hit_net={result['hit_net']:.4f} "
                  f"avg_net_bps={result['avg_net_bps']:.2f} "
                  f"profit_factor={result['profit_factor']:.2f}")
        else:
            print(f"  {regime}: n=0 (no ML signals met the threshold)")
    print("\nAdaptive ML final weights by regime:")
    for regime, weights in report["ml_weights"].items():
        print(f"  {regime}:")
        for name, value in weights.items():
            print(f"    {name}: {value:+.8f}")
    print("  updates by regime:", report["ml_training_updates_by_regime"])
    print(f"warm-up={report['train_candles']} bars, walk-forward test={report['test_candles']} bars; "
          f"updates total={report['ml_training_updates']} "
          f"(during test={report['ml_training_updates_during_test']}); "
          f"weights updated online={report['ml_weights_updated_during_test']}")
    print("report:", report["report_path"])
    return 0


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])
    if argv and argv[0] == "live":
        from .live_engine import main as live_main
        return live_main(argv[1:])
    if argv and argv[0] == "record_hl":
        from .hyperliquid_feed import main as record_hl_main
        return record_hl_main(argv[1:])
    if argv and argv[0] == "fetch_bybit":
        return _fetch_bybit_command(argv[1:])
    if argv and argv[0] == "oos":
        return _oos_command(argv[1:])
    if argv and argv[0] == "pairs":
        from .pairs import main as pairs_main
        return pairs_main(argv[1:])
    if argv and argv[0] == "selftest":
        from .selftest import run_selftest
        return run_selftest()
    if argv and argv[0] == "auto":
        argv = argv[1:]
        from .auto import run_auto
        cfg = load_config(argv)
        return run_auto(cfg)
    if argv and argv[0] == "sweep":
        argv = argv[1:]
        from .sweep import run_sweep
        cfg = load_config(argv)
        run_sweep(cfg)
        return 0

    if argv and argv[0] == "trader":
        argv = argv[1:]
        from .trader_brain import load_trader_config, run_trader
        cfg = load_trader_config(argv)
        return run_trader(cfg)

    if argv and argv[0] == "dashboard":
        argv = argv[1:]
        from .dashboard import main as dash_main
        return dash_main(argv)

    cfg = load_config(argv)
    report = run_lab(cfg)

    print(f"\nrun_id={report['run_id']}  data={report['data_mode']}  "
          f"signals={report['total_signals']}")
    print(f"label: {report['label']}")
    print("ranking:", " > ".join(report["ranking_by_net_expectancy"]) or "—")
    for mid, m in report["pooled_metrics"].items():
        if m.get("n"):
            print(f"  {mid:18s} n={m['n']:4d} hit_net={m['hit_net']:.3f} "
                  f"net_bps={m['avg_net_bps']:+.2f} ci={m['hit_net_ci95']}")
    print("report:", report["files"]["signals"].replace("signals_", "report_")
          .replace(".jsonl", ".md"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
