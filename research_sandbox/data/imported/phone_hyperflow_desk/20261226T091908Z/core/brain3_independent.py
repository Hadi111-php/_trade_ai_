"""Brain 3 — مغز مستقل بیت‌یونیکس (تصحیح معماری ۲۰۲۶-۱۸-۱۲).

این مغز **مستقل** است: الگوهای خودش را روی جریان دادهٔ عمومی بیت‌یونیکس کشف می‌کند،
سیگنال مجازی خودش را می‌سازد، معاملهٔ مجازی خودش را در کیف B3 مدیریت می‌کند، و
**فقط از نتایج نهاییِ معاملات خودش** وزن‌های الگوهای خودش را اصلاح می‌کند (Path A).

مسیرهای یادگیری — جدایی سخت (مالکیت صریح):
* Path A (اینجا): دادهٔ Bitunix ← کشف الگو ← سیگنالِ خودم ← معاملهٔ مجازیِ خودم ←
  نتیجه ← اصلاح وزنِ خودم. مغز ۴ فقط **مشاهده** می‌کند و توصیه می‌فرستد؛ هرگز
  وزن‌های مغز ۳ را مستقیماً تغییر نمی‌دهد.
* Path B (جدا): سیگنال‌های V1/V2 ← ارزیابی روی بیت‌یونیکس (کیف ENS) ← مغز ۴ تحلیل ←
  توصیه به مغز ۳. این سیگنال‌ها **هرگز** با سیگنال‌های خودم قاطی نمی‌شوند.

ضد نگاه به آینده: هر سیگنال ts_generated دارد؛ توصیه‌های مغز ۴ فقط روی سیگنال‌هایی
با توالی ≥ applies_from_seq اثر می‌کنند (هرگز برگشتی). هر تغییر وزن با شناسهٔ دقیقِ
همان معامله (attribution) ثبت می‌شود — یک معامله، حداکثر یک به‌روزرسانی وزن.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from typing import Any, Callable

from .bx_portfolio import DEFENSIVE_EXIT_REASONS, normalize_exit_reason

B3_PATTERN_SCHEMA_VERSION = "1.0"
B3_DECISION_MODEL = "b3-independent-v1"

# الگوهای شفافِ بومیِ بیت‌یونیکس (آشکارسازهای ساده و مستند — نه مدل آماری)
B3_PATTERNS: dict[str, dict[str, Any]] = {
    # جهش مومنتوم کوتاه‌مدت با اسپرد سالم
    "BX_MOMENTUM_BURST": {"lookback": 10, "threshold_pct": 0.12, "max_spread_pct": 0.15},
    # کشش بیش‌ازحد از میانگین پنجره → بازگشت
    "BX_STRETCH_REVERT": {"lookback": 30, "threshold_pct": 0.25},
    # فشردگی نوسان + شکست از سقف/کف پنجره
    "BX_BREAKOUT_COMPRESSION": {"lookback": 20, "compress_pct": 0.08, "break_bps": 2.0},
}
DEFAULT_WEIGHT = 1.0
WEIGHT_MIN, WEIGHT_MAX = 0.3, 2.0
STEP_PCT = 0.05            # حداکثر گام اصلاح وزن (٪) — Phase 12: ملایم‌تر تا روی نویز ۲-۳ معامله‌ای بیش‌واکنش ندهد
MIN_SAMPLES = 3            # پیش از این تعداد معامله، وزن تغییر نمی‌کند
COOLDOWN_SEC = 60.0        # هر الگو/نماد: حداکثر یک سیگنال در هر دقیقه


def _f(value: Any, default: float | None = None) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return out if out == out and out not in (float("inf"), float("-inf")) else default


class Brain3Independent:
    """مغز مستقل بیت‌یونیکس: کشف الگو ← سیگنالِ خودم ← کیف B3 ← یادگیریِ خودم."""

    def __init__(
        self,
        db: Any,
        portfolio: Any,
        now_fn: Callable[[], float] = time.time,
        patterns: tuple[str, ...] | None = None,
        cooldown_sec: float | None = None,
    ) -> None:
        self.db = db
        self.bx = portfolio
        self._now = now_fn
        # ضرب‌آهنگ آتش: پیش‌فرض = COOLDOWN_SEC (زنده بدون تغییر)؛ بازپخش می‌تواند
        # کفِ بزرگ‌تر بدهد (کندل ۱ دقیقه‌ای نرخ آتش ۵۰-۱۰۰× زنده می‌دهد — مستندسازی‌شده)
        self._cooldown = float(cooldown_sec) if cooldown_sec is not None else COOLDOWN_SEC
        # فقط برای تست/آزمایش: زیرمجموعه‌ای از الگوها؛ پیش‌فرض = همه
        self._patterns = (
            {k: v for k, v in B3_PATTERNS.items() if k in patterns}
            if patterns else dict(B3_PATTERNS)
        )
        self._windows: dict[str, deque] = {}
        self._last_fire: dict[tuple[str, str], float] = {}
        self._seq = 0
        self._learn_lock = threading.Lock()
        self._learned_trade_ids: set[int] = set()
        # مغز ۴ فقط مشاهده می‌کند (callback ثبت‌شده توسط runtime)
        self.on_signal_emitted: Callable[[dict[str, Any]], None] | None = None
        # توصیه‌های فعال مغز ۴ (فقط روی سیگنال‌های آینده)
        self._recommendations: list[dict[str, Any]] = []
        self._init_weights()

    def _init_weights(self) -> None:
        for pattern_id, spec in self._patterns.items():
            self.db.b3_ensure_pattern_weight(
                pattern_id, schema_version=B3_PATTERN_SCHEMA_VERSION,
                default_weight=DEFAULT_WEIGHT,
            )

    def weight_version(self) -> int:
        return int(self.db.b3_weight_version())

    def decision_version(self) -> str:
        return f"{B3_DECISION_MODEL}:{B3_PATTERN_SCHEMA_VERSION}"

    # ==== توصیه‌های مغز ۴ (فقط آینده — بدون اثر برگشتی) ====

    def add_recommendation(self, rec: dict[str, Any]) -> None:
        """توصیهٔ نسخه‌دار مغز ۴ — فقط سیگنال‌های با seq ≥ applies_from_seq مصرفش می‌کنند."""
        self._recommendations.append(dict(rec))

    def _matching_recommendation(
        self, pattern_id: str, side: str, condition: str | None = None,
    ) -> dict[str, Any] | None:
        best = None
        pattern_family = str(pattern_id or "").split("_")[0]
        cond_key = str(condition or "").strip().upper() if condition else ""
        for rec in self._recommendations:
            if str(rec.get("status") or "active") != "active":
                continue
            if int(rec.get("applies_from_seq") or 0) > self._seq:
                continue  # هنوز فعال نشده — اثر برگشتی ممنوع
            target = str(rec.get("target_pattern") or "*").strip()
            # تطابق دقیق، wildcard، یا هم‌خانواده (مثلاً BX → BX_MOMENTUM_BURST)
            # اما خانوادهٔ متفاوت (مثلاً PX روی BX_*) هرگز تطابق نمی‌یابد.
            if target not in ("*", pattern_id, pattern_family):
                continue
            rec_side = str(rec.get("side") or "*")
            if rec_side not in ("*", side):
                continue
            rec_cond = str(rec.get("condition") or "*").strip().upper()
            if cond_key and rec_cond not in ("*", "", "UNKNOWN") and rec_cond != cond_key:
                continue
            if best is None or int(rec.get("id") or 0) > int(best.get("id") or 0):
                best = rec
        return best

    # ==== جریان دادهٔ بیت‌یونیکس ← کشف الگو ====

    def on_bitunix_tick(
        self,
        symbol: str,
        price: float,
        ts: float,
        mark_price: float | None = None,
        spread_pct: float | None = None,
        source: str = "bitunix_public_rest",
        quality: str = "OK",
    ) -> list[dict[str, Any]]:
        """هر مظنه: پنجره را نگه می‌دارد؛ الگوها اگر آتش بزنند سیگنالِ خودم ساخته می‌شود."""
        sym = str(symbol or "").upper()
        px = _f(price)
        if not sym or px is None or px <= 0 or quality != "OK":
            return []
        window = self._windows.setdefault(sym, deque(maxlen=120))
        window.append({"ts": float(ts or 0.0), "price": px, "spread_pct": _f(spread_pct)})
        emitted: list[dict[str, Any]] = []
        for pattern_id, spec in self._patterns.items():
            signal = self._evaluate_pattern(sym, pattern_id, spec, px, float(ts or 0.0),
                                            _f(spread_pct), source)
            if signal:
                emitted.append(signal)
        return emitted

    def _evaluate_pattern(
        self, sym: str, pattern_id: str, spec: dict[str, Any],
        price: float, ts: float, spread_pct: float | None, source: str,
    ) -> dict[str, Any] | None:
        window = self._windows.get(sym)
        if window is None:
            return None
        lookback = int(spec.get("lookback", 10))
        if len(window) < lookback + 2:
            return None
        cooldown_key = (sym, pattern_id)
        if ts - float(self._last_fire.get(cooldown_key, 0.0)) < self._cooldown:
            return None

        side = ""
        score = 0.0
        condition: dict[str, Any] = {"spread_pct": spread_pct, "window_n": len(window)}

        if pattern_id == "BX_MOMENTUM_BURST":
            if spread_pct is not None and spread_pct > float(spec.get("max_spread_pct", 0.15)):
                return None
            ref = window[-1 - lookback]["price"]
            ret_pct = (price / ref - 1.0) * 100.0 if ref else 0.0
            thr = float(spec.get("threshold_pct", 0.12))
            if abs(ret_pct) < thr:
                return None
            side = "LONG" if ret_pct > 0 else "SHORT"
            score = abs(ret_pct) / thr
            condition["ret_pct"] = round(ret_pct, 4)

        elif pattern_id == "BX_STRETCH_REVERT":
            prices = [w["price"] for w in list(window)[-lookback:]]
            mean = sum(prices) / len(prices)
            dev_pct = (price / mean - 1.0) * 100.0 if mean else 0.0
            thr = float(spec.get("threshold_pct", 0.25))
            if abs(dev_pct) < thr:
                return None
            side = "SHORT" if dev_pct > 0 else "LONG"  # بازگشت به میانگین
            score = abs(dev_pct) / thr
            condition["dev_pct"] = round(dev_pct, 4)

        elif pattern_id == "BX_BREAKOUT_COMPRESSION":
            # پنجرهٔ قبل از تیک فعلی — تیک فعلی در on_bitunix_tick قبلاً append شده است
            prices = [w["price"] for w in list(window)[-1 - lookback:-1]]
            hi, lo = max(prices), min(prices)
            range_pct = (hi - lo) / lo * 100.0 if lo else 99.0
            if range_pct > float(spec.get("compress_pct", 0.08)):
                return None
            break_px = float(spec.get("break_bps", 2.0)) / 10_000.0
            if price > hi * (1.0 + break_px):
                side, score = "LONG", 1.2
            elif price < lo * (1.0 - break_px):
                side, score = "SHORT", 1.2
            else:
                return None
            condition["range_pct"] = round(range_pct, 4)
            # محدودهٔ قبل از شکست — برای خروج «شکستِ ناموفق» (بازگشت قیمت داخل محدوده)
            condition["range_hi"] = round(hi, 6)
            condition["range_lo"] = round(lo, 6)
        else:
            return None

        # توصیهٔ مغز ۴ (فقط آینده، اثر روی effective_weight بدون دست‌زدن به وزنِ ذخیره در DB)
        rec = self._matching_recommendation(pattern_id, side)
        weight = self._pattern_weight(pattern_id)
        rec_mult = 1.0
        if rec is not None:
            direction = str(rec.get("direction") or "BOOST").upper()
            rec_mult = 1.15 if direction == "BOOST" else 0.85
        effective_weight = max(WEIGHT_MIN, min(WEIGHT_MAX, weight * rec_mult))
        # امتیاز × وزن مؤثر باید از ۱ بگذرد (سرکوب/تقویت واقعی بدون نقض مالکیت Path A)
        if score * effective_weight < 1.0:
            return None

        self._last_fire[cooldown_key] = ts
        self._seq += 1
        confidence = min(0.95, 0.55 + 0.1 * score)
        if rec is not None:
            confidence = confidence * rec_mult
        confidence = max(0.0, min(0.99, confidence))
        condition["effective_weight"] = round(effective_weight, 4)
        if rec is not None:
            condition["b4_recommendation_direction"] = str(rec.get("direction") or "BOOST").upper()

        signal_row = {
            "signal_uid": f"b3-{self._seq}-{pattern_id}-{sym}-{int(ts)}",
            "pattern_id": pattern_id,
            "pattern_schema_version": B3_PATTERN_SCHEMA_VERSION,
            "symbol": sym, "side": side,
            "price": price, "score": round(score, 4), "weight": round(weight, 4),
            "ts_generated": ts, "ts_received": self._now(),
            "conditions_json": json.dumps(condition, ensure_ascii=False, default=str),
            "decision_version": self.decision_version(),
            "weight_version": self.weight_version(),
            "recommendation_id": (int(rec["id"]) if rec and rec.get("id") is not None else None),
            "confidence": round(confidence, 4),
            "source": source, "origin": "b3_own",
        }
        tid = self.db.b3_insert_signal(signal_row)
        signal_row["id"] = tid

        # Phase 10: configurable skip-list so weak B3 patterns stop draining the virtual wallet
        # while still recording immutable signals for Brain 4 observation.
        disabled_raw = str(self.db.get_setting("b3_disabled_patterns", "") or "")
        disabled_set = {p.strip().upper() for p in disabled_raw.split(",") if p.strip()}
        if str(pattern_id).upper() not in disabled_set:
            # معاملهٔ مجازیِ خودم در کیف B3 (فقط سیگنال‌های خودم — هرگز V1/V2)
            trade_id = self.bx.open_from_b3_signal(signal_row)
            if trade_id is not None:
                self.db.b3_attach_trade(tid, trade_id)

        # مغز ۴ فقط مشاهده می‌کند (immutable)
        if self.on_signal_emitted is not None:
            try:
                self.on_signal_emitted(signal_row)
            except Exception:
                pass
        return signal_row

    # ==== یادگیری مستقل (Path A) — فقط از نتایج نهاییِ معاملاتِ خودم ====

    def _pattern_weight(self, pattern_id: str) -> float:
        row = self.db.b3_get_pattern_weight(pattern_id)
        return float(row.get("weight") or DEFAULT_WEIGHT) if row else DEFAULT_WEIGHT

    def learn_from_trade(self, trade: dict[str, Any]) -> dict[str, Any] | None:
        """یک معاملهٔ بستهٔ کیف B3 → حداکثر یک اصلاح وزن (attribution کامل)."""
        if str(trade.get("wallet_id") or "").upper() != "B3":
            return None  # مالکیت سخت: نتایج ENS هرگز وزن مغز ۳ را عوض نمی‌کنند
        pattern_id = str(trade.get("pattern_key") or "")
        if pattern_id not in B3_PATTERNS:
            return None
        outcome = str(trade.get("outcome") or "")
        if outcome not in ("WIN", "LOSS"):
            return None
        # خروج‌های دفاعی (مثل نهنگ) نباید به‌عنوان شکست استراتژی در یادگیری شمرده شوند
        if normalize_exit_reason(trade.get("exit_reason")) in DEFENSIVE_EXIT_REASONS:
            return None
        tid = int(trade.get("id") or 0)
        with self._learn_lock:
            # Phase 11: idempotency guard — one closed B3 trade_id may update weight at most once.
            if tid > 0:
                if tid in self._learned_trade_ids:
                    return None
                has_fn = getattr(self.db, "b3_has_weight_log_for_trade", None)
                if callable(has_fn) and has_fn(tid):
                    self._learned_trade_ids.add(tid)
                    return None
            row = self.db.b3_get_pattern_weight(pattern_id) or {}
            n = int(row.get("n_trades") or 0)
            weight = float(row.get("weight") or DEFAULT_WEIGHT)
            old_weight = weight
            new_weight = weight
            if n + 1 >= MIN_SAMPLES:
                step = STEP_PCT if outcome == "WIN" else -STEP_PCT
                new_weight = max(WEIGHT_MIN, min(WEIGHT_MAX, weight * (1.0 + step)))
            self.db.b3_update_pattern_weight(pattern_id, {
                "weight": round(new_weight, 6),
                "n_trades": n + 1,
                "n_wins": int(row.get("n_wins") or 0) + (1 if outcome == "WIN" else 0),
                "net_pnl": float(row.get("net_pnl") or 0.0) + float(trade.get("net_pnl") or 0.0),
                "schema_version": B3_PATTERN_SCHEMA_VERSION,
            })
            if abs(new_weight - old_weight) > 1e-9:
                self.db.b3_log_weight_change({
                    "ts": self._now(), "pattern_id": pattern_id,
                    "old_value": round(old_weight, 6), "new_value": round(new_weight, 6),
                    "reason": f"own-trade outcome={outcome} n={n + 1} step={STEP_PCT}",
                    "trade_id": tid,
                    "sample_n": n + 1, "source": "b3_own_outcomes",
                })
            if tid > 0:
                self._learned_trade_ids.add(tid)
            return {"pattern_id": pattern_id, "old": old_weight, "new": new_weight}
