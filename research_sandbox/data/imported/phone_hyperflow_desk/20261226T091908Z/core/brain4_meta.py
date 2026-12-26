"""Brain 4 — مغز فرادهنده/دستیار مغز ۳ (تصحیح معماری ۲۰۲۶-۱۸-۱۲).

نقش‌ها (طبق تصحیح — مغز ۴ جایگزین مغز ۳ نیست):
1. **دروازهٔ شفاف سیگنال‌های V1/V2 در کیف ENS** (evaluate — برچسب توافق/تعارض/وتو).
2. **فرادهنده (Path B):** از نتایجِ ارزیابیِ سیگنال‌های V1/V2 روی بیت‌یونیکس یاد
   می‌گیرد «کدام الگو × کدام شرایط بازار» جواب داده و **توصیهٔ نسخه‌دار** به مغز ۳
   می‌فرستد (رابطه‌محور، نه نمرهٔ ثابت هر مغز). توصیه فقط روی تصمیم‌های **آینده** اثر
   دارد (applies_from_seq) — هرگز برگشتی.
3. **مشاهده‌گر مغز ۳:** هر سیگنالِ مستقل مغز ۳ را با اسنپ‌شات هایپرلیکوئیدِ همان لحظه
   (یا MISSING صادقانه) به‌صورت immutable ثبت می‌کند — بدون دخالت در یادگیری مغز ۳.

قواعد ثابت‌اند و در تنظیمات (`b4_*`) نمایش داده می‌شوند — نه میانگین کور،
نه یادگیری مدل تا n>200 (قانون «بدون پیچیدگی بدون توجیه داده»).

قواعد (شفاف، قابل تنظیم):
* موافقت چندمغز: اگر ≥ `b4_min_brains_agree` مغز در پنجرهٔ `b4_max_age_sec` هم‌جهت
  باشند → agreement_type="multi_same" و اطمینان × `b4_agreement_bonus`.
* تعارض: مغز مخالفِ جدی در پنجره → اگر `b4_conflict_veto` = 1 وتوی صادقانه (SKIP با دلیل).
* تک‌مغز: فقط با `b4_single_brain_allowed` مجاز است (برچسب "single").
* ضعف/کهنگی: اطمینان زیر `b4_min_confidence` یا سیگنال قدیمی‌تر از پنجره → SKIP.
هر خروجی شامل اعضا (brain_ids + الگوها + احتمال‌ها) است تا در داشبورد مشخص بماند
«کدام مغز و الگو، یا توافق چندمغز» باعث هر معامله شده است.
"""

from __future__ import annotations

import collections
import json
import math
import time
from typing import Any

from .bx_portfolio import (
    B4_SETTING_DEFAULTS,
    B4_SETTING_KEYS,
    DEFENSIVE_EXIT_REASONS,
    _f,
    normalize_exit_reason,
)


