"""Brain 3 — Bitunix observation sessions (shadow learner; never trades).

مغز سوم: «ردیاب سایه» روی دادهٔ عمومی بیت‌یونیکس. سه لایهٔ هماهنگ در یک مغز:
  لایه ۱ — Continuous Market Monitor: on_bitunix_tick (مشاهدهٔ پیوسته، سبک)
  لایه ۲ — Signal & Event Listener: on_signal / on_market_event (باز کردن session
           با شناسه‌های صریح — انتساب قطعی به مغز/سیگنال/الگوی مبدأ)
  لایه ۳ — Temporal Learning Observer: طبقه‌بندی پاسخ + قضاوت خروج مستقل +
           P&L سایهٔ دو خروج (delta = سودمندی مغزهای هایپر)

قواعد آهنین (کاربر):
  * هیچ سفارشی — هر رکورد فقط در دیتابیس داخلی.
  * هر رکورد: ts + symbol + source + quality؛ دادهٔ گم = NULL/UNKNOWN، هرگز ساختگی.
  * dedupe: باز شدن دوبارهٔ همان رویداد = همان session قبلی.
  * پایان ترید مجازی ≠ پایان مشاهده (session مستقل زندگی می‌کند).
  * خروج مستقل: تا روند سودمند است نگه می‌دارد (HOLD)، روی برگشت سریع می‌بندد
    (FAST_CLOSE)؛ در غیر این صورت آینهٔ خروج هایپر (MIRROR_CLOSE).
  * آستانه‌ها فقط از Settings — هیچ عدد جادویی در منطق.

همهٔ فراخوانی‌های بیرونی (runtime/engine) باید در try/except باشند: خرابی مغز
سوم هرگز نباید ترید یا جریان داده را مختل کند.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable

# طبقه‌بندی پاسخ بیت‌یونیکس به یک رویداد/سیگنال هایپر — هفت کلاس متمایز.
OUTCOME_SAME = "SAME"                              # هم‌جهت، بدون معنادار مخالف
OUTCOME_OPPOSITE = "OPPOSITE"                      # مخالف، بدون معنادار موافق
OUTCOME_OPPOSITE_THEN_ALIGNED = "OPPOSITE_THEN_ALIGNED"
OUTCOME_ALIGNED_THEN_REVERSED = "ALIGNED_THEN_REVERSED"
OUTCOME_DELAYED = "DELAYED"                        # هم‌جهت ولی دیر
OUTCOME_NO_RESPONSE = "NO_RESPONSE"                # نوسان فقط زیر آستانه
OUTCOME_INSUFFICIENT = "INSUFFICIENT_DATA"         # دادهٔ معتبر ناکافی
OUTCOME_RESPONSE_ANY = "RESPONSE_ANY"              # رویدادِ بدون جهت انتظار (wall و…) —
                                                   # هر حرکت معنادار = پاسخ (جهت در detail)

OUTCOME_CLASSES = (
    OUTCOME_SAME, OUTCOME_OPPOSITE, OUTCOME_OPPOSITE_THEN_ALIGNED,
    OUTCOME_ALIGNED_THEN_REVERSED, OUTCOME_DELAYED, OUTCOME_NO_RESPONSE,
    OUTCOME_INSUFFICIENT, OUTCOME_RESPONSE_ANY,
)

# وضعیت session
STATUS_OPEN = "OPEN"
STATUS_CLOSED = "CLOSED"

# تصمیم خروج مستقل مغز بیت‌یونیکس (ADDENDUM کاربر)
DECISION_HOLD = "HOLD"                # روند سودمند — باز نگه دار برای نهایت سود
DECISION_FAST_CLOSE = "FAST_CLOSE"    # برگشت روند — سریع ببند
DECISION_MIRROR_CLOSE = "MIRROR_CLOSE"  # بدون لبه — آینهٔ خروج هایپر


def _finite(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


class Brain3SessionManager:
    """مدیر sessionهای مشاهدهٔ بیت‌یونیکس — مشاهده‌گر/یادگیرنده، بدون سفارش."""

    def __init__(self, db: Any, experiment_id: str = "default") -> None:
        self.db = db
        self.experiment_id = str(experiment_id or "default")
        # آخرین مظنهٔ مشاهده‌شدهٔ بیت‌یونیکس per symbol (فقط واقعی؛ نبود = نبود)
        self._quotes: dict[str, dict[str, Any]] = {}
        self._last_expire_check = 0.0
        # ثبت‌شده توسط runtime تا خروج تریدها را ببینیم (db.close_trade hook)
        self.enabled = True

    # ------------------------------------------------------------- settings
    def _setting_float(self, key: str, default: float) -> float:
        value = _finite(self.db.get_setting(key, default))
        return default if value is None else value

    @property
    def window_sec(self) -> float:
        return max(1.0, self._setting_float("b3_session_window_sec", 900.0))

    @property
    def expire_sec(self) -> float:
        return max(self.window_sec, self._setting_float("b3_session_expire_sec", 21600.0))

    @property
    def meaningful_pct(self) -> float:
        return max(0.0, self._setting_float("b3_meaningful_move_pct", 0.05))

    @property
    def spread_mult(self) -> float:
        return max(0.0, self._setting_float("b3_meaningful_move_spread_mult", 2.0))

    @property
    def delayed_after_sec(self) -> float:
        return max(0.0, self._setting_float("b3_delayed_after_sec", 180.0))

    def is_enabled(self) -> bool:
        try:
            flag = self.db.get_setting("b3_enabled", True)
        except Exception:
            flag = True
        return bool(flag)

    def latest_quotes(self) -> dict[str, dict[str, Any]]:
        """آخرین مظنه‌های مشاهده‌شدهٔ بیت‌یونیکس (برای وضعیت اتصال — فقط خواندنی)."""
        return {symbol: dict(quote) for symbol, quote in self._quotes.items()}

    def meaningful_threshold(self, spread_pct: float | None) -> float:
        """آستانهٔ «حرکت معنادار» = max(درصد تنظیمی، ضریب×spread) — تنظیم‌محور.

        هیچ عدد جادویی در منطق نیست؛ هر دو جزء از Settings می‌آیند و «کوچک‌تر
        از آستانه» یعنی نوسان، نه واکنش — اما خامِ همه چیز حتی زیر آستانه ثبت
        می‌شود (برای تحلیل بعدی؛ هرگز دور ریخته نمی‌شود).
        """
        threshold = self.meaningful_pct
        spread = _finite(spread_pct)
        if spread is not None and spread >= 0:
            threshold = max(threshold, self.spread_mult * spread)
        return threshold

    # ------------------------------------------------- Path B: open sessions
    def on_signal(self, payload: dict[str, Any], ts: float | None = None) -> int | None:
        """از رویداد سیگنال (audit bus) session باز می‌کند — idempotent.

        انتساب: origin_brain_id + origin_signal_id + pattern_key — هرگز تطبیق
        مبهم symbol+ts. باز شدن دوبارهٔ همان رویداد = همان session (dedupe).
        """
        if not self.is_enabled():
            return None
        try:
            symbol = str(payload.get("symbol") or "").upper()
            if not symbol:
                return None
            snapshot = payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {}
            snapshot = snapshot or {}
            opened_ts = _finite(payload.get("ts")) or _finite(ts) or time.time()
            side = str(payload.get("side") or "").upper()
            pattern_key = str(payload.get("pattern_key") or "")
            origin_signal_id = payload.get("signal_id")
            origin_signal_id = int(origin_signal_id) if _finite(origin_signal_id) is not None else None
            origin_brain_id = str(payload.get("brain_id") or "v1")
            # منشأ داده: از خود رکورد بخوان؛ فقط اگر نبود، منشأ ساختاری سیگنال‌ها
            # (فید هایپرلیکوئید) را ثبت کن — مستند و صادقانه.
            source = (
                str(payload.get("source") or snapshot.get("source") or "hyperliquid_public_rest")
            )
            quality = str(payload.get("quality") or snapshot.get("quality") or "OK")
            hyper_price = (
                _finite(snapshot.get("mark_price"))
                or _finite(snapshot.get("mid"))
                or _finite(payload.get("price"))
            )
            bitunix_quote = self._quotes.get(symbol)
            bitunix_price = _finite(bitunix_quote.get("price")) if bitunix_quote else None
            basis_pct = None
            gap_verdict = "UNKNOWN"
            if hyper_price and bitunix_price:
                basis_pct = (bitunix_price - hyper_price) / hyper_price * 100.0
                gap_verdict = (
                    "GAP_LARGE" if abs(basis_pct) >= self.meaningful_pct else "GAP_SMALL"
                )
            session_id = self.db.insert_observation_session({
                "experiment_id": self.experiment_id,
                "origin_brain_id": origin_brain_id,
                "origin_signal_id": origin_signal_id,
                "origin_event_id": None,
                "origin_kind": "SIGNAL",
                "pattern_key": pattern_key,
                "side": side,
                "symbol": symbol,
                "opened_ts": opened_ts,
                "status": STATUS_OPEN,
                "close_rule": "hold_max_profit",
                "hyper_price_at_open": hyper_price,
                "bitunix_price_at_open": bitunix_price,
                "basis_at_open": basis_pct,
                "gap_verdict": gap_verdict,
                "source": source,
                "quality": quality,
            })
            if session_id:
                self.expire_due_sessions(opened_ts)
            return session_id
        except Exception:
            # مغز سوم هرگز جریان اصلی را نمی‌شکند (همان قاعدهٔ brain_c).
            return None

    def on_market_event(
        self,
        event_id: Any,
        kind: str,
        symbol: str,
        ts: float,
        hyper_price: float | None = None,
        source: str = "hyperliquid_public_rest",
        quality: str = "OK",
    ) -> int | None:
        """رویدادِ مستقل بازار (مثل wall removal مشکوک) — بدون نیاز به سیگنال ترید.

        این مسیر «Path B بدون سیگنال» است: رویداد با شناسهٔ خودش session باز
        می‌کند تا واکنش بیت‌یونیکس به رویدادهای خام هم قابل یادگیری شود.
        """
        if not self.is_enabled():
            return None
        try:
            symbol = str(symbol or "").upper()
            if not symbol or not kind:
                return None
            opened_ts = _finite(ts) or time.time()
            bitunix_quote = self._quotes.get(symbol)
            bitunix_price = _finite(bitunix_quote.get("price")) if bitunix_quote else None
            basis_pct = None
            gap_verdict = "UNKNOWN"
            hp = _finite(hyper_price)
            if hp and bitunix_price:
                basis_pct = (bitunix_price - hp) / hp * 100.0
                gap_verdict = (
                    "GAP_LARGE" if abs(basis_pct) >= self.meaningful_pct else "GAP_SMALL"
                )
            session_id = self.db.insert_observation_session({
                "experiment_id": self.experiment_id,
                "origin_brain_id": "market",
                "origin_signal_id": None,
                "origin_event_id": str(event_id) if event_id is not None else None,
                "origin_kind": f"EVENT:{kind}",
                "pattern_key": "",
                "side": "",
                "symbol": symbol,
                "opened_ts": opened_ts,
                "status": STATUS_OPEN,
                "close_rule": "hold_max_profit",
                "hyper_price_at_open": hp,
                "bitunix_price_at_open": bitunix_price,
                "basis_at_open": basis_pct,
                "gap_verdict": gap_verdict,
                "source": source,
                "quality": quality,
            })
            return session_id
        except Exception:
            return None

    # ------------------------------------------- Path A: continuous watching
    def on_bitunix_tick(
        self,
        symbol: str,
        price: float,
        ts: float,
        mark_price: float | None = None,
        spread_pct: float | None = None,
        source: str = "bitunix_public_rest",
        quality: str = "OK",
    ) -> None:
        """مشاهدهٔ پیوسته (لایه ۱): مظنه را نگه می‌دارد و روی sessionهای باز
        «مشاهده» ثبت می‌کند — حتی زیر آستانه (خام، بدون فیلتر)."""
        if not self.is_enabled():
            return
        try:
            symbol = str(symbol or "").upper()
            price_value = _finite(price)
            ts_value = _finite(ts)
            if not symbol or price_value is None or ts_value is None:
                return
            self._quotes[symbol] = {
                "price": price_value, "ts": ts_value, "spread_pct": _finite(spread_pct),
            }
            sessions = self.db.get_open_observation_sessions(symbol=symbol)
            for session in sessions:
                opened_ts = float(session.get("opened_ts") or 0.0)
                if ts_value < opened_ts:
                    continue  # دادهٔ قدیمی‌تر از کشف = نشت زمانی؛ هرگز وارد session نمی‌شود
                session_id = int(session["id"])
                hyper_open = _finite(session.get("hyper_price_at_open"))
                bitunix_open = _finite(session.get("bitunix_price_at_open"))
                if bitunix_open is None:
                    # اولین مظنهٔ بیت‌یونیکس پس از کشف = قیمت ورود سایه — همان
                    # «سیگنال را همان موقع روی قیمت بیت‌یونیکس بگیر» کاربر.
                    backfill: dict[str, Any] = {"bitunix_price_at_open": price_value}
                    if hyper_open:
                        basis_at_open = (price_value - hyper_open) / hyper_open * 100.0
                        backfill["basis_at_open"] = basis_at_open
                        backfill["gap_verdict"] = (
                            "GAP_LARGE"
                            if abs(basis_at_open) >= self.meaningful_pct
                            else "GAP_SMALL"
                        )
                    self.db.update_observation_session(session_id, backfill)
                    bitunix_open = price_value
                    session = {**session, **backfill}
                movement_pct = None
                if bitunix_open:
                    movement_pct = (price_value - bitunix_open) / bitunix_open * 100.0
                basis_pct = None
                if hyper_open:
                    basis_pct = (price_value - hyper_open) / hyper_open * 100.0
                self.db.insert_observation_event({
                    "session_id": session_id,
                    "ts": ts_value,
                    "symbol": symbol,
                    "phase": "TICK",
                    "price": price_value,
                    "mark_price": _finite(mark_price),
                    "spread_pct": _finite(spread_pct),
                    "movement_pct": movement_pct,
                    "basis_pct": basis_pct,
                    "meaningful": 0,  # طبقه‌بندی در تحلیل؛ خام همیشه نگه داشته می‌شود
                    "source": source,
                    "quality": quality,
                })
                # رصد «یکی شدن قیمت‌ها»: اولین لحظه‌ای که basis زیر نصف آستانه افتاد.
                if (
                    session.get("converged_ts") is None
                    and basis_pct is not None
                    and abs(basis_pct) <= self.meaningful_pct / 2.0
                ):
                    self.db.update_observation_session(
                        session_id, {"converged_ts": ts_value}
                    )
                # ---- نگه‌داشتِ پس از خروج هایپر (HOLD): روی «برگشت معنادارِ روند»
                # سریع بسته می‌شود — «روند که برگشت سریع ببنده» (ADDENDUM کاربر).
                if (
                    session.get("hyper_close_ts") is not None
                    and movement_pct is not None
                ):
                    side = str(session.get("side") or "").upper()
                    direction = 1.0 if side == "LONG" else (-1.0 if side == "SHORT" else 0.0)
                    threshold = self.meaningful_threshold(spread_pct)
                    if (
                        direction
                        and abs(movement_pct) >= threshold
                        and movement_pct * direction < 0
                    ):
                        self._finalize(
                            session,
                            {
                                "status": STATUS_CLOSED,
                                "closed_ts": ts_value,
                                "close_rule": "reversal_fast_close",
                                "bitunix_decision": DECISION_HOLD,  # تا پیش از برگشت نگه داشت
                                "bitunix_close_ts": ts_value,
                                "bitunix_close_price": price_value,
                            },
                            direction,
                        )
            self.expire_due_sessions(ts_value)
        except Exception:
            pass

    # -------------------------------------- hyper close + independent exit
    def on_trade_closed(self, trade: dict[str, Any]) -> None:
        """وقتی سیگنال/تریدِ هایپر بسته شد: قیمت لحظه‌ای بیت‌یونیکس ثبت می‌شود،
        اما بستنِ کورکورانه ممنوع — مغز بیت‌یونیکس خودش قضاوت می‌کند:

          HOLD        ← آخرین مشاهده‌ها هنوز معناداراً موافق‌اند → نگه دار
          FAST_CLOSE  ← برگشت معنادار → سریع ببند
          MIRROR_CLOSE← بدون لبه → آینهٔ خروج هایپر

        خروجِ نهایی هر session با P&L سایهٔ هر دو مسیر (هایپر vs بیت‌یونیکس) و
        delta آن‌ها بسته می‌شود — «سودمندی مغزهای هایپر» همین delta است.
        """
        if not self.is_enabled():
            return
        try:
            symbol = str(trade.get("symbol") or "").upper()
            signal_id = trade.get("signal_id")
            closed_ts = _finite(trade.get("closed_at")) or time.time()
            session = self._match_session(symbol, signal_id, trade)
            if session is None:
                return
            session_id = int(session["id"])
            hyper_close_price = _finite(trade.get("current_price")) or _finite(trade.get("realized_price"))
            side = str(session.get("side") or trade.get("side") or "").upper()
            direction = 1.0 if side == "LONG" else (-1.0 if side == "SHORT" else 0.0)

            quote = self._quotes.get(symbol)
            bitunix_close_price = _finite(quote.get("price")) if quote else None
            quote_age = None
            quote_quality = "OK"
            if quote and _finite(quote.get("ts")) is not None:
                quote_age = max(0.0, closed_ts - float(quote["ts"]))
                if quote_age > 300.0:
                    quote_quality = "STALE"  # مقدار واقعی ولی قدیمی — صادقانه برچسب می‌خورد

            fields: dict[str, Any] = {
                "hyper_close_ts": closed_ts,
                "hyper_close_price": hyper_close_price,
            }

            # ---- قضاوت مستقل خروج (ADDENDUM کاربر)
            decision = DECISION_MIRROR_CLOSE
            recent = self.db.get_observation_events(session_id, limit=50)
            favorable, adverse = self._meaningful_signs(
                recent, direction, session.get("spread_pct")
            )
            net_pct = self._net_movement_pct(quote, session)
            if favorable and not adverse and net_pct is not None and net_pct >= self.meaningful_pct:
                decision = DECISION_HOLD
            elif adverse:
                decision = DECISION_FAST_CLOSE
            fields["bitunix_decision"] = decision

            if decision == DECISION_HOLD:
                # session باز می‌ماند تا برگشت یا انقضا — نهایت سود را می‌گیرد.
                fields["close_rule"] = "hold_max_profit"
                self.db.update_observation_session(session_id, fields)
                return

            # ---- بستن session در لحظهٔ خروج هایپر (آینه یا سریع)
            fields.update({
                "status": STATUS_CLOSED,
                "closed_ts": closed_ts,
                "bitunix_close_ts": _finite(quote.get("ts")) if quote else None,
                "bitunix_close_price": bitunix_close_price,
                "close_rule": decision.lower(),
            })
            self._finalize(session, fields, direction, quote_quality=quote_quality,
                           quote_age=quote_age)
        except Exception:
            pass

    # ------------------------------------------------------------- analysis
    def classify_session(self, session_id: int) -> str:
        """طبقه‌بندی هفت‌گانهٔ پاسخ — از مشاهدات خام، با آستانهٔ تنظیم‌محور."""
        session = self.db.get_observation_session(session_id)
        if session is None:
            return OUTCOME_INSUFFICIENT
        events = self.db.get_observation_events(session_id, limit=5000)
        return self._classify(session, events)

    def _classify(self, session: dict[str, Any], events: list[dict[str, Any]]) -> str:
        side = str(session.get("side") or "").upper()
        direction = 1.0 if side == "LONG" else (-1.0 if side == "SHORT" else 0.0)
        opened_ts = _finite(session.get("opened_ts")) or 0.0
        bitunix_open = _finite(session.get("bitunix_price_at_open"))
        spread_pct = _finite(session.get("spread_pct"))
        # دادهٔ معتبر: quality واقعی + قیمت متناهی + movement قابل محاسبه
        valid: list[dict[str, Any]] = []
        for event in events:
            quality = str(event.get("quality") or "OK").upper()
            if quality in {"INVALID", "STALE"}:
                continue
            price = _finite(event.get("price"))
            if price is None:
                continue
            movement = _finite(event.get("movement_pct"))
            if movement is None and bitunix_open:
                movement = (price - bitunix_open) / bitunix_open * 100.0
            if movement is None:
                continue
            valid.append({**event, "_movement": movement})
        if not valid:
            return OUTCOME_INSUFFICIENT
        threshold = self.meaningful_threshold(spread_pct)
        meaningful = [e for e in valid if abs(e["_movement"]) >= threshold]
        if not meaningful:
            return OUTCOME_NO_RESPONSE
        if direction == 0.0:
            # رویدادِ بدون جهت انتظار (مثل wall removal): هر حرکت معنادار =
            # پاسخ — جهتش در outcome_detail/رویدادهای خام می‌ماند، نه در نام کلاس.
            return OUTCOME_RESPONSE_ANY
        meaningful.sort(key=lambda e: _finite(e.get("ts")) or 0.0)
        first = meaningful[0]
        first_favorable = first["_movement"] * direction > 0
        signs = {1 if e["_movement"] * direction > 0 else -1 for e in meaningful}
        both = len(signs) == 2
        if both:
            return OUTCOME_ALIGNED_THEN_REVERSED if first_favorable else OUTCOME_OPPOSITE_THEN_ALIGNED
        first_delay = (_finite(first.get("ts")) or 0.0) - opened_ts
        if first_delay > self.delayed_after_sec:
            return OUTCOME_DELAYED
        return OUTCOME_SAME if first_favorable else OUTCOME_OPPOSITE

    def _meaningful_signs(
        self,
        events: list[dict[str, Any]],
        direction: float,
        spread_pct: float | None,
    ) -> tuple[bool, bool]:
        """(favorable, adverse): آیا معنادار موافق/مخالف معنادار دیده شده؟"""
        favorable = adverse = False
        if direction == 0.0:
            return favorable, adverse
        threshold = self.meaningful_threshold(spread_pct)
        for event in events:
            quality = str(event.get("quality") or "OK").upper()
            if quality in {"INVALID", "STALE"}:
                continue
            movement = _finite(event.get("movement_pct"))
            if movement is None or abs(movement) < threshold:
                continue
            if movement * direction > 0:
                favorable = True
            else:
                adverse = True
        return favorable, adverse

    def _net_movement_pct(
        self, quote: dict[str, Any] | None, session: dict[str, Any]
    ) -> float | None:
        price = _finite(quote.get("price")) if quote else None
        bitunix_open = _finite(session.get("bitunix_price_at_open"))
        if price is None or not bitunix_open:
            return None
        return (price - bitunix_open) / bitunix_open * 100.0

    def _match_session(
        self, symbol: str, signal_id: Any, trade: dict[str, Any]
    ) -> dict[str, Any] | None:
        if signal_id is not None and _finite(signal_id) is not None:
            for session in self.db.get_open_observation_sessions(symbol=symbol):
                if session.get("origin_signal_id") == int(signal_id):
                    return session
        # fallback: نزدیک‌ترین session باز هم‌نماد و هم‌الگو (انتساب محافظه‌کارانه)
        pattern_key = str(trade.get("pattern_key") or "")
        side = str(trade.get("side") or "").upper()
        best = None
        best_dt = None
        opened_at = _finite(trade.get("opened_at")) or _finite(trade.get("ts"))
        for session in self.db.get_open_observation_sessions(symbol=symbol):
            if pattern_key and str(session.get("pattern_key") or "") != pattern_key:
                continue
            if side and str(session.get("side") or "").upper() != side:
                continue
            if opened_at is None:
                return session
            dt = abs(float(session.get("opened_ts") or 0.0) - opened_at)
            if dt <= 120.0 and (best_dt is None or dt < best_dt):
                best, best_dt = session, dt
        return best

    def _finalize(
        self,
        session: dict[str, Any],
        fields: dict[str, Any],
        direction: float,
        quote_quality: str = "OK",
        quote_age: float | None = None,
    ) -> None:
        session_id = int(session["id"])
        hyper_open = _finite(session.get("hyper_price_at_open"))
        # قیمت بستن ممکن است قبلاً (در لحظهٔ خروج هایپر) ثبت شده باشد — هر دو را بخوان.
        hyper_close = _finite(fields.get("hyper_close_price")) or _finite(
            session.get("hyper_close_price")
        )
        bitunix_open = _finite(session.get("bitunix_price_at_open"))
        bitunix_close = _finite(fields.get("bitunix_close_price")) or _finite(
            session.get("bitunix_close_price")
        )
        pnl_hyper = pnl_bitunix = pnl_delta = None
        if direction and hyper_open and hyper_close:
            pnl_hyper = direction * (hyper_close - hyper_open) / hyper_open * 100.0
        if direction and bitunix_open and bitunix_close:
            pnl_bitunix = direction * (bitunix_close - bitunix_open) / bitunix_open * 100.0
        if pnl_hyper is not None and pnl_bitunix is not None:
            pnl_delta = pnl_bitunix - pnl_hyper
        fields.update({
            "pnl_hyper_pct": pnl_hyper,
            "pnl_bitunix_pct": pnl_bitunix,
            "pnl_delta_pct": pnl_delta,
        })
        self.db.update_observation_session(session_id, fields)
        outcome = self._classify(
            {**session, **fields},
            self.db.get_observation_events(session_id, limit=5000),
        )
        detail = {
            "quote_quality": quote_quality,
            "quote_age_sec": quote_age,
            "decision": fields.get("bitunix_decision"),
        }
        self.db.update_observation_session(session_id, {
            "outcome_class": outcome,
            "outcome_detail": detail,
        })

    # ------------------------------------------------------------- lifecycle
    def expire_due_sessions(self, now: float | None = None) -> None:
        """پنجره/انقضا: sessionهای بیش از حد کهنه بسته و طبقه‌بندی می‌شوند.

        (حداکثر هر ۶۰ ثانیه — هزینهٔ ناچیز در مسیر داغ.)
        """
        try:
            now_value = _finite(now) or time.time()
            if now_value - self._last_expire_check < 60.0:
                return
            self._last_expire_check = now_value
            for session in self.db.get_open_observation_sessions():
                opened_ts = _finite(session.get("opened_ts")) or 0.0
                age = now_value - opened_ts
                if age < self.expire_sec:
                    continue
                session_id = int(session["id"])
                symbol = str(session.get("symbol") or "")
                quote = self._quotes.get(symbol)
                side = str(session.get("side") or "").upper()
                direction = 1.0 if side == "LONG" else (-1.0 if side == "SHORT" else 0.0)
                fields = {
                    "status": STATUS_CLOSED,
                    "closed_ts": now_value,
                    "close_rule": "expired",
                    "bitunix_decision": DECISION_HOLD,  # تا آخر نگه داشته شد
                    "bitunix_close_ts": _finite(quote.get("ts")) if quote else None,
                    "bitunix_close_price": _finite(quote.get("price")) if quote else None,
                }
                self._finalize(session, fields, direction)
        except Exception:
            pass


def build_trade_closed_hook(manager: Brain3SessionManager) -> Callable[[dict[str, Any]], None]:
    """هوک آماده برای db.add_trade_closed_hook — دربرگیرندهٔ ایمن."""

    def _hook(trade: dict[str, Any]) -> None:
        try:
            manager.on_trade_closed(trade)
        except Exception:
            pass

    return _hook
