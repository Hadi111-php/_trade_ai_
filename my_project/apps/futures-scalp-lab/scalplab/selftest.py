"""خودآزمایی: (۱) علی بودن اندیکاتورها، (۲) سلامت خط پایهٔ تصادفی.

اجرا: python -m scalplab selftest
"""
from __future__ import annotations

import tempfile

from .config import LabConfig
from .data import synthetic_candles
from .indicators import build_snapshot
from .logger import JsonlWriter
from .runner import DEFAULT_PARAMS, run_one_seed
from .validation import metrics


def _test_causality() -> bool:
    cfg = LabConfig(candles=600)
    candles = synthetic_candles(cfg, seed=1)
    full = build_snapshot(candles, dict(DEFAULT_PARAMS))
    prefix = build_snapshot(candles[:400], dict(DEFAULT_PARAMS))
    for i in range(400):
        a, b = full[i], prefix[i]
        if (a is None) != (b is None):
            print(f"  FAIL causality@{i}: warmup mismatch")
            return False
        if a is None:
            continue
        for key in a:
            if a[key] is None or b[key] is None:
                if a[key] is not b[key]:
                    print(f"  FAIL causality@{i}.{key}")
                    return False
            elif abs(a[key] - b[key]) > 1e-6:
                print(f"  FAIL causality@{i}.{key}: {a[key]} != {b[key]}")
                return False
    return True


def _test_control() -> bool:
    import os
    with tempfile.TemporaryDirectory() as tmp:
        cfg = LabConfig(candles=2000, seeds=[1], horizon=6, out_dir=tmp)
        sw = JsonlWriter(os.path.join(tmp, "signals.jsonl"))
        ow = JsonlWriter(os.path.join(tmp, "outcomes.jsonl"))
        try:
            _, per, _ = run_one_seed(cfg, 1, sw, ow, load_ml_weights=False)
        finally:
            sw.close()
            ow.close()
        m = metrics(per.get("random_control", []))
        hg = m.get("hit_gross", 0.5)
        ok = m["n"] >= 50 and 0.42 <= hg <= 0.58
        print(f"  control: n={m['n']} hit_gross={hg:.3f} (باید ~0.5)")
        return ok


def _test_engine() -> bool:
    from .engine import RiskEngine, RiskConfig
    ok = True

    # ۱) سقف ۴ معامله همزمان
    e = RiskEngine(RiskConfig(max_concurrent=4), fee_bps=0)
    for k in range(6):
        e.on_signal(1, 100.0, k, f"m{k}", 0.6)
    if len(e.positions) != 4:
        print(f"  FAIL max_concurrent: {len(e.positions)} != 4"); ok = False

    # ۲) trailing stop سود را قفل می‌کند
    e = RiskEngine(RiskConfig(stop_pct=0.005, trail_pct=0.003), fee_bps=0)
    e.on_signal(1, 100.0, 0, "t", 0.7)
    for p in (101, 105, 110, 109.0):
        e.tick(p, p)
    if not e.closed or e.closed[0]["net_pct"] <= 0 or "trail" not in e.closed[0]["reason"]:
        print(f"  FAIL trailing: {e.closed}"); ok = False

    # ۳) stop اولیه ضرر را می‌بندد
    e = RiskEngine(RiskConfig(stop_pct=0.005), fee_bps=0)
    e.on_signal(1, 100.0, 0, "s", 0.6)
    e.tick(99.0, 1)
    if not e.closed or not e.closed[0]["loss"]:
        print(f"  FAIL stop-loss: {e.closed}"); ok = False

    # ۴) circuit breaker: ۲ ضرر → بستن همه + توقف
    e = RiskEngine(RiskConfig(cb_losses=2, stop_pct=0.005, max_concurrent=4), fee_bps=0)
    e.on_signal(1, 100.0, 0, "a", 0.6)
    e.on_signal(1, 100.0, 1, "b", 0.6)
    e.tick(99.0, 2)          # هر دو ضرر
    if not e.halted or e.positions:
        print(f"  FAIL cb: halted={e.halted} open={len(e.positions)}"); ok = False
    e.on_signal(1, 100.0, 3, "c", 0.6)   # بعد از halt باید reject شود
    if e.positions:
        print("  FAIL cb reject: position opened after halt"); ok = False

    return ok


