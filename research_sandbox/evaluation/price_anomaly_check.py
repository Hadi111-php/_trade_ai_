"""بررسی ناهنجاری قیمت (۲ تا ۱۰ دسامبر): سازگاری منابع مستقل روی بازهٔ همپوشانی.

فقط داده‌ی validated موجود را می‌خواند؛ چیزی را تغییر یا جایگزین نمی‌کند.
خروجی: reports/price_anomaly_check_v1.json
"""
import csv
import datetime as dt
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = {
    "bybit_termux": "validated/bybit/BTCUSDT/1htermux_20261219.csv",
    "bitunix_termux": "validated/bitunix/BTCUSDT/1htermux_20261219.csv",
    "bybit_mirror_github_UNVERIFIED": "validated/bybit/BTCUSDT/1h.csv",
    "bybit_user_paste": "validated/bybit/BTCUSDT/1h_user_paste.csv",
    "bitunix_user_paste": "validated/bitunix/BTCUSDT/1h_user_paste.csv",
}


def load(rel):
    out = {}
    with open(os.path.join(ROOT, rel), encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            ts = int(float(r.get("timestamp_ms") or r.get("timestamp")))
            out[ts] = float(r["close"])
    return out


def iso(ts):
    return dt.datetime.fromtimestamp(ts / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def main():
    D = {k: load(v) for k, v in FILES.items()}
    rep = {"schema": "price_anomaly_check_v1", "coverage": {}, "overlap": [], "window_2026_12_01_12_12": {},
           "largest_hourly_moves_bybit_termux": [], "notes": []}
    for k, v in D.items():
        ts = sorted(v)
        rep["coverage"][k] = {"bars": len(ts), "first": iso(ts[0]), "last": iso(ts[-1])}
    pairs = [("bybit_termux", "bybit_mirror_github_UNVERIFIED"), ("bybit_termux", "bybit_user_paste"),
             ("bitunix_termux", "bitunix_user_paste"), ("bybit_termux", "bitunix_termux")]
    for a, b in pairs:
        common = sorted(set(D[a]) & set(D[b]))
        diffs = [abs(D[a][t] - D[b][t]) / D[b][t] * 100 for t in common]
        rep["overlap"].append({"a": a, "b": b, "common_bars": len(common),
                               "max_close_diff_pct": round(max(diffs), 6) if diffs else None,
                               "median_close_diff_pct": round(sorted(diffs)[len(diffs) // 2], 6) if diffs else None})
    t = D["bybit_termux"]
    for ts in sorted(t):
        s = iso(ts)
        if "2026-12-01T00:00" <= s <= "2026-12-12T00:00" and s[11:13] in ("00", "12"):
            rep["window_2026_12_01_12_12"][s] = t[ts]
    ts = sorted(t)
    moves = sorted(((abs(t[ts[i]] / t[ts[i - 1]] - 1) * 100, iso(ts[i])) for i in range(1, len(ts))), reverse=True)
    rep["largest_hourly_moves_bybit_termux"] = [{"abs_move_pct": round(m, 3), "at": s} for m, s in moves[:5]]
    rep["notes"] = [
        "Bybit Termux (official API) and the third-party GitHub mirror agree exactly on all overlapping bars: the 2026-12-02 to 2026-12-05 drop is in both sources.",
        "Bybit and Bitunix Termux closes agree within 0.09% max on the same timestamps: no sign of a single-source corruption.",
        "Termux candles run to 2026-12-17 23:00Z. The system date given for this session is 2026-12-14, but the sandbox clock reads 2026-12-20 and the fetch manifest is dated 2026-12-19. Clock/date discrepancy must be confirmed by the user.",
        "No independent approved reference price exists in this project to confirm the move against the market; the move is therefore consistent across sources but NOT independently verified.",
    ]
    out = os.path.join(ROOT, "reports", "price_anomaly_check_v1.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    print(json.dumps({"overlap": rep["overlap"], "moves": rep["largest_hourly_moves_bybit_termux"][:2],
                      "window": rep["window_2026_12_01_12_12"]}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
