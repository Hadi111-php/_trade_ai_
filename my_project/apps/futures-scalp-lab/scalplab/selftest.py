"""خودآزمایی: (۱) علی بودن اندیکاتورها، (۲) سلامت خط پایهٔ تصادفی.

اجرا: python -m scalplab selftest
"""
from __future__ import annotations

import json
import os

import tempfile

from .config import LabConfig
from .data import csv_candles
from .indicators import build_snapshot
from .logger import JsonlWriter
from .runner import DEFAULT_PARAMS, run_one_seed
from .validation import metrics

FIXTURE_CSV = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "tests", "fixtures", "btcusdt_1h_bybit_real_first2000.csv")


def _real_candles(n: int):
    """کندل‌های واقعی ضبط‌شده (Bybit 1h، ۲۰۰۰ کندل اول، بدون تغییر). هرگز داده‌ی ساختگی نیست."""
    cs = csv_candles(LabConfig(csv_path=FIXTURE_CSV))
    if len(cs) < n:
        raise RuntimeError(f"fixture کوتاه‌تر از {n} کندل است: {len(cs)}")
    return cs[:n]


def _test_causality() -> bool:
    candles = _real_candles(600)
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
    # دادهٔ واقعی ضبط‌شده (fixture با manifest) — نه داده‌ی ساختگی
    real_csv = FIXTURE_CSV
    cfg = LabConfig(candles=2000, seeds=[1], horizon=6, out_dir=tempfile.mkdtemp(),
                    data_mode="csv", csv_path=real_csv)
    with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as s, \
         tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as o:
        sw, ow = JsonlWriter(s.name), JsonlWriter(o.name)
    _, per = run_one_seed(cfg, 1, sw, ow)
    sw.close(); ow.close()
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

    # ۱ب) کارمزد باید روی نوشنال (با اهرم) محاسبه شود، نه روی حجم بدون اهرم
    e = RiskEngine(RiskConfig(leverage=3.0, adaptive=False, stop_pct=0.5, trail_pct=0.3),
                   fee_bps=4)
    e.on_signal(1, 100.0, 0, "lev", 0.7)
    e.tick(101.0, 1, reversal_detected=True, reversal_reason="test")
    if not e.closed:
        print("  FAIL leverage fee: position not closed"); ok = False
    else:
        c = e.closed[0]
        # ناخالص 1%×3 = 3٪ ؛ کارمزد 2×4bps×3 = 0.24٪ ؛ خالص 2.76٪
        if abs(c["gross_pct"] - 3.0) > 1e-6 or abs(c["fee_pct"] - 0.24) > 1e-6 or abs(c["net_pct"] - 2.76) > 1e-6:
            print(f"  FAIL leverage fee: {c}"); ok = False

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
    """تشخیص ۳ حالت روند روی کندل‌های واقعی ضبط‌شده، و اینکه تریدر با روند موافق معامله کند."""
    from .regimes import compute_regimes
    from .trader_brain import TraderBrain, TraderConfig
    candles = _real_candles(2000)
    regs = compute_regimes(candles, {})
    names = {r["regime"] for r in regs if r}
    for want in ("uptrend", "downtrend", "sideways"):
        if want not in names:
            print(f"  FAIL regime: {want} پیدا نشد")
            return False

    # تریدر هرگز برخلاف روند معامله نمی‌کند
    tc = TraderConfig(symbol="BTCUSDT", data_mode="csv")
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