def _test_regimes() -> bool:
    """تشخیص ۳ حالت روند روی داده مصنوعی، و اینکه تریدر با روند موافق معامله کند."""
    from .regimes import compute_regimes
    from .trader_brain import TraderBrain, TraderConfig
    cfg = LabConfig(candles=2000)
    candles = synthetic_candles(cfg, seed=5)
    regs = compute_regimes(candles, {})
    names = {r["regime"] for r in regs if r}
    for want in ("uptrend", "downtrend", "sideways"):
        if want not in names:
            print(f"  FAIL regime: {want} پیدا نشد")
            return False

    # تریدر هرگز برخلاف روند معامله نمی‌کند
    tc = TraderConfig(symbol="BTCUSDT", data_mode="synthetic")
    brain = TraderBrain(tc)
    from .runner import DEFAULT_PARAMS
    from .indicators import build_snapshot
    snaps = build_snapshot(candles, dict(DEFAULT_PARAMS))
    bad = 0
    for i, r in enumerate(regs):
        if r is None or snaps[i] is None:
            continue
        d = brain.decide(candles, r, snaps[i], i, candles[i].ts)
        if d["action"] == "ENTER":
            bias = {"uptrend": 1, "downtrend": -1, "sideways": 0}[r["regime"]]
            if bias == 0 and r["regime"] == "sideways" and not tc.range_trade:
                continue  # رنج و صبر — انتظار HOLD/WAIT
            if bias != 0 and d["direction"] != bias:
                bad += 1
    if bad:
        print(f"  FAIL trader: {bad} معامله برخلاف روند")
        return False
    return True


def run_selftest() -> int:
    ok1 = _test_causality()
    print("causality (no lookahead):", "PASS" if ok1 else "FAIL")
    ok2 = _test_control()
    print("random control sanity:", "PASS" if ok2 else "FAIL")
    ok3 = _test_engine()
    print("risk engine (max4/trail/stop/cb):", "PASS" if ok3 else "FAIL")
    ok4 = _test_regimes()
    print("regimes + trader discipline:", "PASS" if ok4 else "FAIL")
    ok5 = _test_command_center()
    print("command center (SQLite indexes / manual TP-SL / LIVE lock / API):",
          "PASS" if ok5 else "FAIL")
    ok6 = _test_hyperliquid_features()
    print("Hyperliquid parse/as-of/Adaptive ML fallback:", "PASS" if ok6 else "FAIL")
    ok7 = _test_pattern_miner()
    print("Pattern Miner (SQLite buckets / net expectancy / trap filter):", "PASS" if ok7 else "FAIL")
    all_ok = ok1 and ok2 and ok3 and ok4 and ok5 and ok6 and ok7
    print("SELFTEST:", "PASS" if all_ok else "FAIL")
    return 0 if all_ok else 1


