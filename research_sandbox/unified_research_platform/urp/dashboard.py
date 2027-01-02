"""Read-only HTTP dashboards on 127.0.0.1. GET only; every other method is refused."""
from __future__ import annotations

import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .config import PROJECTS, RUNTIME_ROOT
from .inventory import full_inventory
from .registry import Registry

NAV = [("/", "Central"), ("/pal", "PAL"), ("/hyperflow", "HyperFlow"), ("/cross", "Cross-Market")]
BANNER_COLOR = {"pal": "#1d4ed8", "hyperflow": "#047857", "cross": "#7c3aed", "central": "#334155"}


def _e(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{_e(c)}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body or '<tr><td colspan=99>none</td></tr>'}</tbody></table>"


def _layout(section: str, title: str, body: str, subtitle: str) -> str:
    nav = "".join(
        f'<a href="{href}" class="{"on" if href == section else ""}">{label}</a>' for href, label in NAV)
    color = BANNER_COLOR.get(section.strip("/") or "central", "#334155")
    name = title
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>{_e(title)} · URP</title>
<style>
body{{font-family:system-ui,sans-serif;margin:0;background:#f8fafc;color:#0f172a}}
.banner{{background:{color};color:#fff;padding:14px 20px}}
.banner b{{font-size:1.2em}} .banner small{{opacity:.9}}
nav{{display:flex;gap:4px;background:#e2e8f0;padding:8px 12px}}
nav a{{padding:6px 12px;border-radius:6px;color:#0f172a;text-decoration:none}}
nav a.on{{background:#fff;font-weight:600}}
main{{padding:16px 20px}} table{{border-collapse:collapse;width:100%;margin:8px 0 20px;background:#fff}}
th,td{{border:1px solid #cbd5e1;padding:6px 8px;text-align:left;font-size:13px;vertical-align:top}}
th{{background:#f1f5f9}} code{{font-size:12px}} .warn{{background:#fef3c7;padding:8px;border-radius:6px}}
.card{{display:inline-block;background:#fff;border:1px solid #cbd5e1;border-radius:8px;padding:12px;margin:6px;min-width:260px;vertical-align:top}}
</style></head><body>
<div class="banner"><b>{_e(name)}</b><br><small>{_e(subtitle)}</small></div>
<nav>{nav}</nav><main>{body}</main></body></html>"""


def _registry_rows(project: str) -> list[list[Any]]:
    reg = Registry(project)
    try:
        rows = []
        for e in reg.list():
            res = e["result"]
            rows.append([e["id"], e["kind"], e["name"], e["status"], res.get("verdict", ""),
                         e["created_utc"], e["content_sha256"][:12]])
        return rows
    finally:
        reg.close()


def page_central() -> str:
    inv = full_inventory()
    cards = []
    for key, meta in PROJECTS.items():
        try:
            n = Registry(key).count()
        except Exception as exc:
            n = f"ERROR {exc}"
        cards.append(f'<div class="card"><b style="color:{BANNER_COLOR[key]}">{_e(meta["name"])}</b>'
                     f'<br>venues: {_e(", ".join(meta["venues"]))}<br>{_e(meta["description"])}'
                     f'<br>experiments recorded: {_e(n)}</div>')
    safety = _table(["Control", "State"], [
        ["Online feeds / WebSocket", "not used by any platform module"],
        ["Exchange API keys", "none stored or read"],
        ["Live execution / orders", "not implemented here; original LIVE paths untouched"],
        ["Platform writes", f"only under {RUNTIME_ROOT}"],
        ["Original project DBs/registries", "opened read-only or not touched"],
    ])
    hf_live = inv["hyperflow"]["live"]
    body = (f'<h3>Projects</h3>{"".join(cards)}<h3>Safety</h3>{safety}'
            f'<div class="warn">HyperFlow original DB present: {_e(hf_live["original_db_exists"])}. '
            f'Snapshot manifest missing files: {_e(inv["hyperflow"]["snapshot"]["manifest_missing_files"])} '
            f'(of {_e(inv["hyperflow"]["snapshot"]["manifest_entries"])}).</div>')
    return _layout("/", "Unified Research Platform", body,
                   "Central · historical, offline, read-only · no live execution")


def page_pal() -> str:
    inv = full_inventory()["pal"]
    algos = _table(["ID", "Version", "Name", "Family"],
                   [[a.get("id"), a.get("version"), a.get("name"), a.get("family")] for a in inv["algorithms"]])
    data = _table(["File", "Exchange", "Symbol", "Period", "Integrity", "Provenance"],
                  [[d["file"], d["exchange"], d["symbol"], d["period"], d["integrity"], d["provenance"]]
                   for d in inv["datasets"]])
    exps = _table(["ID", "Kind", "Name", "Status", "Verdict", "Created (UTC)", "sha256"], _registry_rows("pal"))
    body = (f'<p>Venues: Bybit + Bitunix only. Algorithms are read from the PAL registry (read-only). '
            f'Ratio/formula DSL: PAL <code>pal/formula/dsl.py</code>. Pump/Dump and Anomaly '
            f'research: <b>not implemented yet</b>.</p>'
            f'<h3>Algorithm library</h3>{algos}<h3>Datasets (PAL manifests)</h3>{data}'
            f'<h3>Platform experiments (PAL namespace)</h3>{exps}')
    return _layout("/pal", "PAL Algorithm Research Lab", body,
                   "Project: PAL · venues: Bybit, Bitunix · namespace: runtime/pal")


def page_hyperflow() -> str:
    inv = full_inventory()["hyperflow"]
    brains = _table(["Brain", "Role", "Independent state"],
                    [[b["brain"], b["role"], b["independent_state"]] for b in inv["brains"]])
    shadow_rows = []
    for db in inv["shadow_dbs"]:
        if "error" in db:
            shadow_rows.append([db["file"], "ERROR", db["error"]])
        else:
            shadow_rows.append([db["file"], ", ".join(f"{t}={c}" for t, c in db["tables"].items()), ""])
    shadow = _table(["Shadow DB (read-only)", "Tables and row counts", "Note"], shadow_rows)
    live = inv["live"]
    body = (f'<p class="warn">Brains keep their own state, weights, and learning history in their original '
            f'databases. This dashboard only observes them. No brain learning runs here and no brain '
            f'state is written.</p><h3>Four-brain architecture (observed)</h3>{brains}'
            f'<h3>Shadow databases (snapshot copy)</h3>{shadow}'
            f'<h3>Original installation</h3>{_table(["Item", "Value"], [["live root", live["live_root"]], ["exists", live["live_root_exists"]], ["original DB exists", live["original_db_exists"]]])}'
            f'<h3>Platform experiments (HyperFlow namespace)</h3>'
            f'{_table(["ID", "Kind", "Name", "Status", "Verdict", "Created (UTC)", "sha256"], _registry_rows("hyperflow"))}')
    return _layout("/hyperflow", "HyperFlow Brain Research Lab", body,
                   "Project: HyperFlow · venues: Hyperliquid, Bitunix · namespace: runtime/hyperflow")


def page_cross() -> str:
    exps = _registry_rows("cross")
    sources = _table(["Source", "Venue", "Provenance", "Used"], [
        ["Bitunix BTC 1m (2026-08..11)", "bitunix", "UNVERIFIED (integrity only)", "yes"],
        ["Bybit BTC 1m (2026-08..11)", "bybit", "UNVERIFIED (integrity only)", "yes"],
        ["Hyperliquid", "hyperliquid", "no verified offline history in this platform", "not used in this run"],
    ])
    body = (f'<p>Independent historical experiments. Dev window selects the lag; test window is evaluated once. '
            f'Every result is recorded, including NOT_SUPPORTED.</p>'
            f'<h3>Sources</h3>{sources}'
            f'<h3>Experiments</h3>{_table(["ID", "Kind", "Name", "Status", "Verdict", "Created (UTC)", "sha256"], exps)}')
    return _layout("/cross", "Cross-Market Research Engine", body,
                   "Project: Cross-Market · venues: Hyperliquid, Bitunix, Bybit · namespace: runtime/cross")


ROUTES = {"/": page_central, "/pal": page_pal, "/hyperflow": page_hyperflow, "/cross": page_cross}


class Handler(BaseHTTPRequestHandler):
    server_version = "URP/0.1"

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
        path = self.path.split("?", 1)[0]
        if path == "/api/status":
            inv = full_inventory()
            payload = {"projects": {k: {"name": v["name"], "venues": v["venues"]} for k, v in PROJECTS.items()},
                       "pal_algorithms": len(inv["pal"]["algorithms"]),
                       "safety": {"online": False, "live_execution": False, "api_keys": False}}
            self._send(200, json.dumps(payload, ensure_ascii=False, indent=2), "application/json; charset=utf-8")
            return
        fn = ROUTES.get(path)
        if fn is None:
            self._send(404, _layout("/", "Not found", "<p>Unknown page.</p>", "URP"))
            return
        self._send(200, fn())

    def _refuse(self) -> None:
        self._send(405, _layout("/", "Refused", "<p>Read-only dashboard: this method is not allowed.</p>", "URP"))

    do_POST = do_PUT = do_DELETE = do_PATCH = _refuse  # noqa: N815

    def log_message(self, fmt, *args) -> None:  # keep console quiet
        return


def make_server(host: str = "127.0.0.1", port: int = 8090) -> ThreadingHTTPServer:
    if host != "127.0.0.1":
        raise ValueError("dashboard binds to 127.0.0.1 only")
    return ThreadingHTTPServer((host, port), Handler)