class Brain4Meta:
    """تصمیم‌گیرندهٔ قاعده‌محور — خروجی همیشه همراهِ دلیل و اعضا."""

    def __init__(self, db: Any, now_fn=None, lead_lag_window_sec: float = 15.0) -> None:
        self.db = db
        self._now = now_fn or time.time
        self._observations: list[dict[str, Any]] = []
        self._outcome_bank: list[dict[str, Any]] = []
        self._lag_window_sec = max(5.0, float(lead_lag_window_sec))
        # بافر حلقوی تیک‌های قیمتی ۵ تا ۱۵ ثانیه اخیر برای تحلیل Lead-Lag
        self._price_ring: dict[tuple[str, str], collections.deque[tuple[float, float]]] = {}
        self._lead_lag_cache: dict[str, dict[str, Any]] = {}
        self._load_or_rebuild_edge_bank()

    def record_observation(self, obs: dict[str, Any]) -> dict[str, Any]:
        """ثبت مشاهدهٔ غیرمجوز (مثل entry_rejected) برای یادگیری بدون مجوز بازکردن."""
        entry = {
            **dict(obs or {}),
            "permission_to_open": False,
            "recorded_ts": float(self._now()),
        }
        self._observations.append(entry)
        if len(self._observations) > 500:
            self._observations = self._observations[-500:]
        return entry

    def recent_observations(self, limit: int = 100) -> list[dict[str, Any]]:
        """خواندن مشاهدات ثبت‌شدهٔ مغز ۴ (شامل entry_rejected)."""
        n = max(1, int(limit or 100))
        return list(self._observations[-n:])

    # ==== Phase 4 Bridge: chronological PAPER -> LIVE selective EdgeBank ====

    def _load_or_rebuild_edge_bank(self) -> int:
        """Load b4_edge_bank chronologically; rebuild once from closed trades/bx_trades if empty."""
        try:
            if not hasattr(self.db, "b4_load_edge_bank"):
                return 0
            rows = self.db.b4_load_edge_bank()
            if not rows:
                self.rebuild_edge_bank_if_empty()
                rows = self.db.b4_load_edge_bank()
            self._outcome_bank = [
                {
                    "outcome_ts": float(r["outcome_ts"]),
                    "brain_id": str(r.get("brain_id") or "v1").lower(),
                    "symbol": "",
                    "side": "",
                    "pattern_key": str(r.get("pattern_key") or "UNKNOWN"),
                    "market_regime": str(r.get("market_regime") or "UNKNOWN").upper(),
                    "regime_family": str(r.get("regime_family") or "UNKNOWN").upper(),
                    "net_return_after_fees_pct": float(r["net_return_after_fees"]),
                    "win": 1 if int(r.get("win") or 0) else 0,
                    "source_mode": str(r.get("source_mode") or "PAPER").upper(),
                }
                for r in rows
            ]
            return len(self._outcome_bank)
        except Exception:
            return 0

    def rebuild_edge_bank_if_empty(self) -> int:
        """One-time chronological rebuild of b4_edge_bank from historical closed trades/bx_trades."""
        if not hasattr(self.db, "b4_edge_bank_count") or self.db.b4_edge_bank_count() > 0:
            return 0
        rebuilt: list[dict[str, Any]] = []
        try:
            with self.db._lock:
                t_rows = self.db._conn.execute(
                    """SELECT id, closed_at, mode, brain_id, pattern_key, realized_pnl_pct
                       FROM trades WHERE status='CLOSED' AND realized_pnl_pct IS NOT NULL
                       ORDER BY closed_at ASC, id ASC"""
                ).fetchall()
            for r in t_rows:
                rebuilt.append({
                    "outcome_ts": float(r["closed_at"] or 0.0),
                    "brain_id": str(r["brain_id"] or "v1").lower(),
                    "pattern_key": str(r["pattern_key"] or "UNKNOWN"),
                    "market_regime": "UNKNOWN",
                    "net_return_after_fees_pct": float(r["realized_pnl_pct"]),
                    "outcome": float(r["realized_pnl_pct"]),
                    "source_mode": "LIVE" if str(r["mode"] or "").upper() == "LIVE" else "PAPER",
                    "source_ref": f"trades:{r['id']}",
                })
        except Exception:
            pass
        try:
            for t in self.db.bx_get_all_trades(status="CLOSED"):
                net_pct = _f(t.get("net_pnl_pct"), None)
                if net_pct is None:
                    margin = _f(t.get("position_usdt"), 0.0) or 0.0
                    lev = _f(t.get("leverage"), 1.0) or 1.0
                    pnl = _f(t.get("net_pnl"), None)
                    notional = margin * lev
                    if pnl is not None and notional > 0:
                        net_pct = pnl / notional * 100.0
                if net_pct is None:
                    continue
                try:
                    crit = json.loads(t.get("criteria_json") or "{}")
                except (TypeError, ValueError):
                    crit = {}
                rebuilt.append({
                    "outcome_ts": float(t.get("exit_ts") or t.get("entry_ts") or 0.0),
                    "brain_id": str(t.get("brain_id") or "v1").lower(),
                    "pattern_key": str(t.get("pattern_key") or "UNKNOWN"),
                    "market_regime": str(crit.get("market_regime") or "UNKNOWN"),
                    "net_return_after_fees_pct": float(net_pct),
                    "outcome": t.get("outcome"),
                    "source_mode": "PAPER",
                    "source_ref": f"bx_trades:{t.get('id')}",
                })
        except Exception:
            pass
        rebuilt.sort(key=lambda x: x["outcome_ts"])
        inserted = 0
        for row in rebuilt:
            if self.record_outcome(row, _persist_only=True):
                inserted += 1
        return inserted

    def record_outcome(self, outcome: dict[str, Any], *, _persist_only: bool = False) -> bool:
        """Append a fee-net outcome to Brain 4's chronological EdgeBank and persist to SQLite."""
        from .mode_gates import regime_family
        raw = dict(outcome or {})
        out_ts = _f(raw.get("outcome_ts") if raw.get("outcome_ts") is not None else raw.get("ts"), 0.0) or 0.0
        net = _f(
            raw.get("net_return_after_fees_pct")
            if raw.get("net_return_after_fees_pct") is not None
            else raw.get("net_return_after_fees"),
            None,
        )
        if net is None:
            return False
        regime = str(raw.get("market_regime") or "UNKNOWN").strip().upper() or "UNKNOWN"
        fam = regime_family(regime)
        win = 1 if float(net) > 0.0 else 0
        src_mode = str(raw.get("source_mode") or "PAPER").upper()
        brain_id = str(raw.get("brain_id") or "v1").lower()
        pkey = str(raw.get("pattern_key") or "UNKNOWN")
        src_ref = raw.get("source_ref")
        if hasattr(self.db, "b4_insert_edge_row"):
            row_id = self.db.b4_insert_edge_row({
                "pattern_key": pkey,
                "market_regime": regime,
                "regime_family": fam,
                "source_mode": src_mode,
                "outcome_ts": float(out_ts),
                "outcome": raw.get("outcome", float(net)),
                "net_return_after_fees": float(net),
                "win": win,
                "brain_id": brain_id,
                "source_ref": src_ref,
            })
            if src_ref is not None and row_id is None:
                return False
        if not _persist_only:
            self._outcome_bank.append({
                "outcome_ts": float(out_ts),
                "brain_id": brain_id,
                "symbol": str(raw.get("symbol") or "").upper(),
                "side": str(raw.get("side") or "").upper(),
                "pattern_key": pkey,
                "market_regime": regime,
                "regime_family": fam,
                "net_return_after_fees_pct": float(net),
                "win": win,
                "source_mode": src_mode,
            })
        return True

    def cell_stats(
        self,
        pattern_key: str,
        market_regime: str,
        as_of_ts: float,
        *,
        brain_id: str | None = None,
        n_min: int = 30,
        rolling_n: int = 50,
    ) -> dict[str, Any]:
        """Strictly chronological (outcome_ts < as_of_ts) stats for (pattern × regime)."""
        from .mode_gates import regime_family
        pkey = str(pattern_key or "UNKNOWN")
        regime = str(market_regime or "UNKNOWN").strip().upper() or "UNKNOWN"
        fam = regime_family(regime)
        b_filter = str(brain_id).lower() if brain_id else None
        cutoff = float(as_of_ts)

        def _agg(rows: list[dict[str, Any]], level: str) -> dict[str, Any]:
            n = len(rows)
            if n == 0:
                return {
                    "n": 0, "win_rate": None, "net_return_mean": None,
                    "recent_n": 0, "recent_win_rate": None, "recent_net_return_mean": None,
                    "last_update_ts": None, "regime_family": fam, "level": level,
                }
            rows_sorted = sorted(rows, key=lambda r: r["outcome_ts"])
            wins = sum(r["win"] for r in rows_sorted)
            net_mean = sum(r["net_return_after_fees_pct"] for r in rows_sorted) / n
            rec = rows_sorted[-max(1, int(rolling_n)):]
            rec_n = len(rec)
            return {
                "n": n,
                "win_rate": round(wins / n, 4),
                "net_return_mean": round(net_mean, 6),
                "recent_n": rec_n,
                "recent_win_rate": round(sum(r["win"] for r in rec) / rec_n, 4),
                "recent_net_return_mean": round(sum(r["net_return_after_fees_pct"] for r in rec) / rec_n, 6),
                "last_update_ts": rows_sorted[-1]["outcome_ts"],
                "regime_family": fam,
                "level": level,
            }

        causal = [
            r for r in self._outcome_bank
            if r["outcome_ts"] < cutoff
            and r["pattern_key"] == pkey
            and (b_filter is None or r["brain_id"] == b_filter)
        ]
        exact = [r for r in causal if r["market_regime"] == regime]
        if len(exact) >= int(n_min) or fam == "UNKNOWN":
            return _agg(exact, "exact")
        family_rows = [r for r in causal if r["regime_family"] == fam]
        return _agg(family_rows, "regime_family") if family_rows else _agg(exact, "exact")

    def brain_reliability(
        self, pattern_key: str, market_regime: str, as_of_ts: float,
    ) -> dict[str, dict[str, Any]]:
        """Per-brain (v1/v2/b3) strictly chronological reliability for (pattern × regime)."""
        return {
            b: self.cell_stats(pattern_key, market_regime, as_of_ts, brain_id=b, n_min=1)
            for b in ("v1", "v2", "b3")
        }

    def evaluate_selective(
        self,
        signal: dict[str, Any],
        as_of_ts: float,
        *,
        mode: str = "PAPER",
        n_min: int | None = None,
        fee_mult_k: float | None = None,
        min_win_rate: float | None = None,
        round_trip_fee_pct: float | None = None,
    ) -> dict[str, Any]:
        """Bridge decision: PAPER -> OBSERVE_ONLY (never blocks); LIVE -> strict selective filter.

        Explicit action set: {"OPEN", "SKIP", "VETO", "OBSERVE_ONLY", "INSUFFICIENT_EVIDENCE"}.
        """
        from .db import ROUND_TRIP_FEE_PCT
        from .mode_gates import regime_family
        norm_mode = str(mode or "PAPER").upper()
        n_req = int(n_min if n_min is not None else (self.db.get_setting("b4_live_min_cell_n", 30) or 30))
        k_val = float(fee_mult_k if fee_mult_k is not None else (self.db.get_setting("b4_live_fee_mult_k", 4.0) or 4.0))
        wr_req = float(min_win_rate if min_win_rate is not None else (self.db.get_setting("b4_live_min_win_rate", 0.55) or 0.55))
        fee_rt = float(ROUND_TRIP_FEE_PCT if round_trip_fee_pct is None else round_trip_fee_pct)
        hurdle = k_val * fee_rt

        pkey = str(signal.get("pattern_key") or "UNKNOWN")
        regime = str(signal.get("market_regime") or "UNKNOWN").strip().upper() or "UNKNOWN"
        fam = regime_family(regime)
        cell = self.cell_stats(pkey, regime, as_of_ts, n_min=n_req)
        rel = self.brain_reliability(pkey, regime, as_of_ts)
        exp_net = cell["net_return_mean"]

        # Determine what strict LIVE policy decides
        if fam == "UNKNOWN":
            would_action, reason = "SKIP", f"uncertain market_regime={regime}"
        elif cell["n"] < n_req or exp_net is None or cell["win_rate"] is None:
            would_action = "INSUFFICIENT_EVIDENCE"
            reason = f"cell n={cell['n']} < n_min={n_req} ({cell['level']})"
        elif exp_net <= hurdle:
            would_action = "VETO"
            reason = f"expected_net_return_after_fees_pct {exp_net:.4f}% <= hurdle {hurdle:.4f}% (k={k_val}×{fee_rt:.3f}%)"
        elif cell["win_rate"] < wr_req:
            would_action = "VETO"
            reason = f"win_rate {cell['win_rate']:.4f} < min_win_rate {wr_req:.2f}"
        else:
            would_action = "OPEN"
            reason = f"edge verified: n={cell['n']}, WR={cell['win_rate']:.3f}, net={exp_net:.4f}% > {hurdle:.4f}%"

        action = "OBSERVE_ONLY" if norm_mode == "PAPER" else would_action
        return {
            "action": action,
            "would_action_live": would_action,
            "mode": norm_mode,
            "reason": reason,
            "expected_net_return_after_fees_pct": exp_net,
            "round_trip_fee_pct": fee_rt,
            "fee_mult_k": k_val,
            "fee_hurdle_pct": round(hurdle, 6),
            "cell": cell,
            "brain_reliability": rel,
        }

    def record_price_tick(self, venue: str, symbol: str, price: float, ts: float) -> None:
        """ثبت تیک قیمتی Hyperliquid یا Bitunix در بافر حلقوی Lead-Lag."""
        v = str(venue or "").strip().lower()
        sym = str(symbol or "").strip().upper()
        px = _f(price)
        t = _f(ts)
        if v not in ("hyperliquid", "bitunix") or not sym or px is None or px <= 0 or t is None:
            return
        buf = self._price_ring.setdefault((v, sym), collections.deque(maxlen=600))
        buf.append((float(t), float(px)))
        cutoff = float(t) - self._lag_window_sec
        while buf and buf[0][0] < cutoff:
            buf.popleft()

    @staticmethod
    def _sample_price(ticks: list[tuple[float, float]], target_ts: float) -> float | None:
        """آخرین قیمت معتبر تا لحظهٔ target_ts (بدون نگاه به آینده)."""
        val = None
        for t, px in ticks:
            if t <= target_ts:
                val = px
            else:
                break
        return val

    def compute_lead_lag(
        self, symbol: str, max_lag_sec: float = 5.0, step_sec: float = 0.5,
    ) -> dict[str, Any]:
        """محاسبهٔ تاخیر زمانی (Lag) و همبستگی بازده Bitunix نسبت به Hyperliquid.

        best_lag_sec > 0 یعنی Hyperliquid زودتر حرکت می‌کند و Bitunix با تاخیر پیروی می‌کند.
        """
        sym = str(symbol or "").strip().upper()
        hl_ticks = list(self._price_ring.get(("hyperliquid", sym)) or ())
        bx_ticks = list(self._price_ring.get(("bitunix", sym)) or ())
        if len(hl_ticks) < 4 or len(bx_ticks) < 4:
            return {
                "symbol": sym, "best_lag_sec": 0.0, "correlation": 0.0,
                "n_samples": 0, "status": "INSUFFICIENT_DATA",
            }
        step = max(0.1, float(step_sec))
        start_ts = max(hl_ticks[0][0], bx_ticks[0][0])
        end_ts = min(hl_ticks[-1][0], bx_ticks[-1][0])
        if end_ts - start_ts < max(2.0, step * 4):
            return {
                "symbol": sym, "best_lag_sec": 0.0, "correlation": 0.0,
                "n_samples": 0, "status": "NO_OVERLAP",
            }
        grid: list[float] = []
        cur = start_ts
        while cur <= end_ts + 1e-9:
            grid.append(cur)
            cur += step
        hl_series = [self._sample_price(hl_ticks, t) for t in grid]
        bx_series = [self._sample_price(bx_ticks, t) for t in grid]
        hl_ret: list[float] = []
        bx_ret: list[float] = []
        for i in range(1, len(grid)):
            p0, p1 = hl_series[i - 1], hl_series[i]
            q0, q1 = bx_series[i - 1], bx_series[i]
            if p0 and p1 and q0 and q1 and p0 > 0 and q0 > 0:
                hl_ret.append((p1 / p0) - 1.0)
                bx_ret.append((q1 / q0) - 1.0)
            else:
                hl_ret.append(0.0)
                bx_ret.append(0.0)

        max_shift = max(1, min(int(round(max_lag_sec / step)), len(hl_ret) - 3))
        best_corr = 0.0
        best_lag = 0.0
        best_n = 0
        for shift in range(-max_shift, max_shift + 1):
            if shift >= 0:
                xs = hl_ret[: len(hl_ret) - shift]
                ys = bx_ret[shift:]
            else:
                xs = hl_ret[-shift:]
                ys = bx_ret[: len(bx_ret) + shift]
            n = len(xs)
            if n < 3:
                continue
            mx = sum(xs) / n
            my = sum(ys) / n
            vx = sum((x - mx) ** 2 for x in xs)
            vy = sum((y - my) ** 2 for y in ys)
            if vx <= 1e-18 or vy <= 1e-18:
                continue
            cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
            corr = cov / math.sqrt(vx * vy)
            if abs(corr) > abs(best_corr):
                best_corr = corr
                best_lag = shift * step
                best_n = n

        result = {
            "symbol": sym,
            "best_lag_sec": round(best_lag, 3),
            "correlation": round(best_corr, 4),
            "n_samples": best_n,
            "leader": "hyperliquid" if best_lag > 0 and best_corr > 0.2 else (
                "bitunix" if best_lag < 0 and best_corr > 0.2 else "SYNC_OR_WEAK"
            ),
            "status": "OK" if best_n >= 3 else "INSUFFICIENT_VARIANCE",
        }
        self._lead_lag_cache[sym] = result
        return result

    def lead_lag_snapshot(self) -> dict[str, dict[str, Any]]:
        return dict(self._lead_lag_cache)

    def _settings(self) -> dict[str, Any]:
        return self.db.get_settings(B4_SETTING_KEYS, B4_SETTING_DEFAULTS)

    def evaluate(
        self,
        symbol: str,
        side: str,
        probability: float | None,
        brain_id: str,
        pattern_key: str,
        ts: float,
        recent: list[dict[str, Any]],
        is_live: bool = False,
    ) -> dict[str, Any]:
        """سیگنال فعلی + سیگنال‌های اخیر (همهٔ مغزها) → تصمیم شفاف.

        خروجی:
        {
          "action": "OPEN" | "VETO",
          "brain_ids": [...],            # همهٔ مغزهای مؤثر (هم‌جهتِ معتبر)
          "is_multi_brain": bool,
          "agreement_type": "multi_same" | "single" | "conflict" | "weak" | "stale",
          "confidence": float,
          "reason": str,                 # انسان‌خوان — همیشه پر
          "members": [{"brain_id", "side", "probability", "pattern_key", "ts"}],
        }
        """
        st = self._settings()
        sym = str(symbol or "").upper()
        sd = str(side or "").upper()
        brain = str(brain_id or "v1")
        window = float(st.get("b4_max_age_sec", 90.0) or 90.0)
        min_brains = max(1, int(st.get("b4_min_brains_agree", 2) or 2))
        conflict_veto = bool(int(st.get("b4_conflict_veto", 1) or 0))
        single_ok = bool(int(st.get("b4_single_brain_allowed", 1) or 0))
        min_conf = float(st.get("b4_min_confidence", 0.5) or 0.5)
        bonus = float(st.get("b4_agreement_bonus", 1.15) or 1.15)
        enabled = bool(int(st.get("b4_enabled", 1) or 0))

        # probability ورودی، اطمینان جهتیِ سیگنال است (برای SHORT قبلاً 1 - prob_up شده).
        current_prob = _f(probability, 0.0) or 0.0
        members_same: list[dict[str, Any]] = [{
            "brain_id": brain, "side": sd,
            "probability": current_prob, "pattern_key": str(pattern_key or ""), "ts": float(ts or 0.0),
        }]
        members_opposite: list[dict[str, Any]] = []

        for row in recent or []:
            try:
                row_sym = str(row.get("symbol") or "").upper()
                if row_sym != sym:
                    continue
                row_ts = float(row.get("ts") or row.get("created_ts") or 0.0)
                if float(ts or 0.0) and row_ts and abs(float(ts) - row_ts) > window:
                    continue
                row_side = str(row.get("side") or "").upper()
                row_brain = str(row.get("brain_id") or "v1")
                item = {
                    "brain_id": row_brain, "side": row_side,
                    "probability": _f(row.get("probability"), 0.0) or 0.0,
                    "pattern_key": str(row.get("pattern_key") or ""), "ts": row_ts,
                }
                if row_side == sd:
                    if all(m.get("brain_id") != row_brain or m.get("pattern_key") != item["pattern_key"]
                           for m in members_same):
                        members_same.append(item)
                elif row_side in ("LONG", "SHORT"):
                    members_opposite.append(item)
            except Exception:
                continue

        distinct_same = {str(m.get("brain_id")) for m in members_same}
        distinct_opp = {str(m.get("brain_id")) for m in members_opposite}

        def _decision(action: str, agreement: str, conf: float, brains: list[str],
                      multi: bool, reason: str) -> dict[str, Any]:
            return {
                "action": action,
                "brain_ids": brains,
                "is_multi_brain": bool(multi),
                "agreement_type": agreement,
                "confidence": round(max(0.0, min(1.0, conf)), 4),
                "reason": reason,
                "members": members_same + members_opposite,
                "rules": {k: st.get(k) for k in B4_SETTING_KEYS},
            }

        if not enabled:
            return _decision("OPEN", "single", current_prob, [brain], False,
                             "b4 disabled: passthrough single-brain signal")

        # یادگیری آزاد در فاز Paper (پیش‌فرض روشن): تعارض/تک‌مغز/ضعف وتو نمی‌شود
        # تا هر دو حالت ثبت و امتیازدهی شوند؛ در LIVE فیلترهای سخت برقرار می‌مانند.
        free_learning = bool(int(self.db.get_setting("b4_paper_free_learning", 1) or 0)) and not is_live

        # کهنگی
        if float(ts or 0.0) and abs(self._now() - float(ts)) > window * 2:
            if not free_learning:
                return _decision("VETO", "stale", current_prob, [brain], False,
                                 f"stale signal: older than {2 * window:.0f}s window")
            return _decision("OPEN", "stale_recorded", current_prob, [brain], False,
                             f"paper free-learning: stale signal recorded (> {2 * window:.0f}s)")

        # تعارض جدی (m["probability"] نیز اطمینان جهتیِ همان مغز مخالف است)
        if distinct_opp:
            strong_opp = [m for m in members_opposite if (m.get("probability") or 0.0) >= min_conf]
            if strong_opp and conflict_veto and not free_learning:
                return _decision(
                    "VETO", "conflict", current_prob, sorted(distinct_same), len(distinct_same) > 1,
                    "conflict veto: opposite brains " + ",".join(sorted({m['brain_id'] for m in strong_opp}))
                    + " within window",
                )
            if strong_opp and free_learning:
                return _decision(
                    "OPEN", "conflict_recorded", current_prob,
                    sorted(distinct_same), len(distinct_same) > 1,
                    "paper free-learning: conflict recorded & scored (not vetoed); opposite="
                    + ",".join(sorted({m['brain_id'] for m in strong_opp})),
                )
            if strong_opp:
                current_prob *= 0.5
                reason = "conflict penalty ×0.5: opposite evidence present"
            else:
                reason = "weak opposite evidence ignored"
        else:
            reason = "no opposing brain in window"

        # موافقت چندمغز
        if len(distinct_same) >= min_brains:
            conf = min(0.95, current_prob * bonus)
            return _decision("OPEN", "multi_same", conf, sorted(distinct_same), True,
                             f"multi-brain agreement ({len(distinct_same)} brains: "
                             + ",".join(sorted(distinct_same)) + f") bonus×{bonus}")

        # تک‌مغز
        if not single_ok and not free_learning:
            return _decision("VETO", "single_blocked", current_prob, [brain], False,
                             "single-brain signal blocked by b4_single_brain_allowed=0")
        if current_prob < min_conf and not free_learning:
            return _decision("VETO", "weak", current_prob, [brain], False,
                             f"weak confidence {current_prob:.2f} < b4_min_confidence {min_conf}")
        if current_prob < min_conf and free_learning:
            return _decision("OPEN", "weak_recorded", current_prob, [brain], False,
                             f"paper free-learning: weak confidence {current_prob:.2f} recorded")
        return _decision("OPEN", "single", current_prob, [brain], False,
                         reason + "; single-brain pass")

    # ==== Path B — فرادهنده: یادگیری از نتایج V1/V2 روی بیت‌یونیکس + توصیه به مغز ۳ ====

    def build_recommendations(
        self,
        min_n: int = 8,
        min_edge_pct: float = 10.0,
    ) -> list[dict[str, Any]]:
        """تحلیل معاملات بستهٔ کیف ENS (ارزیابی V1/V2 روی Bitunix) ← توصیهٔ نسخه‌دار.

        رابطه‌محور: گروه = (خانوادهٔ الگو × شرایط بازار) — نه نمرهٔ ثابت هر مغز.
        فقط گروه‌هایی با n ≥ min_n و لبهٔ معنادار توصیه می‌شوند؛ همه‌چیز با شواهد ثبت.
        """
        trades = self.db.bx_get_all_trades(status="CLOSED", wallet_id="ENS")
        groups: dict[tuple[str, str], dict[str, Any]] = {}
        for t in trades:
            if t.get("outcome") not in ("WIN", "LOSS"):
                continue
            # خروج‌های دفاعی (مثل نهنگ) نباید به‌عنوان شکست استراتژی شمرده شوند
            if normalize_exit_reason(t.get("exit_reason")) in DEFENSIVE_EXIT_REASONS:
                continue
            family = str(t.get("pattern_key") or "UNKNOWN").split("_")[0]
            try:
                crit = json.loads(t.get("criteria_json") or "{}")
            except (TypeError, ValueError):
                crit = {}
            regime = str(crit.get("market_regime") or "UNKNOWN")
            key = (family, regime)
            g = groups.setdefault(key, {"n": 0, "wins": 0, "net": 0.0})
            g["n"] += 1
            g["wins"] += 1 if t.get("outcome") == "WIN" else 0
            g["net"] += float(t.get("net_pnl") or 0.0)

        made: list[dict[str, Any]] = []
        for (family, regime), g in groups.items():
            if int(g["n"]) < int(min_n):
                continue
            win_rate = g["wins"] / g["n"] * 100.0
            edge = win_rate - 50.0
            if abs(edge) < float(min_edge_pct):
                continue
            direction = "BOOST" if edge > 0 else "SUPPRESS"
            rec = {
                "rec_uid": f"b4-{family}-{regime}-{direction}-{int(self.db.b4_next_rec_seq())}",
                "created_ts": time.time(),
                "applies_from_seq": int(self.db.b3_signal_count()),
                "model_version": "b4-meta-v1",
                "weight_version": int(self.db.b3_weight_version()),
                "direction": direction,
                "target_pattern": family, "side": "*", "condition": regime,
                "evidence_json": json.dumps({
                    "family": family, "regime": regime, "n": g["n"],
                    "wins": g["wins"], "win_rate_pct": round(win_rate, 2),
                    "net_pnl": round(g["net"], 4), "edge_pct": round(edge, 2),
                }, ensure_ascii=False),
                "sample_n": int(g["n"]),
                "status": "active",
            }
            rid = self.db.b4_insert_recommendation(rec)
            rec["id"] = rid
            made.append(rec)
        return made

    def observe_b3_signal(
        self,
        signal_row: dict[str, Any],
        hl_snapshot: dict[str, Any] | None,
        hl_snapshot_status: str,
        b1b2_refs: list[dict[str, Any]] | None = None,
    ) -> int | None:
        """مشاهدهٔ immutable سیگنالِ مستقل مغز ۳ + اسنپ‌شات هایپرلیکوئیدِ همان لحظه.

        قانون سخت‌گیرانهٔ زمان: اسنپ‌شات باید متعلق به همان لحظه (یا نزدیک‌ترین معتبرِ
        گذشته) باشد؛ اگر نیست status='MISSING' صادقانه ثبت می‌شود — هرگز قیمتِ بعدی
        جایگزین نمی‌شود (ضد نگاه به آینده).
        """
        return self.db.b4_insert_observation({
            "b3_signal_id": int(signal_row.get("id") or 0),
            "b3_signal_uid": str(signal_row.get("signal_uid") or ""),
            "ts": float(signal_row.get("ts_generated") or 0.0),
            "hl_snapshot_json": json.dumps(hl_snapshot or {}, ensure_ascii=False, default=str),
            "hl_snapshot_status": str(hl_snapshot_status or "MISSING"),
            "b1b2_refs_json": json.dumps(b1b2_refs or [], ensure_ascii=False, default=str),
            "b3_decision_version": str(signal_row.get("decision_version") or ""),
            "b3_weight_version": int(signal_row.get("weight_version") or 0),
        })