def _test_command_center() -> bool:
    """SQLite indexes, forensic persistence, manual PAPER exits and LIVE lock."""
    import json
    import os
    import random
    import sqlite3
    import time
    import urllib.error
    import urllib.request
    from unittest.mock import patch
    from .data import Candle
    from .live_engine import EnvironmentLiveAdapter, LiveTradingEngine
    from .storage import Storage

    ok = True
    if LabConfig().timeframe != "15m":
        print("  FAIL shared configuration default timeframe is not 15m")
        ok = False
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "command_center.db")
        storage = Storage(db)
        try:
            synchronous = storage.conn.execute("PRAGMA synchronous").fetchone()[0]
            index_names = {row[1] for row in storage.conn.execute(
                "PRAGMA index_list(signal_forensics)")}
            if (str(storage.conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal" or
                    synchronous != 1 or
                    not {"idx_forensics_symbol_ts", "idx_forensics_status",
                         "idx_forensics_source", "idx_forensics_signal_id"}.issubset(index_names)):
                print("  FAIL SQLite WAL/NORMAL/index setup")
                ok = False
            # Populate a representative query set and assert SQLite selects the
            # composite lookup index rather than scanning the full history.
            rows = [("BTCUSDT", i, i, 100., 101., 99., 100., 1., None, "range",
                     0., 0., 0., 100., 0.01, "{}", "TEST", "OK")
                    for i in range(1, 4001)]
            with storage._lock, storage.conn:
                storage.conn.executemany("""INSERT INTO market_history
                    (symbol,ts,candle_ts,open,high,low,close,volume,pattern,regime,
                     imbalance,funding,oi_change,mark_px,spread_pct,indicators_json,source,status)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
            plan = " ".join(str(cell) for row in storage.explain_symbol_time_query()
                            for cell in row)
            started = time.perf_counter()
            with storage._lock:
                result = list(storage.conn.execute(
                    "SELECT * FROM market_history WHERE symbol=? AND ts>=? ORDER BY ts",
                    ("BTCUSDT", 3500)))
            elapsed = time.perf_counter() - started
            if "idx_market_symbol_ts" not in plan or len(result) != 501 or elapsed > 1.0:
                print(f"  FAIL SQLite indexed query: plan={plan} rows={len(result)} time={elapsed:.4f}s")
                ok = False
        finally:
            storage.close()

        # Upgrade a pre-timeframe database without losing rows; the same symbol
        # and timestamp must then be independently stored for another timeframe.
        legacy_db = os.path.join(tmp, "legacy.db")
        legacy_conn = sqlite3.connect(legacy_db)
        legacy_conn.execute("""CREATE TABLE market_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, ts INTEGER NOT NULL,
            candle_ts INTEGER, open REAL, high REAL, low REAL, close REAL, volume REAL,
            pattern TEXT, regime TEXT, imbalance REAL, funding REAL, oi_change REAL,
            mark_px REAL, spread_pct REAL, indicators_json TEXT NOT NULL DEFAULT '{}',
            source TEXT NOT NULL DEFAULT 'HYPERLIQUID', status TEXT NOT NULL DEFAULT 'OK',
            UNIQUE(symbol, ts))""")
        legacy_conn.execute("""INSERT INTO market_history(symbol,ts,candle_ts,open,high,low,close,volume)
            VALUES('BTCUSDT',1000,1000,100,101,99,100,1)""")
        legacy_conn.commit()
        legacy_conn.close()
        upgraded = Storage(legacy_db)
        try:
            legacy_row = upgraded.conn.execute(
                "SELECT timeframe FROM market_history WHERE symbol='BTCUSDT'").fetchone()
            upgraded.record_market({"symbol": "BTCUSDT", "timeframe": "15m", "ts": 1000,
                "candle_ts": 1000, "open": 100, "high": 101, "low": 99,
                "close": 100, "volume": 1})
            if legacy_row[0] != "1m" or upgraded.count_market() != 2:
                print("  FAIL legacy SQLite timeframe migration / multi-timeframe key")
                ok = False
        finally:
            upgraded.close()

        class MockSource:
            interval_ms = 60_000
            coin = "BTC"
            timeframe = "1m"

        with patch.dict(os.environ, {"SCALPLAB_ML_WEIGHTS": os.path.join(tmp, "absent-weights.json")}):
            default_engine = LiveTradingEngine(symbol="BTCUSDT", coin="BTC",
                db_path=os.path.join(tmp, "default-timeframe.db"), auto_trade=False,
                market_source=MockSource())
        if default_engine.timeframe != "15m" or default_engine.storage.get_setting("timeframe") != "15m":
            print("  FAIL no-argument live timeframe did not use/persist config default 15m")
            ok = False
        default_engine.shutdown()

        with patch.dict(os.environ, {"SCALPLAB_ML_WEIGHTS": os.path.join(tmp, "absent-weights.json")}):
            engine = LiveTradingEngine(symbol="BTCUSDT", coin="BTC", timeframe="1m",
                db_path=db, auto_trade=False, market_source=MockSource(), initial_balance=1000)
        try:
            for regime in ("bull", "bear", "range"):
                engine.model.weights[regime][0] = 0.1
                engine.model.weights[regime][14] = 0.6
                engine.model.weights[regime][15] = -0.8
                engine.model.weights[regime][16] = 0.4
                engine.model.weights[regime][17] = -0.3
                engine.model.weights[regime][10] = 0.2
            candles = synthetic_candles(LabConfig(candles=160), seed=10)
            market = {"captured_ts": int(time.time() * 1000), "mark_px": 100.0,
                "imbalance": 0.3, "ob_imbalance_5": 0.2, "ob_imbalance_10": 0.3,
                "funding": 0.0001, "oi_change": 0.5, "spread_pct": 0.01,
                "best_bid": 99.99, "best_ask": 100.01, "mid_px": 100.0}
            engine.process_market(candles, market)
            if engine.storage.count_market() < len(candles):
                print("  FAIL market candles/ticks were not persisted")
                ok = False
            if engine.last_price != 100.0:
                print("  FAIL live market price was not applied")
                ok = False
            overview = engine.status().get("models_overview", {})
            expected_models = {"ema_cross", "rsi_reversion", "donchian_breakout",
                               "bb_squeeze", "macd_flip", "adaptive_ml"}
            if ({row.get("id") for row in overview.get("models", [])} != expected_models or
                    any(row.get("vote") not in ("LONG", "SHORT", "NEUTRAL") or
                        not 0 <= row.get("confidence_pct", -1) <= 100
                        for row in overview.get("models", [])) or
                    len(overview.get("top_weights", [])) != 5 or
                    not overview.get("weights_trained") or
                    overview["top_weights"][0]["feature"] != "funding_rate"):
                print(f"  FAIL six-model monitoring overview: {overview}")
                ok = False

            server = engine.start_http("127.0.0.1", 0)
            body = json.dumps({"symbol": "BTCUSDT", "side": "LONG",
                "size_usdt": 10, "leverage": 3, "tp_pct": 1.25,
                "sl_pct": 0.75, "mode": "PAPER"}).encode("utf-8")
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/manual_order",
                data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(request, timeout=2) as response:
                order_response = json.load(response)
            position = order_response["position"]
            if (abs(position["tp_price"] - 101.25) > 1e-8 or
                    abs(position["sl_price"] - 99.25) > 1e-8):
                print(f"  FAIL manual TP/SL parameters: {position}")
                ok = False
            symbol_while_open = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/symbol",
                data=b'{"symbol":"ETHUSDT"}',
                headers={"Content-Type": "application/json"}, method="POST")
            try:
                urllib.request.urlopen(symbol_while_open, timeout=2)
                print("  FAIL engine switched symbols with an open position")
                ok = False
            except urllib.error.HTTPError as exc:
                if exc.code != 400:
                    print(f"  FAIL open-position symbol-switch status: {exc.code}")
                    ok = False
            timeframe_while_open = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/timeframe",
                data=b'{"timeframe":"5m"}',
                headers={"Content-Type": "application/json"}, method="POST")
            try:
                urllib.request.urlopen(timeframe_while_open, timeout=2)
                print("  FAIL engine changed timeframe with an open position")
                ok = False
            except urllib.error.HTTPError as exc:
                if exc.code != 400:
                    print(f"  FAIL open-position timeframe status: {exc.code}")
                    ok = False
            signal = engine.storage.recent_signals(1)[0]
            forensic_indicators = json.loads(signal["indicators_json"])
            forensic_book = json.loads(signal["orderbook_json"])
            forensic_weights = json.loads(signal["model_weights_json"])
            if (signal["source"] != "MANUAL" or not signal["signal_id"] or
                    "rsi" not in forensic_indicators or "best_bid" not in forensic_book or
                    forensic_book.get("funding_rate") != 0.0001 or
                    forensic_book.get("oi_change_pct") != 0.5 or "bull" not in forensic_weights):
                print("  FAIL complete manual signal snapshot was not persisted")
                ok = False
            with patch.dict(os.environ, {"SCALPLAB_ML_WEIGHTS": os.path.join(
                    tmp, "absent-weights.json")}):
                restored = LiveTradingEngine(symbol="BTCUSDT", coin="BTC", timeframe="1m",
                    db_path=db, auto_trade=False, market_source=MockSource(), initial_balance=1000)
            if len(restored.positions) != 1 or position["signal_id"] not in restored.positions:
                print("  FAIL persisted PAPER position did not restore after restart")
                ok = False
            restored.shutdown()

            last = candles[-1]
            take_bar = Candle(last.ts + 60_000, 100, 101.5, 100.5, 101.4, 20)
            market2 = dict(market, captured_ts=int(time.time() * 1000), mark_px=101.4)
            engine.process_market(candles + [take_bar], market2)
            closed = engine.storage.recent_positions(1)[0]
            if (closed["status"] != "CLOSED" or closed["exit_reason"] != "TAKE_PROFIT" or
                    abs(closed["exit_price"] - 101.25) > 1e-8 or
                    closed["source"] != "MANUAL" or closed["mode"] != "PAPER"):
                print(f"  FAIL manual order did not close at requested TP: {closed}")
                ok = False
            marked_chart = engine.chart_data("BTCUSDT", limit=500, timeframe="1m")
            if (not any(row.get("signal_id") == position["signal_id"]
                        for row in marked_chart.get("signals", [])) or
                    not any(row.get("signal_id") == position["signal_id"]
                            for row in marked_chart.get("trades", []))):
                print("  FAIL chart data omitted an in-range entry/exit event")
                ok = False

            # Exercise the manual-close endpoint at the current mark, independently
            # from the TP exit tested above.
            second_position = engine.manual_order({"symbol": "BTCUSDT", "side": "SHORT",
                "size_usdt": 5, "leverage": 1, "tp_pct": 2, "sl_pct": 2,
                "mode": "PAPER"})
            close_body = json.dumps({"signal_id": second_position["signal_id"]}).encode("utf-8")
            close_request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/close_position",
                data=close_body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(close_request, timeout=2) as response:
                close_result = json.load(response)
            if close_result["position"].get("exit_reason") != "MANUAL_CLOSE":
                print("  FAIL manual-close API did not close at the current mark")
                ok = False

            # LIVE remains blocked by the explicit code-level lock, with no
            # exchange adapter call and no secret ever passed in the request.
            try:
                engine.manual_order({"symbol": "BTCUSDT", "side": "LONG",
                    "size_usdt": 5, "leverage": 1, "tp_pct": 1, "sl_pct": 1,
                    "mode": "LIVE"})
                print("  FAIL LIVE order escaped default lock")
                ok = False
            except PermissionError:
                pass
            adapter_called = []
            engine.live_adapter = type("SpyAdapter", (), {
                "submit": lambda self, order: adapter_called.append(order)})()
            engine.daily_realized = -engine.daily_loss_limit
            engine._refresh_daily_pnl = lambda: None
            try:
                engine.manual_order({"symbol": "BTCUSDT", "side": "LONG",
                    "size_usdt": 5, "leverage": 1, "tp_pct": 1, "sl_pct": 1,
                    "mode": "LIVE"})
                print("  FAIL daily-loss kill switch did not block LIVE")
                ok = False
            except PermissionError as exc:
                if "kill-switch" not in str(exc).lower():
                    print(f"  FAIL wrong LIVE kill-switch reason: {exc}")
                    ok = False
            if adapter_called:
                print("  FAIL LIVE adapter called despite daily-loss kill switch")
                ok = False
            engine.daily_realized = 0.0
            try:
                EnvironmentLiveAdapter().submit({"symbol": "BTCUSDT"})
                print("  FAIL default live adapter accepted an order")
                ok = False
            except PermissionError:
                pass
            live_body = json.dumps({"symbol": "BTCUSDT", "side": "LONG",
                "size_usdt": 5, "leverage": 1, "tp_pct": 1, "sl_pct": 1,
                "mode": "LIVE"}).encode("utf-8")
            live_request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/manual_order",
                data=live_body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                urllib.request.urlopen(live_request, timeout=2)
                print("  FAIL HTTP LIVE endpoint did not enforce lock")
                ok = False
            except urllib.error.HTTPError as exc:
                if exc.code != 403:
                    print(f"  FAIL locked LIVE HTTP status: {exc.code}")
                    ok = False
            if adapter_called:
                print("  FAIL custom adapter bypassed the global LIVE lock")
                ok = False

            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{server.server_port}/api/status", timeout=2) as response:
                    status = json.load(response)
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{server.server_port}/api/chart_data?symbol=BTCUSDT&limit=3",
                        timeout=2) as response:
                    chart = json.load(response)
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{server.server_port}/api/signals?limit=10",
                        timeout=2) as response:
                    history = json.load(response)
                cors_ok = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/manual_order",
                    headers={"Origin": "http://localhost:8787"}, method="OPTIONS")
                with urllib.request.urlopen(cors_ok, timeout=2) as response:
                    allowed_origin = response.headers.get("Access-Control-Allow-Origin")
                if allowed_origin != "http://localhost:8787":
                    print("  FAIL local CORS origin was not allowed")
                    ok = False
                cors_bad = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/status",
                    headers={"Origin": "https://attacker.example"})
                try:
                    urllib.request.urlopen(cors_bad, timeout=2)
                    print("  FAIL non-local CORS origin was accepted")
                    ok = False
                except urllib.error.HTTPError as exc:
                    if exc.code != 403:
                        print(f"  FAIL non-local CORS rejection status: {exc.code}")
                        ok = False
                if (status["feed_connected"] is not True or len(chart["candles"]) != 3 or
                        status.get("timeframe") != "1m" or chart.get("timeframe") != "1m" or
                        status.get("funding_rate") != 0.0001 or
                        status.get("ob_imbalance_10") != 0.3 or status.get("ticks", 0) < 1 or
                        not history.get("signals") or not history.get("trades") or
                        not history.get("feature_names") or not history["signals"][0].get("orderbook") or
                        len(status.get("models_overview", {}).get("models", [])) != 6):
                    print(f"  FAIL command-center API status/chart/history: {status}, {len(chart['candles'])}")
                    ok = False
                auto_request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/auto_trade",
                    data=b'{"enabled":true}', headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(auto_request, timeout=2) as response:
                    auto_result = json.load(response)
                auto_off_request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/auto_trade",
                    data=b'{"enabled":false}', headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(auto_off_request, timeout=2) as response:
                    auto_off_result = json.load(response)
                if auto_result.get("auto_trade") is not True or auto_off_result.get("auto_trade") is not False:
                    print("  FAIL auto-trade control API")
                    ok = False
                timeframe_request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/timeframe",
                    data=b'{"timeframe":"5m"}',
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(timeframe_request, timeout=2) as response:
                    timeframe_result = json.load(response)
                if (timeframe_result.get("timeframe") != "5m" or
                        engine.timeframe != "5m" or engine.market_source.interval_ms != 300_000 or
                        engine.storage.get_setting("timeframe") != "5m"):
                    print("  FAIL timeframe API/source/SQLite setting update")
                    ok = False
                with patch.dict(os.environ, {"SCALPLAB_ML_WEIGHTS": os.path.join(
                        tmp, "absent-weights.json")}):
                    restored_tf = LiveTradingEngine(symbol="BTCUSDT", coin="BTC",
                        db_path=db, auto_trade=False, market_source=MockSource(),
                        initial_balance=1000)
                if restored_tf.timeframe != "5m" or restored_tf.market_source.interval_ms != 300_000:
                    print("  FAIL saved timeframe did not restore after restart")
                    ok = False
                restored_tf.shutdown()
                symbol_request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/symbol",
                    data=b'{"symbol":"ETHUSDT"}',
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(symbol_request, timeout=2) as response:
                    symbol_result = json.load(response)
                if symbol_result.get("symbol") != "ETHUSDT" or engine.market_source.coin != "ETH":
                    print("  FAIL supported symbol switch API")
                    ok = False
                eth_market = dict(market, captured_ts=int(time.time() * 1000), mark_px=2000)
                engine.process_market(candles, eth_market)
                eth_position = engine.manual_order({"symbol": "ETHUSDT", "side": "LONG",
                    "size_usdt": 5, "leverage": 2, "tp_pct": 1, "sl_pct": 1,
                    "mode": "PAPER"})
                close_all_request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/close_all",
                    data=b'{}', headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(close_all_request, timeout=2) as response:
                    close_all_result = json.load(response)
                if (close_all_result.get("count") != 1 or
                        close_all_result["closed"][0]["signal_id"] != eth_position["signal_id"] or
                        close_all_result["closed"][0]["exit_reason"] != "MANUAL_CLOSE_ALL"):
                    print("  FAIL CLOSE ALL API")
                    ok = False
            finally:
                server.shutdown()
                server.server_close()
        finally:
            engine.shutdown()

        auto_db = os.path.join(tmp, "auto.db")
        with patch.dict(os.environ, {"SCALPLAB_ML_WEIGHTS": os.path.join(tmp, "no-auto-weights.json")}):
            automatic = LiveTradingEngine(symbol="BTCUSDT", coin="BTC", timeframe="1m",
                db_path=auto_db, auto_trade=True, market_source=MockSource())
        try:
            automatic.model.weights["bull"][0] = 1.0
            automatic.model.weights["bear"][0] = -1.0
            automatic.process_market(candles, market)
            auto_positions = automatic.storage.open_positions()
            if not auto_positions or auto_positions[0]["source"] != "AUTO" or \
                    auto_positions[0]["mode"] != "PAPER":
                print("  FAIL Adaptive ML did not issue automatic PAPER order")
                ok = False
        finally:
            automatic.shutdown()
    return ok



def _test_pattern_miner() -> bool:
    """Use deterministic closed SQLite trades to validate expectancy, API, and trap blocking."""
    import csv
    import json
    import os
    import tempfile
    import time
    import urllib.request
    from unittest.mock import patch
    from .live_engine import LiveTradingEngine
    from .pattern_miner import PatternMiner, pattern_bucket
    from .storage import Storage

    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "patterns.db")
        storage = Storage(db)
        for group_name, pnl, snapshot, book in (
            ("winner", 0.20, {"regime": "bull", "rsi": 72, "atr_pct": 1.5},
             {"ob_imbalance_10": 0.35, "funding_rate": 0.0002}),
            ("trap", -0.30, {"regime": "bear", "rsi": 22, "atr_pct": 0.2},
             {"ob_imbalance_10": -0.35, "funding_rate": -0.0002}),
        ):
            for i in range(4):
                ts = 1_700_000_000_000 + (0 if group_name == "winner" else 10_000_000) + i * 60_000
                sid = f"{group_name}-{i}"
                storage.record_market({"symbol": "BTCUSDT", "timeframe": "15m",
                    "ts": ts - 1, "candle_ts": ts - 1, "open": 100, "high": 102,
                    "low": 99, "close": 101, "volume": 10, "regime": snapshot["regime"],
                    "imbalance": book["ob_imbalance_10"], "funding": book["funding_rate"],
                    "indicators": snapshot, "source": "TEST", "status": "OK"})
                storage.record_signal(symbol="BTCUSDT", ts=ts, source="AUTO" if i % 2 == 0 else "MANUAL",
                    side="LONG", price=100, reason="synthetic pattern test", indicators=snapshot,
                    orderbook=book, details={"timeframe": "15m", "tp_pct": 2.0, "sl_pct": 1.0},
                    signal_id=sid)
                storage.create_position(signal_id=sid, symbol="BTCUSDT", ts=ts,
                    source="AUTO" if i % 2 == 0 else "MANUAL", mode="PAPER", side="LONG",
                    entry_price=100, size_usdt=10, leverage=1, tp_price=102, sl_price=99,
                    details={"timeframe": "15m", "tp_pct": 2.0, "sl_pct": 1.0})
                storage.update_position(sid, ts=ts + 1000, mark_price=101,
                    pnl_unrealized=0, status="CLOSED", pnl_realized=pnl, exit_price=101,
                    exit_reason="TEST")
        storage.close()

        with patch.dict(os.environ, {"SCALPLAB_ML_WEIGHTS": os.path.join(tmp, "no-pattern-weights.json")}):
            engine = LiveTradingEngine(symbol="BTCUSDT", coin="BTC", db_path=db,
                auto_trade=False, initial_balance=1000)
        try:
            result = engine.patterns_payload(refresh=True)
            expected_winner = pattern_bucket({"regime": "bull", "rsi": 72, "atr_pct": 1.5},
                {"ob_imbalance_10": 0.35, "funding_rate": 0.0002})
            expected_trap = pattern_bucket({"regime": "bear", "rsi": 22, "atr_pct": 0.2},
                {"ob_imbalance_10": -0.35, "funding_rate": -0.0002})
            if (result["closed_trades"] != 8 or not result["winners"] or not result["traps"] or
                    result["winners"][0]["key"] != expected_winner or
                    result["traps"][0]["key"] != expected_trap or
                    result["winners"][0]["win_rate"] != 1.0 or
                    result["traps"][0]["avg_net_bps"] >= 0):
                print(f"  FAIL synthetic SQLite pattern expectancy: {result}")
                ok = False

            server = engine.start_http("127.0.0.1", 0)
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/api/patterns", timeout=2) as response:
                    api_payload = json.load(response)
                if api_payload.get("closed_trades") != 8:
                    print("  FAIL GET /api/patterns")
                    ok = False
                run_request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/patterns/run", data=b"{}",
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(run_request, timeout=2) as response:
                    if json.load(response).get("mining_source") != "sqlite_realized":
                        print("  FAIL POST /api/patterns/run")
                        ok = False
                filter_request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/patterns/filter",
                    data=b'{"enabled":true}', headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(filter_request, timeout=2) as response:
                    filter_result = json.load(response)
                trap_snap = {"regime": "bear", "rsi": 22, "atr_pct": 0.2}
                trap_market = {"ob_imbalance_10": -0.35, "funding": -0.0002}
                if (not filter_result.get("enabled") or expected_trap not in filter_result.get("blocked_patterns", []) or
                        not engine.is_pattern_blocked(trap_snap, trap_market)):
                    print("  FAIL smart filter did not block a discovered losing bucket")
                    ok = False
            finally:
                server.shutdown()
                server.server_close()
        finally:
            engine.shutdown()

        with patch.dict(os.environ, {"SCALPLAB_ML_WEIGHTS": os.path.join(tmp, "no-pattern-weights.json")}):
            restored = LiveTradingEngine(symbol="BTCUSDT", coin="BTC", db_path=db,
                auto_trade=False, initial_balance=1000)
        if not restored.pattern_filter_enabled or not restored.is_pattern_blocked(
                {"regime": "bear", "rsi": 22, "atr_pct": 0.2},
                {"ob_imbalance_10": -0.35, "funding": -0.0002}):
            print("  FAIL persisted smart pattern filter after restart")
            ok = False
        restored.shutdown()

        csv_path = os.path.join(tmp, "history.csv")
        with open(csv_path, "w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow(("timestamp", "open", "high", "low", "close", "volume"))
            price = 100.0
            for i in range(100):
                price *= 1.002 if (i // 20) % 2 == 0 else 0.998
                writer.writerow((i * 3_600_000, price, price * 1.01, price * 0.99, price, 100))
        csv_result = PatternMiner(db_path=db, min_samples=2).analyze_csv(csv_path)
        if csv_result.get("mining_source") != "csv_proxy" or csv_result.get("proxy_samples", 0) < 1:
            print("  FAIL historical CSV proxy analysis")
            ok = False
    return ok


def _test_hyperliquid_features() -> bool:
    """Keep the optional public-feed CSV/as-of and Adaptive ML path covered."""
    import os
    from .data import Candle
    from .hyperliquid_feed import (append_rows, attach_recorded_features,
        parse_l2_book, parse_meta_and_asset_ctxs)
    from .models import AdaptiveMlModel

    book = parse_l2_book({"levels": [
        [{"px": str(100-i), "sz": "2"} for i in range(10)],
        [{"px": str(101+i), "sz": "1"} for i in range(10)]]})
    contexts = parse_meta_and_asset_ctxs([
        {"universe": [{"name": "BTC"}]},
        [{"markPx": "100", "funding": "0.0001", "openInterest": "20",
          "dayNtlVlm": "12345"}]])
    if (abs(book["ob_imbalance_5"] - 1/3) > 1e-9 or
            abs(book["ob_imbalance_10"] - 1/3) > 1e-9 or
            contexts["BTC"]["funding_rate"] != 0.0001):
        print("  FAIL Hyperliquid public parser")
        return False
    with tempfile.TemporaryDirectory() as tmp:
        csv_path = os.path.join(tmp, "hl.csv")
        ts = 1_700_000_000_000
        append_rows(csv_path, [
            {"timestamp_ms": ts + 3_599_000, "coin": "BTC",
             "ob_imbalance_5": 0.2, "ob_imbalance_10": 0.3,
             "funding_rate": 0.0001, "oi_change_pct": 1.5},
            {"timestamp_ms": ts + 3_601_000, "coin": "BTC",
             "ob_imbalance_5": 0.99, "ob_imbalance_10": 0.99,
             "funding_rate": 0.01, "oi_change_pct": 99},
        ])
        snaps = [{"ema_fast": 100, "ema_slow": 99, "rsi": 55,
                  "bb_pos": 0.5, "atr_pct": 1.0}]
        matched = attach_recorded_features(
            [Candle(ts, 100, 101, 99, 100, 10)], snaps, csv_path, "BTCUSDT", "1h")
        features = AdaptiveMlModel.features(snaps[0], 100)
        if (matched != 1 or snaps[0]["ob_imbalance_5"] != 0.2 or
                snaps[0]["oi_change_pct"] != 1.5 or len(features) !=
                len(AdaptiveMlModel.FEATURE_NAMES)):
            print("  FAIL Hyperliquid as-of feature join / ML vector")
            return False
        fallback = AdaptiveMlModel.features(
            {"ema_fast": 100, "ema_slow": 100, "rsi": 50,
             "bb_pos": 0.5, "atr_pct": 1.0}, 100)
        if any(fallback[-5:]):
            print("  FAIL Hyperliquid missing-data fallback")
            return False
    return True
