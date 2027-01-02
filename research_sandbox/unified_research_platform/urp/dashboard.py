"""Read-only HTTP dashboards on 127.0.0.1. GET only; every other method is refused.

Every page shows project identity, the project switcher, implementation status, data availability,
source integrity and provenance, the last recorded experiment, and limitations.
"""
from __future__ import annotations

import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import PROJECTS, RUNTIME_ROOT
from .lab import hf_lab, status as S
from .registry import Registry

NAV = [("/", "Central"), ("/pal", "PAL"), ("/hyperflow", "HyperFlow"), ("/cross", "Cross-Market")]
COLOR = {"central": "#334155", "pal": "#1d4ed8", "hyperflow": "#047857", "cross": "#7c3aed"}
SECTION_OF = {"/": "central", "/pal": "pal", "/hyperflow": "hyperflow", "/hyperflow/replay": "hyperflow",
              "/cross": "cross"}


def e(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def table(headers: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f"<th>{e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{e(c)}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body or '<tr><td colspan=99>none</td></tr>'}</tbody></table>"


def layout(path: str, title: str, subtitle: str, body: str) -> str:
    sec = SECTION_OF.get(path, "central")
    nav = "".join(f'<a href="{h}" class="{"on" if h == path or (h != "/" and path.startswith(h)) else ""}">{l}</a>'
                  for h, l in NAV)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{e(title)} · URP</title>
<style>
body{{font-family:system-ui,sans-serif;margin:0;background:#f8fafc;color:#0f172a}}
.banner{{background:{COLOR[sec]};color:#fff;padding:14px 20px}} .banner b{{font-size:1.25em}} .banner small{{opacity:.92}}
nav{{display:flex;gap:4px;background:#e2e8f0;padding:8px 12px}} nav a{{padding:6px 12px;border-radius:6px;color:#0f172a;text-decoration:none}}
nav a.on{{background:#fff;font-weight:600}} main{{padding:16px 20px}}
table{{border-collapse:collapse;width:100%;margin:6px 0 18px;background:#fff}}
th,td{{border:1px solid #cbd5e1;padding:5px 7px;text-align:left;font-size:12.5px;vertical-align:top}} th{{background:#f1f5f9}}
code{{font-size:12px}} .warn{{background:#fef3c7;padding:8px 10px;border-radius:6px;margin:8px 0}}
.exp{{background:#ede9fe;padding:8px 10px;border-radius:6px;margin:8px 0}}
.card{{display:inline-block;background:#fff;border:1px solid #cbd5e1;border-radius:8px;padding:10px;margin:5px;min-width:250px;vertical-align:top}}
.tag{{font-size:11px;padding:1px 6px;border-radius:4px;background:#e2e8f0}}
</style></head><body>
<div class="banner"><b>{e(title)}</b><br><small>{e(subtitle)}</small></div>
<nav>{nav}</nav><main>{body}</main></body></html>"""


def _recs(project: str, kind: str, limit: int = 300) -> list[dict[str, Any]]:
    reg = Registry(project)
    try:
        return [r for r in reg.list(limit=limit) if r["kind"] == kind]
    finally:
        reg.close()


def _sel_row(sel: dict[str, Any]) -> list[Any]:
    d, t = sel.get("selected_dev") or {}, sel.get("selected_test") or {}
    return [sel.get("selected"), d.get("n"), d.get("mean_net_bps"), t.get("n"), t.get("mean_net_bps"),
            sel.get("holm_p_test_selected"), sel.get("family_size"), sel.get("verdict")]


def _data_table() -> str:
    rows = []
    for d in S.data_status():
        rows.append([d["key"], d["venue"], d["symbol"], d["integrity"], d["provenance"],
                     "yes" if d["available"] else "no", d["first_utc"], d["last_utc"], d["rows"], d["gap_bars"],
                     "; ".join(d["limitations"])])
    return table(["Source", "Venue", "Sym", "Integrity (sha256)", "Provenance", "Available", "First (UTC)",
                  "Last (UTC)", "Rows", "Gap bars", "Limitations"], rows)


def _modules(items: list[dict[str, Any]]) -> str:
    return table(["Module", "Status", "Records"], [[m["module"], m["status"], m.get("records", "")] for m in items])


def _last_line(st: dict[str, Any]) -> str:
    last = st.get("last")
    if not last:
        return "<i>no experiment recorded yet</i>"
    return (f"<code>{e(last['id'])}</code> · {e(last['kind'])} · status {e(last['status'])} · "
            f"verdict {e(last['verdict'])} · {e(last['created_utc'])}")


def page_central() -> str:
    cards = []
    ov = S.overview()
    for key, label in (("pal", "PAL"), ("hyperflow", "HyperFlow"), ("cross", "Cross-Market")):
        st = ov[key]
        run = sum(1 for m in st["modules"] if m["status"] == "IMPLEMENTED_AND_RUN")
        cards.append(
            f'<div class="card"><b style="color:{COLOR[key]}">{label}</b><br>'
            f'modules run: {run}/{len(st["modules"])} · pending items: {len(st["pending"])}<br>'
            f'last: {_last_line(st)}<br><a href="/{key if key != "cross" else "cross"}">open {label} →</a></div>')
    safety = table(["Control", "State"], [
        ["Network", "no online feed, API, or WebSocket used by platform modules"],
        ["Exchange keys / orders", "none stored, read, or sent"],
        ["LIVE execution", "not implemented; no LIVE pathway reachable from this platform"],
        ["Platform writes", f"only under {RUNTIME_ROOT}"],
        ["Original project DBs", "opened read-only (mode=ro) or not touched"],
        ["Research status", "historical, offline, read-only, paper/shadow only"],
    ])
    body = (f'<h3>Projects (isolated registries)</h3>{"".join(cards)}'
            f'<h3>Data sources: availability, integrity, provenance</h3>{_data_table()}'
            f'<h3>Safety</h3>{safety}'
            f'<div class="warn">Provenance for every source is UNVERIFIED: checksums prove file integrity only. '
            f'Hyperliquid has no verified historical data in this sandbox.</div>')
    return layout("/", "Unified Research Platform", "Central · switch projects above · no live execution", body)


def page_pal() -> str:
    st = S.pal_status()
    disc = _recs("pal", "pal_discovery")
    by_venue: dict[str, dict] = {}
    for r in disc:
        by_venue.setdefault(r["result"].get("venue", "?"), r["result"])
    dv = []
    for v, res in by_venue.items():
        sel = res.get("selection", {})
        dv.append([v] + _sel_row(sel) + [res.get("confirmation", {}).get("verdict", "-")])
    disc_tbl = table(["Venue", "Selected (dev)", "Dev n", "Dev net bps", "Test n", "Test net bps",
                      "Holm p (test)", "Family", "Verdict", "Dec confirm"], dv)
    pd_rows = []
    for kind in ("pal_pump_research", "pal_dump_research"):
        for r in _recs("pal", kind):
            for h, row in r["result"]["horizons"].items():
                t = row["test"]
                pd_rows.append([r["result"]["kind"], r["name"], h, t["n_events"], t["mean_signed_bps"],
                                t["excess_vs_baseline_bps"], t["window_status"]])
    pump_tbl = table(["Task", "Record", "Horizon", "Test events", "Mean signed bps", "Excess vs baseline bps",
                      "Window"], pd_rows)
    an_rows = []
    for r in _recs("pal", "pal_anomaly_detection"):
        for h, row in r["result"]["horizons"].items():
            t = row["test"]
            an_rows.append([r["name"], h, t["n_flagged"], t["mean_abs_fwd_flagged_bps"],
                            t["mean_abs_fwd_unflagged_bps"], t["ratio_flagged_to_unflagged"]])
    an_tbl = table(["Record", "Horizon", "Flagged (test)", "|fwd| flagged bps", "|fwd| unflagged bps",
                    "Ratio"], an_rows)
    rat = _recs("pal", "pal_ratio_lab")
    rat_tbl = table(["Config", "Dev n", "Dev net bps", "Test n", "Test net bps", "Verdict"], [
        [rat[0]["result"]["selection"].get("selected"), *(_sel_row(rat[0]["result"]["selection"])[1:5]),
         rat[0]["result"]["selection"].get("verdict")]]) if rat else "<i>not run</i>"
    fml_rows = []
    for r in _recs("pal", "pal_formula_version"):
        sp = r["result"]["spec"]
        fml_rows.append([sp["formula_id"], sp["version"], sp["sha256"][:16], sp["signal_type"],
                         ", ".join(sp["data"]["exchanges"]), r["status"]])
    for r in _recs("pal", "pal_formula_evaluation"):
        fml_rows.append([r["name"], "", "", "evaluation", "", r["status"]])
    fml_tbl = table(["Formula", "Version", "sha256", "Type", "Venue", "Status"], fml_rows)
    src = S.data_status()
    pal_src = [d for d in src if d["venue"] in ("bybit", "bitunix") and d["key"].startswith(("bybit", "bitunix"))]
    body = (f'<p>Venues: Bybit and Bitunix only. Hyperliquid is not a PAL source. Three-source algorithms remain '
            f'<b>NOT_TESTABLE_YET</b>.</p>'
            f'<p>Last experiment: {_last_line(st)}</p>'
            f'<h3>Implementation status</h3>{_modules(st["modules"])}'
            f'<h3>Preregistered discovery (selection on Aug–Sep, test Oct–Nov, Holm over family)</h3>{disc_tbl}'
            f'<div class="exp">Exploratory: test window Oct–Nov was observed in earlier phases, so every PAL verdict is '
            f'EXPLORATORY_REPLICATION. Fixed cost assumption: {10} bps round trip (sensitivity 0/10/20 in records).</div>'
            f'<h3>Pump research and dump research (separate tasks)</h3>{pump_tbl}'
            f'<h3>Anomaly detection (non-directional)</h3>{an_tbl}'
            f'<h3>Ratio lab: Bybit ETH/BTC</h3>{rat_tbl}'
            f'<h3>Formula builder and formula versions</h3>{fml_tbl}'
            f'<h3>Data availability (PAL sources)</h3>{table(["Source","Venue","Sym","Integrity","Provenance","Available","First","Last","Rows","Gaps","Limitations"],[[d["key"],d["venue"],d["symbol"],d["integrity"],d["provenance"],"yes" if d["available"] else "no",d["first_utc"],d["last_utc"],d["rows"],d["gap_bars"],"; ".join(d["limitations"])] for d in pal_src])}'
            f'<h3>Pending</h3><ul>{"".join(f"<li>{e(p)}</li>" for p in st["pending"])}</ul>')
    return layout("/pal", "PAL Algorithm Research Lab", "Project: PAL · venues: Bybit, Bitunix · registry: runtime/pal", body)


def page_hyperflow() -> str:
    st = S.hf_status()
    inv = hf_lab.inventory()
    brain_rows = [[b["brain"], b["role"], b["state_db"], "yes" if b["in_snapshot"] else "NO", b["snapshot_evidence"]]
                  for b in inv["brains"]]
    db_rows = [[d["db"], ", ".join(f"{t}={c}" for t, c in d["tables"].items())] for d in inv["dbs"]]
    rec = _recs("hyperflow", "hf_brain_replay")
    per = rec[0]["result"]["per_brain"] if rec else {}
    pb_rows = []
    for b, v in per.items():
        pb_rows.append([b, v.get("status"), v.get("observations"), v.get("nonzero_signals", ""),
                        v.get("realized_outcomes", v.get("own_outcomes_recorded", "")), v.get("note", "")])
    deps = rec[0]["result"]["dependencies"] if rec else {}
    dep_rows = [[k, v["status"], v.get("pearson", v.get("reason", "")), v.get("agreement_rate", "")] for k, v in deps.items()]
    lim = rec[0]["result"]["limitations"] if rec else []
    body = (f'<div class="warn"><b>Read-only observer.</b> Brains keep their own state, weights, memory, and learning '
            f'history. This dashboard never trains, merges, or writes a brain, and no LIVE pathway is active.</div>'
            f'<p>Last experiment: {_last_line(st)}</p>'
            f'<h3>Implementation status</h3>{_modules(st["modules"])}'
            f'<h3>Four-brain architecture and where each brain\'s state lives</h3>'
            f'{table(["Brain", "Role", "State location", "In snapshot", "Evidence in snapshot"], brain_rows)}'
            f'<h3>Per-brain reports (separate)</h3>{table(["Brain", "Status", "Observations", "Nonzero signals", "Outcomes", "Note"], pb_rows)}'
            f'<h3>Brain dependencies (pairwise)</h3>{table(["Pair", "Status", "Pearson", "Agreement"], dep_rows)}'
            f'<h3>Replay</h3><p><a href="/hyperflow/replay?offset=0&limit=50">Open replay (time-ordered, no future outcomes)</a></p>'
            f'<h3>Shadow databases (read-only)</h3>{table(["DB", "Tables (rows)"], db_rows)}'
            f'<h3>Limitations</h3><ul>{"".join(f"<li>{e(x)}</li>" for x in lim)}</ul>'
            f'<h3>Pending</h3><ul>{"".join(f"<li>{e(p)}</li>" for p in st["pending"])}</ul>')
    return layout("/hyperflow", "HyperFlow Brain Research Lab", "Project: HyperFlow · venues: Hyperliquid, Bitunix · registry: runtime/hyperflow", body)


def page_replay(query: dict[str, list[str]]) -> str:
    offset = max(0, int(query.get("offset", ["0"])[0]))
    limit = min(200, max(1, int(query.get("limit", ["50"])[0])))
    rows = hf_lab.load_b4()
    steps = list(hf_lab.replay(rows[offset:offset + limit]))
    tbl = []
    for s in steps:
        b = s["brains"]
        tbl.append([s["ts"], s["symbol"], b["Brain1_FlowBrain"]["signal"], b["Brain2_V2"]["signal"],
                    b["Brain3_B3"]["signal"], b["Brain4_Meta"]["combo"], b["Brain4_Meta"]["pred_p_up"],
                    "no outcome recorded" if s["outcome"] is None else s["outcome"]])
    nav = []
    if offset > 0:
        nav.append(f'<a href="/hyperflow/replay?offset={max(0, offset - limit)}&limit={limit}">← previous</a>')
    if offset + limit < len(rows):
        nav.append(f'<a href="/hyperflow/replay?offset={offset + limit}&limit={limit}">next →</a>')
    body = (f'<p>Steps {offset + 1}–{offset + len(steps)} of {len(rows)} (time-ordered). '
            f'Each step shows only what was logged at that timestamp.</p>'
            f'{table(["ts", "Symbol", "Brain1 sig", "Brain2 sig", "Brain3 sig", "Brain4 combo", "Brain4 p_up", "Outcome"], tbl)}'
            f'<p>{" · ".join(nav)}</p><p><a href="/hyperflow">← HyperFlow</a></p>')
    return layout("/hyperflow/replay", "HyperFlow replay", "Project: HyperFlow · read-only replay", body)


def page_cross() -> str:
    st = S.cross_status()
    recs = _recs("cross", "cross_research")
    r = recs[0]["result"] if recs else None
    if r is None:
        body = "<p><i>Cross-market research has not been run. Run: python3 -m urp cross-run</i></p>"
        return layout("/cross", "Cross-Market Research Engine", "Project: Cross-Market · venues: Hyperliquid, Bitunix, Bybit", body)
    fo = r["full_overlap"]
    sync = table(["Pair", "Pearson 15m returns", "n", "Log-volume corr", "|return| corr", "Volume leads |return| r"], [
        [k, v["pearson_15m_returns"], v["n"], v.get("log_volume_corr"), v.get("abs_return_corr"),
         v.get("volume_leads_abs_return_r")] for k, v in fo["synchronous"].items()])
    ll_rows = []
    for k, lags in fo["lead_lag"].items():
        for lag, v in lags.items():
            ll_rows.append([k, lag, v["r"], v["n"], fo["lead_lag_holm"].get(f"{k}|{lag}", "-")])
    ll = table(["Pair", "Lag (15m bars; +k: first leads)", "r", "n", "Holm p (family)"], ll_rows)
    reg_rows = []
    for reg, pairs in r["regimes"].items():
        if not isinstance(pairs, dict):
            continue
        for pair, v in pairs.items():
            reg_rows.append([reg, pair, v["pearson_15m_returns"], v["n"]])
    reg_tbl = table(["Regime (Bitunix 24h vol, dev cut points)", "Pair", "Pearson", "n"], reg_rows)
    pdrows = []
    for kind in ("pump", "dump"):
        for m, hs in r["pump_dump"][kind].items():
            if m == "cooccurring_events":
                continue
            for h, v in hs.items():
                pdrows.append([kind, m, h, v["n"], v["mean_signed_bps"], v["t"]])
    pd_tbl = table(["Task", "Market", "Horizon", "Events", "Mean signed bps", "t"], pdrows)
    stab = r["stability"]["sign_stability"]
    st_tbl = table(["Pair", "Blocks with value", "Same-sign blocks (max)"],
                   [[k, v["blocks_with_value"], v["same_sign_as_majority"]] for k, v in stab.items()])
    src = [d for d in S.data_status() if d["key"] in ("bybit_btc_1m", "bitunix_btc_1m", "hyperliquid_btc_15m", "bitunix_btc_15m_snapshot")]
    src_tbl = table(["Source", "Venue", "Integrity", "Provenance", "First", "Last", "Rows", "Limitations"],
                    [[d["key"], d["venue"], d["integrity"], d["provenance"], d["first_utc"], d["last_utc"], d["rows"],
                      "; ".join(d["limitations"])] for d in src])
    miss = [d for d in S.data_status() if d["integrity"] == "NOT_AVAILABLE"]
    miss_tbl = table(["Missing item", "Venue", "Status", "Note"], [[d["key"], d["venue"], d["limitations"][0], d["limitations"][1]] for d in miss])
    xc = r["source_crosscheck_bitunix_1m_vs_15m_snapshot"]
    body = (f'<div class="exp"><b>EXPLORATORY.</b> ' + "; ".join(e(x) for x in r["exploratory_reasons"]) + '</div>'
            f'<p>Last experiment: {_last_line(st)}</p>'
            f'<h3>Implementation status</h3>{_modules(st["modules"])}'
            f'<h3>Sources (three markets; Hyperliquid is present but unverified)</h3>{src_tbl}'
            f'<h3>Missing Hyperliquid inventory (reported, not filled)</h3>{miss_tbl}'
            f'<p>Source cross-check, Bitunix 1m resampled vs 15m snapshot: {e(xc)}</p>'
            f'<p>Panel: {r["panel"]["bars"]} aligned 15m bars, {e(r["panel"]["first_utc"])} → {e(r["panel"]["last_utc"])}</p>'
            f'<h3>Synchronous correlations and volume/volatility relations (full overlap)</h3>{sync}'
            f'<h3>Lead-lag (family Holm-corrected)</h3>{ll}'
            f'<h3>Regime-dependent synchronous correlation</h3>{reg_tbl}'
            f'<h3>Pump / dump across markets (separate tasks)</h3>{pd_tbl}'
            f'<h3>Stability across independent weekly blocks</h3>{st_tbl}'
            f'<h3>Pending</h3><ul>{"".join(f"<li>{e(p)}</li>" for p in st["pending"])}</ul>')
    return layout("/cross", "Cross-Market Research Engine", "Project: Cross-Market · venues: Hyperliquid, Bitunix, Bybit · registry: runtime/cross", body)


ROUTES = {"/": page_central, "/pal": page_pal, "/hyperflow": page_hyperflow, "/cross": page_cross}


class Handler(BaseHTTPRequestHandler):
    server_version = "URP/0.2"

    def _send(self, code: int, body: str, ctype: str = "text/html; charset=utf-8") -> None:
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        path = url.path
        if path == "/api/status":
            self._send(200, json.dumps(S.overview(), ensure_ascii=False, indent=2, default=str),
                       "application/json; charset=utf-8")
            return
        if path == "/hyperflow/replay":
            self._send(200, page_replay(parse_qs(url.query)))
            return
        fn = ROUTES.get(path)
        if fn is None:
            self._send(404, layout("/", "Not found", "URP", "<p>Unknown page.</p>"))
            return
        self._send(200, fn())

    def _refuse(self) -> None:
        self._send(405, layout("/", "Refused", "URP", "<p>Read-only dashboard: this method is not allowed.</p>"))

    do_POST = do_PUT = do_DELETE = do_PATCH = _refuse  # noqa: N815

    def log_message(self, fmt, *args) -> None:
        return


def make_server(host: str = "127.0.0.1", port: int = 8090) -> ThreadingHTTPServer:
    if host != "127.0.0.1":
        raise ValueError("dashboard binds to 127.0.0.1 only")
    return ThreadingHTTPServer((host, port), Handler)