def _test_cloud_signals() -> bool:
    from .cloud_signals import build_signal, BAR_MS
    from .data import Candle
    ok = True
    now_ms = 1_800_000_000_000.0
    base_ts = int(now_ms // BAR_MS) * BAR_MS - 40 * BAR_MS  # last closed candle ≈ 1h ago

    def series(n, last_ts_offset=0):
        out, price = [], 100.0
        for i in range(n):
            o = price
            price = price * 1.002 + (0.4 if i % 7 == 0 else 0.0)
            out.append(Candle(ts=base_ts + i * BAR_MS, o=o, h=price * 1.003, l=o * 0.997,
                              c=price, v=100.0 + (300 if i == n - 1 else 0)))
        return out

    # ۱) خطای شبکه → NO_DATA، بدون قیمت ساختگی
    def broken(_symbol):
        raise RuntimeError("network down")
    sig = build_signal("BTCUSDT", now_ms, fetcher=broken)
    if sig["status"] != "NO_DATA" or sig["price"] is not None or sig["side"] != "WAIT":
        print(f"  FAIL no-data: {sig}"); ok = False

    # ۲) کندل ~۵۰ ساعت قدیمی → STALE، سیگنال WAIT
    old = series(40)
    stale_fetch = lambda _s: ([Candle(ts=c.ts - 50 * BAR_MS, o=c.o, h=c.h, l=c.l, c=c.c, v=c.v) for c in old], "TEST")
    sig = build_signal("BTCUSDT", now_ms, fetcher=stale_fetch)
    if sig["status"] != "STALE" or sig["side"] != "WAIT" or sig["price"] is not None:
        print(f"  FAIL stale: {sig['status']} {sig['side']}"); ok = False

    # ۳) کندل تشکیل‌نشده حذف می‌شود و قیمت = آخرین کندل بسته
    fresh = series(40)
    forming = Candle(ts=int(now_ms // BAR_MS) * BAR_MS, o=1, h=1, l=1, c=999.0, v=1)
    live_fetch = lambda _s: (fresh + [forming], "TEST")
    sig = build_signal("BTCUSDT", now_ms, fetcher=live_fetch)
    if sig["status"] != "OK" or abs(sig["price"] - fresh[-1].c) > 1e-6:
        print(f"  FAIL live/forming: status={sig['status']} price={sig['price']}"); ok = False
    if "SIMULATED" in json.dumps(sig):
        print("  FAIL: simulated marker found"); ok = False

    # ۴) کندل کم → INSUFFICIENT
    short_fetch = lambda _s: (series(5), "TEST")
    sig = build_signal("BTCUSDT", now_ms, fetcher=short_fetch)
    if sig["status"] != "INSUFFICIENT" or sig["price"] is not None:
        print(f"  FAIL insufficient: {sig['status']}"); ok = False
    return ok


def _test_security_and_platform() -> bool:
    import os
    import stat
    import tempfile
    from .api_auth import bind_host, check_request
    from .platform_guard import WakeLock, Heartbeat, self_ping
    ok = True

    def expect(cond, msg):
        nonlocal ok
        if not cond:
            print(f"  FAIL {msg}"); ok = False

    TOKEN = "s3cret-token-123"
    # ۱) توکن تنظیم‌شده: بدون توکن → 401، توکن غلط → 401
    d = check_request({}, "203.0.113.9", TOKEN)
    expect(d is not None and d[0] == 401, f"no token must be 401, got {d}")
    d = check_request({"X-API-Token": "wrong"}, "127.0.0.1", TOKEN)
    expect(d is not None and d[0] == 401, f"wrong token must be 401, got {d}")
    # ۲) توکن صحیح از هر دو راه (X-API-Token و Bearer) → مجاز
    expect(check_request({"X-API-Token": TOKEN}, "203.0.113.9", TOKEN) is None, "X-API-Token ok must pass")
    expect(check_request({"Authorization": f"Bearer {TOKEN}"}, "203.0.113.9", TOKEN) is None, "Bearer ok must pass")
    expect(check_request({"Authorization": f"bearer {TOKEN}  "}, "10.0.0.2", TOKEN) is None, "bearer case/space")
    d = check_request({"Authorization": "Basic abc"}, "127.0.0.1", TOKEN)
    expect(d is not None and d[0] == 401, "non-bearer auth must be 401")
    # ۳) توکن تنظیم‌نشده: فقط loopback؛ بقیه 403
    expect(check_request({}, "127.0.0.1", "") is None, "unset token + loopback must pass")
    expect(check_request({}, "::1", "") is None, "unset token + ipv6 loopback must pass")
    d = check_request({}, "192.168.1.20", "")
    expect(d is not None and d[0] == 403, f"unset token + LAN must be 403, got {d}")
    # ۴) آدرس bind
    expect(bind_host("") == "127.0.0.1", "no token -> loopback bind")
    expect(bind_host(TOKEN) == "0.0.0.0", "token -> all-interface bind")

    # ۵) Wake-lock: با دستورهای ساختگی termux-wake-lock/unlock روی PATH، باید اجرا و آزاد شوند
    with tempfile.TemporaryDirectory() as tmp:
        log = os.path.join(tmp, "calls.log")
        for name, tag in (("termux-wake-lock", "LOCK"), ("termux-wake-unlock", "UNLOCK")):
            path = os.path.join(tmp, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"#!/bin/sh\necho {tag} >> '{log}'\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = tmp + os.pathsep + old_path
        try:
            msgs = []
            wl = WakeLock(log=msgs.append)
            expect(wl.available, "fake termux-wake-lock must be found")
            expect(wl.acquire() is True and wl.active, "acquire must succeed")
            expect(wl.acquire() is True, "second acquire is idempotent")
            wl.release()
            wl.release()  # idempotent
            with open(log, encoding="utf-8") as f:
                calls = f.read().split()
            expect(calls == ["LOCK", "UNLOCK"], f"expected LOCK then UNLOCK once, got {calls}")
        finally:
            os.environ["PATH"] = old_path

    # ۶) بدون Termux: no-op بدون استثنا
    os.environ["PATH"] = "/nonexistent-dir-for-test"
    try:
        wl = WakeLock(log=lambda _m: None)
        expect(not wl.available and wl.acquire() is False, "no termux -> acquire False, no crash")
        wl.release()
    finally:
        os.environ["PATH"] = old_path

    # ۷) Heartbeat و self_ping
    beats = []
    hb = Heartbeat(every_sec=0, log=beats.append)
    for k in range(3):
        hb.beat(f"t={k}")
    expect(hb.beats == 3 and len(beats) == 3, "heartbeat logs every beat when every=0")
    expect(self_ping("http://127.0.0.1:1/api/ping", timeout=0.5) is False, "unreachable self_ping -> False, no raise")
    return ok


def run_selftest() -> int:
    ok1 = _test_causality()
    print("causality (no lookahead):", "PASS" if ok1 else "FAIL")
    ok2 = _test_control()
    print("random control sanity:", "PASS" if ok2 else "FAIL")
    ok3 = _test_engine()
    print("risk engine (max4/trail/stop/cb):", "PASS" if ok3 else "FAIL")
    ok4 = _test_regimes()
    print("regimes + trader discipline:", "PASS" if ok4 else "FAIL")
    ok5 = _test_cloud_signals()
    print("cloud signals (real candles only, no fake price):", "PASS" if ok5 else "FAIL")
    ok6 = _test_security_and_platform()
    print("API token auth (401/403/bind) + wake-lock + heartbeat:", "PASS" if ok6 else "FAIL")
    all_ok = ok1 and ok2 and ok3 and ok4 and ok5 and ok6
    print("SELFTEST:", "PASS" if all_ok else "FAIL")
    return 0 if all_ok else 1
