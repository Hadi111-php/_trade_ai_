"""اجرای پروتکل v2 (AB_PROTOCOL_V2.md). Bitunix BTC 15m. فقط Dec2026 تصمیم‌گیر است.
"""
import json, os, random, statistics as st, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path: sys.path.insert(0, ROOT)
import evaluation.ab_retrain_vs_archive_v1 as v1
OUT = os.path.join(ROOT, "reports", "ab_v2_factorial.json")
H, COST, ETA = v1.H, v1.COST, 0.1
TEST_START, DEC_START = v1.TEST_START, v1.DEC_START
NC = len(v1.CONFIGS)

def main():
    ts, c = v1.load()
    rets, vols, votes = v1.prep(ts, c)
    tr_idx = [i for i in range(len(c)) if ts[i] < v1.TR_END and i + H < len(c)]
    vol_med = st.median([vols[i] for i in tr_idx if vols[i] > 0])
    def rg(i): return v1.regime(c, i, vol_med, vols)
    # ---- TRAIN statistics
    glob = {k: [] for k in range(NC)}; reg = {}
    for i in tr_idx:
        r = rg(i)
        if r is None: continue
        for k, v in enumerate(votes[i]):
            if v == 0: continue
            p = v * (c[i + H] - c[i]) / c[i] * 1e4 - COST
            glob[k].append(p); reg.setdefault((r, k), []).append(p)
    gtop = max(range(NC), key=lambda k: st.mean(glob[k]) if len(glob[k]) >= 30 else -1e9)
    gw = [1.0 if k == gtop else 0.0 for k in range(NC)]
    rtop = {}
    for r in {key[0] for key in reg}:
        cands = [(st.mean(reg[(r, k)]), k) for k in range(NC) if len(reg.get((r, k), [])) >= 30]
        rtop[r] = max(cands)[1] if cands else None
    def wRF(i):
        r = rg(i)
        if r is None or rtop.get(r) is None: return [0.0] * NC
        return [1.0 if k == rtop[r] else 0.0 for k in range(NC)]
    def wGF(i): return gw
    # ---- reactive arms (start uniform 1)
    Gw = [1.0] * NC
    def wGR(i): return list(Gw)
    def updG(pnl, v):
        for k in range(NC):
            if v[k] != 0: Gw[k] = max(0.0, Gw[k] + ETA * pnl[k] / 100.0)
    Rw = {}
    def wRR(i):
        r = rg(i)
        if r is None: return [0.0] * NC
        return [Rw.get((r, k), 1.0) for k in range(NC)]
    def updR_factory():
        state = {"i": None}
        def upd(pnl, v):
            pass
        return upd
    # update for R-R needs regime of the entry bar: capture via closure over current entry index
    cur = {"i": None}
    def wRR2(i):
        cur["i"] = i
        return wRR(i)
    def updRR(pnl, v):
        r = rg(cur["i"])
        if r is None: return
        for k in range(NC):
            if v[k] != 0:
                Rw[(r, k)] = max(0.0, Rw.get((r, k), 1.0) + ETA * pnl[k] / 100.0)
    arms = {
        "G-F": (wGF, None), "R-F": (wRF, None),
        "G-R": (wGR, updG), "R-R": (wRR2, updRR),
    }
    trades = {}
    for name, (wf, up) in arms.items():
        tr = v1.run_arm(ts, c, votes, wf, up)
        trades[name] = [t for t in tr if t["t"] >= TEST_START]
    out = {"protocol": "AB_PROTOCOL_V2.md", "applied_to_live": False, "gtop_cfg": v1.CONFIGS[gtop],
           "rtop_cfg": {str(k): (v1.CONFIGS[v] if v is not None else None) for k, v in rtop.items()},
           "regime_vol_median_train": vol_med, "arms": {}, "hypotheses": {}}
    for name, tr in trades.items():
        test = tr
        dec = [t for t in tr if t["t"] >= DEC_START]
        out["arms"][name] = {"test_jul_nov_exploratory": v1.summarize([t for t in test if t["t"] < DEC_START]),
                              "dec2026_holdout": v1.summarize(dec),
                              "dec_ci95_mean": v1.boot_ci([t["net"] for t in dec])}
    def dnets(name, dec=True):
        return [t["net"] for t in trades[name] if (t["t"] >= DEC_START) == dec]
    out["hypotheses"]["H1_reactive_worse_dec"] = {"diff_RF_minus_RR_ci95": v1.boot_diff(dnets("R-F"), dnets("R-R")),
        "supported": bool((v1.boot_diff(dnets("R-F"), dnets("R-R")) or [0])[0] > 0)}
    out["hypotheses"]["H2_regime_better_dec"] = {"diff_RF_minus_GF_ci95": v1.boot_diff(dnets("R-F"), dnets("G-F")),
        "supported": bool((v1.boot_diff(dnets("R-F"), dnets("G-F")) or [0])[0] > 0)}
    out["hypotheses"]["H1_reactive_worse_jul_nov_exploratory"] = {"diff_RF_minus_RR_ci95": v1.boot_diff(dnets("R-F", False), dnets("R-R", False))}
    out["hypotheses"]["H2_regime_better_jul_nov_exploratory"] = {"diff_RF_minus_GF_ci95": v1.boot_diff(dnets("R-F", False), dnets("G-F", False))}
    out["hypotheses"]["H3_candidate_dec"] = {k: bool(v["dec2026_holdout"].get("n", 0) >= 15 and (v["dec2026_holdout"].get("mean_net_bps") or -1) > 0
        and (v["dec_ci95_mean"] or [-1])[0] > 0) for k, v in out["arms"].items()}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=1))

if __name__ == "__main__":
    main()
