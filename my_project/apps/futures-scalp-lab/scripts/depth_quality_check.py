"""بررسی کیفیت ضبط دفتر سفارش (فقط خواندنی). خروجی: گزارش JSON + TXT.

- sha256 هر فایل با manifest مقایسه می‌شود (ناهمخوان = ERROR).
- گپ > max_gap_s، ردیف تکراری ts، ask<bid، ردیف ناقص.
- پوشش روزانه نسبت به interval (پیش‌فرض ۵ ثانیه).
- خطاهای ثبت‌شده در errors.log شمارش می‌شوند.
هیچ داده‌ای تغییر یا حذف نمی‌شود.
"""
from __future__ import annotations

import argparse, csv, glob, hashlib, json, os, statistics as st, sys


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def check_file(path: str, interval_s: float, max_gap_s: float) -> dict:
    rep = {"file": os.path.basename(path), "status": "OK", "issues": []}
    man_path = path + ".manifest.json"
    if os.path.exists(man_path):
        with open(man_path, encoding="utf-8") as mf:
            man = json.load(mf)
        if man.get("sha256") != sha256(path):
            rep["status"] = "ERROR"; rep["issues"].append("sha256 با manifest نمی‌خواند")
        rep["manifest_rows"] = man.get("rows")
    else:
        rep["issues"].append("manifest نیست")
    ts, bad_book, bad_rows = [], 0, 0
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                t = int(r["recv_ts_ms"]); bb = float(r["best_bid"]); ba = float(r["best_ask"])
            except (KeyError, ValueError, TypeError):
                bad_rows += 1; continue
            if ba < bb:
                bad_book += 1; continue
            ts.append(t)
    ts_sorted = sorted(ts)
    dup = len(ts) - len(set(ts))
    gaps = [(b - a) / 1000 for a, b in zip(ts_sorted, ts_sorted[1:])]
    big = [g for g in gaps if g > max_gap_s]
    rep.update({"rows": len(ts), "bad_rows": bad_rows, "crossed_book": bad_book, "duplicate_ts": dup,
                "gaps_over_max": len(big), "max_gap_s": round(max(gaps), 1) if gaps else None,
                "median_gap_s": round(st.median(gaps), 2) if gaps else None})
    if ts_sorted:
        span = (ts_sorted[-1] - ts_sorted[0]) / 1000
        rep["span_s"] = round(span, 1)
        rep["coverage_vs_interval"] = round(len(ts) / (span / interval_s), 3) if span > 0 else None
    if dup or bad_book or bad_rows:
        rep["status"] = "WARN" if rep["status"] == "OK" else rep["status"]
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--max-gap", type=float, default=15.0)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    d = os.path.expanduser(a.dir)
    files = sorted(glob.glob(os.path.join(d, "bitunix_depth_*.csv")))
    reps = [check_file(p, a.interval, a.max_gap) for p in files]
    err_path = os.path.join(d, "errors.log")
    n_err = 0
    if os.path.exists(err_path):
        with open(err_path, encoding="utf-8") as ef:
            n_err = sum(1 for _ in ef)
    summary = {"files": len(reps), "errors_log_lines": n_err,
               "status_counts": {s: sum(1 for r in reps if r["status"] == s) for s in ("OK", "WARN", "ERROR")},
               "reports": reps}
    out = os.path.expanduser(a.out or os.path.join(d, "quality_report.json"))
    with open(out, "w", encoding="utf-8") as of:
        json.dump(summary, of, ensure_ascii=False, indent=2)
    print(json.dumps(summary["status_counts"], ensure_ascii=False), "errors.log:", n_err, "->", out)
    return 0 if summary["status_counts"]["ERROR"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
