"""کیف پول مجازی مستقل بیت‌یونیکس — دو دفتر جدا + مدل پرشدن واقع‌بینانه + یادگیری وزن Brain_C.

ساختار (تصمیم کاربر ۲۰۲۶-۱۲-۱۸ — «دو کیف»):
* کیف «B3»  — کیف مغز سوم: ورود از رویدادهای مشاهدهٔ واکنش بیت‌یونیکس (رویداد/سیگنال HL).
* کیف «ENS» — کیف چندمغز/انسایل: ورود از سیگنال‌های V1/V2/انسایل با قواعد شفاف مغز ۴.
هر معامله برچسب کامل دارد: کدام مغز (brain_id) · کدام الگو (pattern_key) · آیا توافق
چندمغز بوده (is_multi_brain + agreement_type + brain_ids).

قواعد سخت (کاربر + پرامپت اعتبارسنجی):
* هیچ سفارش واقعی — فقط رکورد داخلی؛ بدون API key.
* قیمت فقط از مظنهٔ عمومی بیت‌یونیکس؛ بدون مظنه = SKIP صادقانه، هرگز قیمت جعلی.
* مدل پرشدن پیش‌فرض «conservative»: اسپرد + لغزش دو سمت + «لمسِ سطح ≠ پرشدن» (TP).
  نوع مدل با `bx_fill_model` قابل تعویض/اضافه‌شدن است (conservative | optimistic | exact).
* یادگیری وزن فقط از معاملات بستهٔ بالغ (بدون نگاه به آینده)؛ هر تغییر با شواهدِ
  معاملاتِ همان دسته (evidence) ثبت می‌شود تا همیشه «کدام معامله‌ها وزن را عوض کردند» دیده شود.
"""

from __future__ import annotations

from collections import deque

import hashlib
import json
import time
from typing import Any, Callable

# نگاشت معیارهای Brain_C → کلیدهای تنظیمات (همان ۷ معیارِ وزن‌دار)
CRITERIA_SETTING_KEYS: dict[str, str] = {
    "price_move": "brain_c_w_price_move",
    "volume_confirm": "brain_c_w_volume",
    "imbalance_align": "brain_c_w_imbalance",
    "mark_mid_consistency": "brain_c_w_mark_mid",
    "basis_behavior": "brain_c_w_basis",
    "funding_compatible": "brain_c_w_funding",
    "oi_compatible": "brain_c_w_oi",
}
CRITERIA_NAMES = tuple(CRITERIA_SETTING_KEYS)

# مدل‌های پرشدن — «نوع» بعد از تست قابل افزودن است (فقط به این تاپل/enum اضافه کن)
FILL_MODELS = ("conservative", "optimistic", "exact")

# کیف‌های مستقل — دو دفتر جدا (تصمیم کاربر: «دو کیف»)
WALLET_B3 = "B3"
WALLET_ENS = "ENS"
WALLETS = (WALLET_B3, WALLET_ENS)

# مقادیر استاندارد دلیل خروج در bx_trades
EXIT_TP = "EXIT_TP"
EXIT_SL = "EXIT_SL"
EXIT_WHALE_DEFENSE = "EXIT_WHALE_DEFENSE"
EXIT_TIME_LIMIT = "EXIT_TIME_LIMIT"
EXIT_TRAILING_STOP = "EXIT_TRAILING_STOP"
EXIT_PATTERN_FAIL = "EXIT_PATTERN_FAIL"

# خروج‌های دفاعی که نباید به‌عنوان شکست استراتژی در یادگیری شمرده شوند
DEFENSIVE_EXIT_REASONS = frozenset({EXIT_WHALE_DEFENSE})

# قوانین سخت مشترک مدیریت ریسک (هم‌تراز با trade_engine.py)
MAX_LEVERAGE_HARD = 5.0
WHALE_ATTACK_MAX_LEVERAGE = 3.0
MAX_HOLD_HARD_SEC = 8.0 * 3600.0        # ۸ ساعت حداکثر نگهداری
HOLD_MANAGEMENT_SEC = 6.5 * 3600.0      # ۶.۵ ساعت: ورود به فاز مدیریت خروج (جلوگیری از funding)
WHALE_DEFENSE_RT_FEE_PCT = 0.20         # کارمزد RT محافظه‌کارانه
WHALE_DEFENSE_SAFETY_MARGIN_PCT = 0.05  # حاشیه امن خروج سربه‌سر (جمع = ۰.۲۵٪)

_EXIT_REASON_ALIASES: dict[str, str] = {
    "TP": EXIT_TP,
    "EXIT_TP": EXIT_TP,
    "SL": EXIT_SL,
    "EXIT_SL": EXIT_SL,
    "MAX_HOLD": EXIT_TIME_LIMIT,
    "MAX_HOLD_TIMEOUT": EXIT_TIME_LIMIT,
    "TIME_LIMIT": EXIT_TIME_LIMIT,
    "EXIT_TIME_LIMIT": EXIT_TIME_LIMIT,
    "WHALE_DEFENSE": EXIT_WHALE_DEFENSE,
    "WHALE_VETO": EXIT_WHALE_DEFENSE,
    "EXIT_WHALE_DEFENSE": EXIT_WHALE_DEFENSE,
    "TRAILING_STOP": EXIT_TRAILING_STOP,
    "EXIT_TRAILING_STOP": EXIT_TRAILING_STOP,
    "PATTERN_FAIL": EXIT_PATTERN_FAIL,
    "EXIT_PATTERN_FAIL": EXIT_PATTERN_FAIL,
}


def normalize_exit_reason(reason: Any) -> str:
    """تبدیل نام‌های قدیمی/متنوع دلیل خروج به مقادیر استاندارد bx_trades."""
    raw = str(reason or "").strip().upper()
    return _EXIT_REASON_ALIASES.get(raw, raw or EXIT_TIME_LIMIT)

# کلیدهای تنظیماتِ کیف بیت‌یونیکس (در settings.py هم ثبت می‌شوند)
BX_SETTING_DEFAULTS: dict[str, Any] = {
    "bx_enabled": 1,
    "bx_wallet_initial_usdt": 1000.0,
    "bx_position_usdt": 50.0,
    "bx_leverage": 2.0,
    "bx_taker_fee_pct": 0.06,
    "bx_maker_fee_pct": 0.02,
    "bx_tp_pct": 0.8,
    "bx_sl_pct": 0.4,
    "bx_max_hold_sec": 3600.0,  # نگهداری ENS: ۱ ساعت (سقف سخت ۸ ساعت)
    "bx_b3_max_hold_sec": 3600.0,
    # هم‌ترازسازی سخت با trade_engine.py
    "bx_max_open_positions": 2,
    "bx_cooldown_sec": 120.0,
    "bx_break_even_lock_net_pct": 0.20,
    # حد ضرر شناور: با بالا رفتن سود، SL سفت می‌شود (هرگز شل نمی‌شود)
    "bx_trailing_enabled": 1,
    "bx_trail_activate_pct": 0.4,
    "bx_trail_distance_pct": 0.3,
    "bx_stale_quote_sec": 60.0,
    # مدل پرشدن: محافظه‌کارانه پیش‌فرض — بعد از تست، نوع جدید اضافه می‌شود
    "bx_fill_model": "conservative",
    "bx_assumed_spread_pct": 0.04,
    "bx_slippage_pct": 0.02,
    "bx_fill_confirm_bps": 2.0,
    # یادگیری وزن Brain_C
    "bx_weight_min_samples": 20,
    "bx_weight_min_batch_weight": 12,
    "bx_weight_max_step_pct": 10.0,
    "bx_weight_alpha": 0.25,
    "bx_weight_min_abs_diff": 0.05,
}
BX_SETTING_KEYS = tuple(BX_SETTING_DEFAULTS)

# قواعد شفاف مغز ۴ (قاعده‌محور — بدون میانگین کور، بدون مدل آماری تا n>200)
B4_SETTING_DEFAULTS: dict[str, Any] = {
    "b4_enabled": 1,
    "b4_min_brains_agree": 2,
    "b4_conflict_veto": 1,
    "b4_max_age_sec": 90.0,
    "b4_min_confidence": 0.5,
    "b4_agreement_bonus": 1.15,
    "b4_single_brain_allowed": 1,
    "b4_paper_free_learning": 1,
}
B4_SETTING_KEYS = tuple(B4_SETTING_DEFAULTS)

ALL_BX_SETTING_KEYS = BX_SETTING_KEYS + B4_SETTING_KEYS
ALL_BX_SETTING_DEFAULTS = {**BX_SETTING_DEFAULTS, **B4_SETTING_DEFAULTS}


def _f(value: Any, default: float | None = None) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return out if out == out and out not in (float("inf"), float("-inf")) else default


def stable_event_signal_id(event_key: str) -> int:
    """شناسهٔ صحیحِ پایدار برای رویدادهای رشته‌ای (یکتایی/دیداپ مثل signal_id)."""
    digest = hashlib.sha1(str(event_key).encode("utf-8")).hexdigest()
    return int(digest[:12], 16)


class BitunixPortfolio:
    """دو کیف مجازی مستقل بیت‌یونیکس + یادگیرندهٔ وزن Brain_C از outcome های واقعی."""

    def __init__(
        self,
        db: Any,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.db = db
        self._now = now_fn
        self._last_quote: dict[str, dict[str, Any]] = {}
        # تاریخچهٔ چرخشی مظنه‌های واقعی (فقط حافظه — برای چارت زنده؛ هرگز پایگاه داده نمی‌شود)
        self._quote_history: dict[str, deque[dict[str, Any]]] = {}
        # runtime این را ست می‌کند تا وزن‌های اصلاح‌شده زنده اعمال شوند (بدون ری‌استارت)
        self.weights_apply: Callable[[dict[str, float], str], None] | None = None
        # هر معاملهٔ بسته: B3 → یادگیری مستقلِ مغز ۳؛ ENS → فرادهندهٔ مغز ۴
        self.on_wallet_trade_closed: Callable[[dict[str, Any]], None] | None = None

    def _settings(self) -> dict[str, Any]:
        return self.db.get_settings(ALL_BX_SETTING_KEYS, ALL_BX_SETTING_DEFAULTS)

    # ==== قیمت‌ها (فقط خواندنی از جریان بیت‌یونیکس) ====

    def on_quote(
        self,
        symbol: str,
        price: float,
        ts: float,
        mark_price: float | None = None,
        spread_pct: float | None = None,
        source: str = "bitunix_public_rest",
        quality: str = "OK",
    ) -> None:
        """آخرین مظنهٔ معتبر بیت‌یونیکس را نگه می‌دارد و بازهای باز را مدیریت می‌کند."""
        sym = str(symbol or "").upper()
        px = _f(price)
        if not sym or px is None or px <= 0 or quality != "OK":
            return
        self._quote_history.setdefault(sym, deque(maxlen=1200)).append({
            "time": float(ts or 0.0), "value": float(px),
            "mark_price": mark_price, "spread_pct": spread_pct, "source": source,
        })
        self._last_quote[sym] = {
            "price": px,
            "mark_price": _f(mark_price, px) or px,
            "spread_pct": _f(spread_pct),
            "ts": float(ts or 0.0),
            "source": source,
            "quality": quality,
        }
        self.manage_open_trades(sym, px, float(ts or 0.0))

    def last_quote(self, symbol: str) -> dict[str, Any] | None:
        quote = self._last_quote.get(str(symbol or "").upper())
        return dict(quote) if quote else None

    def quote_is_fresh(self, symbol: str, max_age_sec: float) -> tuple[bool, str]:
        quote = self.last_quote(symbol)
        if not quote:
            return False, "NO_BITUNIX_QUOTE"
        age = self._now() - float(quote.get("ts") or 0.0)
        if age > max(1.0, float(max_age_sec)):
            return False, f"STALE_QUOTE:{age:.0f}s"
        return True, ""

    # ==== مدل پرشدن (قابل افزایش: نوع جدید = عضو جدید FILL_MODELS) ====

    def fill_price(
        self,
        mid: float,
        action: str,
        settings: dict[str, Any] | None = None,
        spread_pct: float | None = None,
    ) -> float:
        """قیمت پرشدن واقع‌بینانه — BUY گران‌تر، SELL ارزان‌تر (محافظه‌کارانه).

        conservative: اسپرد کامل + لغزش کامل (پیش‌فرض — بدترین حالت معقول)
        optimistic:   نصف لغزش، بدون اسپرد (فقط برای مقایسه، نه تصمیم)
        exact:        قیمت مرجع بدون هزینهٔ اجرا (فقط برای تست ریاضی)
        """
        st = settings or self._settings()
        model = str(st.get("bx_fill_model", "conservative") or "conservative").lower()
        if model not in FILL_MODELS:
            model = "conservative"
        if model == "exact" or mid is None:
            return float(mid)
        spread = _f(spread_pct)
        if spread is None:
            spread = _f(st.get("bx_assumed_spread_pct"), 0.04) or 0.0
        slip = max(0.0, _f(st.get("bx_slippage_pct"), 0.02) or 0.0)
        if model == "optimistic":
            adj = slip / 200.0
        else:  # conservative
            adj = max(0.0, spread) / 200.0 + slip / 100.0
        px = float(mid)
        return px * (1.0 + adj) if str(action).upper() == "BUY" else px * (1.0 - adj)

    def _entry_action(self, side: str) -> str:
        return "BUY" if str(side).upper() == "LONG" else "SELL"

    def _exit_action(self, side: str) -> str:
        return "SELL" if str(side).upper() == "LONG" else "BUY"

    # ==== بازکردن معاملهٔ فرضی ====

    def open_from_signal(
        self,
        signal_id: int,
        brain_id: str,
        symbol: str,
        side: str,
        probability: float | None,
        pattern_key: str,
        criteria: dict[str, Any] | None,
        bc_score: float | None,
        wallet_id: str = WALLET_ENS,
        brain_ids: list[str] | None = None,
        is_multi_brain: bool = False,
        agreement_type: str = "single",
        evidence: dict[str, Any] | None = None,
        max_hold_sec: float | None = None,
    ) -> int | None:
        """یک معاملهٔ مجازیِ بیت‌یونیکس برای سیگنال ثبت‌شده باز می‌کند (یا صادقانه SKIP).

        ورود با قیمت پرشدنِ واقع‌بینانه از مظنهٔ تازهٔ بیت‌یونیکس؛ خروج با TP/SL/مهلت.
        یکتایی: هر signal_id فقط یک بار (dedupe مثل بقیهٔ سیستم).
        برچسب‌ها: brain_id (مغز اصلی) · brain_ids (همهٔ مغزهای مؤثر) · agreement_type.
        """
        settings = self._settings()
        if not int(settings.get("bx_enabled", 1) or 0):
            return None
        sym = str(symbol or "").upper()
        sd = str(side or "").upper()
        if sd not in ("LONG", "SHORT"):
            return None
        wallet = str(wallet_id or WALLET_ENS).upper()
        if wallet not in WALLETS:
            wallet = WALLET_ENS
        members = [str(b) for b in (brain_ids or [brain_id or "v1"]) if b]
        if not members:
            members = [str(brain_id or "v1")]
        multi = bool(is_multi_brain) or len(set(members)) > 1
        agreement = str(agreement_type or ("multi_same" if multi else "single"))

        def _skip(reason: str) -> int | None:
            return self.db.bx_insert_trade({
                "signal_id": int(signal_id), "brain_id": str(brain_id or "v1"),
                "symbol": sym, "side": sd, "status": "SKIPPED",
                "skip_reason": reason, "pattern_key": str(pattern_key or ""),
                "probability": _f(probability), "source": "HYPERLIQUID_SIGNAL",
                "quality": "NO_EXECUTION", "wallet_id": wallet,
                "brain_ids": json.dumps(members, ensure_ascii=False),
                "is_multi_brain": 1 if multi else 0, "agreement_type": agreement,
                "fill_model": str(settings.get("bx_fill_model", "conservative")),
                "evidence": json.dumps(evidence or {}, ensure_ascii=False, default=str),
            })

        fresh, reason = self.quote_is_fresh(sym, float(settings.get("bx_stale_quote_sec", 60)))
        if not fresh:
            return _skip(reason)
        quote = self.last_quote(sym) or {}
        mid = _f(quote.get("mark_price")) or _f(quote.get("price"))
        if mid is None or mid <= 0:
            return _skip("NO_VALID_PRICE")

        now = self._now()
        # --- قوانین سخت مشترک مدیریت ریسک (هم‌تراز با trade_engine.py) ---
        open_all = self.db.bx_get_open_trades()
        wallet_open = [t for t in open_all if str(t.get("wallet_id") or WALLET_ENS).upper() == wallet]
        # تک‌پوزیشن هم‌زمان روی هر نماد در هر کیف (جلوگیری از هم‌جهت یا خلاف‌جهت هم‌زمان)
        if any(str(t.get("symbol") or "").upper() == sym for t in wallet_open):
            return _skip("SYMBOL_ALREADY_OPEN")
        max_open = max(1, min(3, int(_f(settings.get("bx_max_open_positions"), 2) or 2)))
        if len(wallet_open) >= max_open:
            return _skip("MAX_OPEN_POSITIONS")
        cooldown_sec = max(0.0, _f(settings.get("bx_cooldown_sec"), 120.0) or 0.0)
        if cooldown_sec > 0.0:
            recent_sym = [
                t for t in self.db.bx_get_trades(limit=50, wallet_id=wallet)
                if str(t.get("symbol") or "").upper() == sym and str(t.get("status") or "") in ("OPEN", "CLOSED")
            ]
            last_ts = max(
                (max(_f(t.get("exit_ts"), 0.0) or 0.0, _f(t.get("entry_ts"), 0.0) or 0.0) for t in recent_sym),
                default=0.0,
            )
            if last_ts > 0.0 and (now - last_ts) < cooldown_sec:
                return _skip("COOLDOWN_ACTIVE")

        entry = self.fill_price(mid, self._entry_action(sd), settings, quote.get("spread_pct"))
        whale_attack = bool((evidence or {}).get("whale_attack"))
        lev_cap = WHALE_ATTACK_MAX_LEVERAGE if whale_attack else MAX_LEVERAGE_HARD
        leverage = max(1.0, min(lev_cap, _f(settings.get("bx_leverage"), 2.0) or 2.0))
        position = max(1.0, _f(settings.get("bx_position_usdt"), 50.0) or 50.0)
        fee_taker = max(0.0, _f(settings.get("bx_taker_fee_pct"), 0.06) or 0.0)
        tp_pct = _f(settings.get("bx_tp_pct"), 0.8) or 0.0
        sl_pct = _f(settings.get("bx_sl_pct"), 0.4) or 0.0
        direction = 1.0 if sd == "LONG" else -1.0
        tp_price = entry * (1.0 + direction * tp_pct / 100.0) if tp_pct > 0 else None
        sl_price = entry * (1.0 - direction * sl_pct / 100.0) if sl_pct > 0 else None
        qty = position * leverage / entry
        entry_fee = position * leverage * fee_taker / 100.0
        raw_hold = float(
            max_hold_sec if max_hold_sec is not None
            else settings.get("bx_max_hold_sec", 3600)
        )
        capped_hold = min(MAX_HOLD_HARD_SEC, max(0.0, raw_hold)) if raw_hold > 0 else MAX_HOLD_HARD_SEC

        return self.db.bx_insert_trade({
            "signal_id": int(signal_id), "brain_id": str(brain_id or "v1"),
            "symbol": sym, "side": sd, "status": "OPEN",
            "pattern_key": str(pattern_key or ""), "probability": _f(probability),
            "entry_ts": now, "entry_price": float(entry),
            "best_price": float(entry),
            "position_usdt": position, "leverage": leverage, "qty": qty,
            "fee_pct": fee_taker, "entry_fee": entry_fee,
            "tp_price": tp_price, "sl_price": sl_price,
            "max_hold_sec": capped_hold,
            "criteria_json": json.dumps(criteria or {}, ensure_ascii=False, default=str),
            "bc_score": _f(bc_score),
            "source": f"HYPERLIQUID_SIGNAL:{quote.get('source', 'bitunix')}",
            "quality": "OK", "wallet_id": wallet,
            "brain_ids": json.dumps(members, ensure_ascii=False),
            "is_multi_brain": 1 if multi else 0, "agreement_type": agreement,
            "fill_model": str(settings.get("bx_fill_model", "conservative")),
            "slippage_pct": _f(settings.get("bx_slippage_pct"), 0.02),
            "evidence": json.dumps(evidence or {}, ensure_ascii=False, default=str),
        })

    def open_from_b3_signal(self, signal_row: dict[str, Any]) -> int | None:
        """کیف B3 — فقط سیگنال‌های **خودمِ مغز ۳ مستقل** (هرگز V1/V2 — جدایی سخت جمعیت‌ها).

        هویت کامل: signal_uid + pattern_id + نسخهٔ الگو/وزن/تصمیم + توصیهٔ مغز ۴ (در صورت وجود).
        """
        settings = self._settings()
        reaction_window = float(settings.get("bx_b3_max_hold_sec", 3600.0) or 3600.0)
        evidence: dict[str, Any] = {
            "b3_signal_uid": str(signal_row.get("signal_uid") or ""),
            "pattern_schema_version": str(signal_row.get("pattern_schema_version") or ""),
            "decision_version": str(signal_row.get("decision_version") or ""),
            "weight_version": int(signal_row.get("weight_version") or 0),
            "recommendation_id": signal_row.get("recommendation_id"),
            "origin": "b3_own",
        }
        # محدودهٔ قبل از شکست (الگوی فشردگی) — برای خروج «شکستِ ناموفق»
        try:
            conditions = json.loads(str(signal_row.get("conditions_json") or "{}") or "{}")
            for key in ("range_hi", "range_lo"):
                if conditions.get(key) is not None:
                    evidence[key] = conditions[key]
        except Exception:
            pass
        # Use a namespaced stable signal_id so B3 signal ids (1,2,3...) never collide
        # with Hyperliquid `signals.id` (1,2,3...) under bx_trades.UNIQUE(signal_id).
        b3_uid = str(signal_row.get("signal_uid") or "").strip() or str(int(signal_row.get("id") or 0))
        bx_signal_id = stable_event_signal_id(f"b3:{b3_uid}")
        return self.open_from_signal(
            signal_id=bx_signal_id,
            brain_id="b3",
            symbol=str(signal_row.get("symbol") or ""),
            side=str(signal_row.get("side") or ""),
            probability=signal_row.get("confidence"),
            pattern_key=str(signal_row.get("pattern_id") or ""),
            criteria={
                "origin": "b3_own",
                "conditions": signal_row.get("conditions_json"),
            },
            bc_score=signal_row.get("score"),
            wallet_id=WALLET_B3,
            brain_ids=["b3"],
            is_multi_brain=False,
            agreement_type="single",
            evidence=evidence,
            max_hold_sec=reaction_window,
        )

    def skip_with_reason(
        self,
        signal_id: int,
        brain_id: str,
        symbol: str,
        side: str,
        pattern_key: str,
        probability: float | None,
        reason: str,
        wallet_id: str = WALLET_ENS,
        evidence: dict[str, Any] | None = None,
    ) -> int | None:
        """ثبت صادقانهٔ پرش (وتو/ضعف مغز ۴ و…) — دلیل همیشه ثبت می‌شود."""
        return self.db.bx_insert_trade({
            "signal_id": int(signal_id), "brain_id": str(brain_id or "v1"),
            "symbol": str(symbol or "").upper(), "side": str(side or "").upper(),
            "status": "SKIPPED", "skip_reason": str(reason),
            "pattern_key": str(pattern_key or ""), "probability": _f(probability),
            "source": "B4_DECISION", "quality": "NO_EXECUTION",
            "wallet_id": str(wallet_id or WALLET_ENS).upper(),
            "brain_ids": json.dumps([str(brain_id or "v1")], ensure_ascii=False),
            "is_multi_brain": 0, "agreement_type": "veto",
            "evidence": json.dumps(evidence or {}, ensure_ascii=False, default=str),
        })

    # ==== مدیریت بازها با هر مظنه (TP/SL/Break-Even/مهلت/دفاع نهنگ) ====

    @staticmethod
    def tighten_stop_only(current_sl: float | None, candidate_sl: float, side: str) -> float:
        """قانون سخت: حد ضرر هرگز به سمت ضرر بیشتر عقب کشیده نمی‌شود."""
        if current_sl is None:
            return float(candidate_sl)
        if str(side).upper() == "LONG":
            return max(float(current_sl), float(candidate_sl))
        return min(float(current_sl), float(candidate_sl))

    @staticmethod
    def break_even_stop(
        entry: float,
        side: str,
        rt_fee_pct: float = WHALE_DEFENSE_RT_FEE_PCT,
        lock_pct: float = WHALE_DEFENSE_SAFETY_MARGIN_PCT,
    ) -> float:
        hurdle = (float(rt_fee_pct) + float(lock_pct)) / 100.0
        if str(side).upper() == "LONG":
            return float(entry) * (1.0 + hurdle)
        return float(entry) * (1.0 - hurdle)

    def apply_whale_defense(
        self,
        symbol: str,
        current_price: float,
        ts: float,
        close_fraction: float = 1.0,
        rt_fee_pct: float = WHALE_DEFENSE_RT_FEE_PCT,
        safety_margin_pct: float = WHALE_DEFENSE_SAFETY_MARGIN_PCT,
        min_net_pct: float = 0.0,
        *,
        sweep_side: str | None = None,
        defense_mode: str = "close",
    ) -> list[dict[str, Any]]:
        """پروتکل چشم سایه نهنگ (EXIT_WHALE_DEFENSE / SL_PROTECTED_BE).

        - ``defense_mode="close"`` (سازگار با تست‌ها و تماس‌های مستقیم قبلی): اگر سود خالص
          >= ``min_net_pct`` باشد، ۵۰٪..۱۰۰٪ پوزیشن فوراً با EXIT_WHALE_DEFENSE بسته می‌شود.
        - ``defense_mode="protect_sl"`` (پیش‌فرض runtime): به‌جای بستن زودهنگام سود، حد ضرر
          (SL) فقط در جهت سفت‌تر شدن به سربه‌سر + کارمزد (hurdle_pct) منتقل می‌شود تا معامله
          بتواند با ادامهٔ روند بالا برود و فقط در برگشت بسته شود.
        - ``defense_mode="off"``: هیچ واکنشی نشان داده نمی‌شود.
        - اگر ``sweep_side`` داده شود (HIGH/LOW)، فقط هشدار مخالف جهت معامله بررسی می‌شود
          (HIGH روی LONG، LOW روی SHORT).
        """
        mode = str(defense_mode or "close").lower()
        if mode == "off":
            return []
        sw = str(sweep_side or "").upper().strip()
        frac = max(0.5, min(1.0, float(close_fraction)))
        hurdle_pct = float(rt_fee_pct) + float(safety_margin_pct)
        min_net = max(0.0, float(min_net_pct))
        results: list[dict[str, Any]] = []
        for trade in self.db.bx_get_open_trades(symbol):
            side = str(trade.get("side") or "LONG").upper()
            # Filter to opposing sweep when sweep_side is provided (HIGH threatens LONG, LOW threatens SHORT)
            if sw == "HIGH" and side != "LONG":
                results.append({"trade_id": int(trade.get("id") or 0), "action": "IGNORED_NON_OPPOSING_SWEEP", "sweep_side": sw, "side": side})
                continue
            if sw == "LOW" and side != "SHORT":
                results.append({"trade_id": int(trade.get("id") or 0), "action": "IGNORED_NON_OPPOSING_SWEEP", "sweep_side": sw, "side": side})
                continue
            entry = _f(trade.get("entry_price")) or 0.0
            if entry <= 0 or current_price <= 0:
                continue
            raw_pct = ((current_price / entry) - 1.0) * 100.0 if side == "LONG" else ((entry / current_price) - 1.0) * 100.0
            net_pct = raw_pct - hurdle_pct
            if net_pct < min_net:
                # زیر آستانهٔ سود محافظت‌شده: به حد ضرر از پیش تعیین‌شده دست نمی‌زنیم
                results.append({
                    "trade_id": int(trade.get("id") or 0),
                    "action": "HOLD_BELOW_MIN_NET" if min_net > 0 else "HOLD_BELOW_BE",
                    "net_pct": round(net_pct, 4),
                    "min_net_pct": round(min_net, 4),
                })
                continue
            if mode == "protect_sl":
                be_sl = entry * (1.0 + hurdle_pct / 100.0) if side == "LONG" else entry * (1.0 - hurdle_pct / 100.0)
                cur_sl = _f(trade.get("sl_price"))
                should_move = (
                    (side == "LONG" and (cur_sl is None or be_sl > cur_sl) and be_sl < current_price)
                    or (side == "SHORT" and (cur_sl is None or be_sl < cur_sl) and be_sl > current_price)
                )
                if should_move:
                    self.db.bx_update_trade(int(trade.get("id") or 0), {"sl_price": be_sl})
                    results.append({
                        "trade_id": int(trade.get("id") or 0),
                        "action": "SL_PROTECTED_BE",
                        "old_sl": cur_sl,
                        "new_sl": round(be_sl, 8),
                        "net_pct": round(net_pct, 4),
                    })
                else:
                    results.append({
                        "trade_id": int(trade.get("id") or 0),
                        "action": "SL_ALREADY_TIGHTER",
                        "sl_price": cur_sl,
                        "net_pct": round(net_pct, 4),
                    })
                continue
            if frac >= 0.999 or ((_f(trade.get("position_usdt")) or 0.0) * (1.0 - frac)) < 5.0:
                closed_id = self.close_trade(trade, float(current_price), float(ts), EXIT_WHALE_DEFENSE)
                results.append({
                    "trade_id": closed_id, "action": EXIT_WHALE_DEFENSE,
                    "fraction": 1.0, "net_pct": round(net_pct, 4),
                })
            else:
                # بستن جزئی (۵۰٪..۹۹٪): کاهش واقعی حجم پوزیشن باز + ثبت ردیف بستهٔ مستقل با signal_id یکتا
                orig_qty = _f(trade.get("qty")) or 0.0
                orig_pos = _f(trade.get("position_usdt")) or 0.0
                orig_entry_fee = _f(trade.get("entry_fee")) or 0.0
                close_qty = orig_qty * frac
                remain_qty = orig_qty - close_qty
                close_pos = orig_pos * frac
                remain_pos = orig_pos - close_pos
                close_entry_fee = orig_entry_fee * frac
                remain_entry_fee = orig_entry_fee - close_entry_fee
                self.db.bx_update_trade(int(trade.get("id") or 0), {
                    "qty": remain_qty, "position_usdt": remain_pos, "entry_fee": remain_entry_fee,
                })
                seq = getattr(self, "_partial_seq", 0) + 1
                self._partial_seq = seq
                child_sig = -abs(int(trade.get("id") or 1) * 100_000 + seq)
                child = dict(trade)
                child.update({
                    "signal_id": child_sig, "qty": close_qty, "position_usdt": close_pos,
                    "entry_fee": close_entry_fee, "status": "OPEN",
                })
                child.pop("id", None)
                child_id = self.db.bx_insert_trade(child)
                if child_id is not None:
                    child["id"] = child_id
                    self.close_trade(child, float(current_price), float(ts), EXIT_WHALE_DEFENSE)
                results.append({
                    "trade_id": int(trade.get("id") or 0),
                    "child_trade_id": child_id,
                    "action": EXIT_WHALE_DEFENSE,
                    "fraction": round(frac, 4),
                    "net_pct": round(net_pct, 4),
                })
        return results

    def manage_open_trades(self, symbol: str, price: float, ts: float) -> list[int]:
        closed: list[int] = []
        st = self._settings()
        for trade in self.db.bx_get_open_trades(symbol):
            # حد ضرر شناور: بهترین قیمتِ موافق را نگه می‌داریم (هرگز عقب‌گرد نمی‌کند)
            entry = _f(trade.get("entry_price"))
            side = str(trade.get("side") or "LONG")
            best = _f(trade.get("best_price"))
            better = (
                entry is not None
                and (best is None
                     or (side == "LONG" and price > best)
                     or (side == "SHORT" and price < best))
            )
            if better:
                trade["best_price"] = float(price)
                try:
                    self.db.bx_update_trade(int(trade.get("id") or 0), {"best_price": float(price)})
                except Exception:
                    pass
            # فاز مدیریت خروج ۶.۵ ساعت (جلوگیری از funding): SL را فقط به سربه‌سر سفت کن
            entry_ts = _f(trade.get("entry_ts")) or 0.0
            if entry and entry_ts > 0 and (ts - entry_ts) >= HOLD_MANAGEMENT_SEC:
                fav_pct = ((price / entry) - 1.0) * 100.0 if side == "LONG" else ((entry / price) - 1.0) * 100.0
                if fav_pct >= (WHALE_DEFENSE_RT_FEE_PCT + WHALE_DEFENSE_SAFETY_MARGIN_PCT):
                    be_sl = self.break_even_stop(entry, side)
                    new_sl = self.tighten_stop_only(_f(trade.get("sl_price")), be_sl, side)
                    if trade.get("sl_price") is None or abs(new_sl - float(trade["sl_price"])) > 1e-12:
                        trade["sl_price"] = new_sl
                        try:
                            self.db.bx_update_trade(int(trade.get("id") or 0), {"sl_price": new_sl})
                        except Exception:
                            pass
            reason = self._exit_reason(trade, price, ts, settings=st)
            if reason:
                closed.append(self.close_trade(trade, float(price), float(ts), reason))
        return closed

    def _exit_reason(
        self,
        trade: dict[str, Any],
        price: float,
        ts: float,
        settings: dict[str, Any] | None = None,
    ) -> str | None:
        """TP با «لمس کافی نیست» (confirm bps)؛ SL لمسی (توقفی)؛ سپس مهلت."""
        st = settings or self._settings()
        side = str(trade.get("side") or "LONG")
        tp = _f(trade.get("tp_price"))
        sl = _f(trade.get("sl_price"))
        entry = _f(trade.get("entry_price"))
        best = _f(trade.get("best_price")) or entry
        entry_ts = _f(trade.get("entry_ts")) or 0.0
        max_hold = _f(trade.get("max_hold_sec")) or 0.0
        confirm = max(0.0, _f(st.get("bx_fill_confirm_bps"), 2.0) or 0.0) / 10_000.0

        # «شکستِ ناموفق» فقط برای الگوی فشردگی-شکست: بازگشت قیمت داخل محدودهٔ
        # قبل از شکست = خودِ پیش‌فرض الگو مرده — خروج زودتر از حد ضرر (کم‌ضررتر).
        if str(trade.get("pattern_key") or "") == "BX_BREAKOUT_COMPRESSION":
            evidence: dict[str, Any] = {}
            try:
                evidence = json.loads(str(trade.get("evidence") or "{}") or "{}")
            except Exception:
                evidence = {}
            range_hi = _f(evidence.get("range_hi"))
            range_lo = _f(evidence.get("range_lo"))
            if side == "LONG" and range_hi is not None and price < range_hi:
                return EXIT_PATTERN_FAIL
            if side == "SHORT" and range_lo is not None and price > range_lo:
                return EXIT_PATTERN_FAIL

        # حد ضرر شناور: پس از فعال‌سازی، SL فقط سفت‌تر می‌شود (هرگز شل نمی‌شود)
        trailing_on = bool(int(st.get("bx_trailing_enabled", 1) or 0))
        activate_pct = max(0.0, _f(st.get("bx_trail_activate_pct"), 0.4) or 0.0)
        dist_pct = max(0.05, _f(st.get("bx_trail_distance_pct"), 0.3) or 0.0)
        trail_sl: float | None = None
        if trailing_on and entry and best and entry > 0:
            favorable_pct = ((best / entry) - 1.0) * 100.0 if side == "LONG" else ((entry / best) - 1.0) * 100.0
            if favorable_pct >= activate_pct:
                trail_sl = best * (1.0 - dist_pct / 100.0) if side == "LONG" \
                    else best * (1.0 + dist_pct / 100.0)

        if side == "LONG":
            if tp is not None and price >= tp * (1.0 + confirm):
                return EXIT_TP
            if trail_sl is not None and price <= trail_sl:
                return EXIT_TRAILING_STOP
            if sl is not None and price <= sl:
                return EXIT_SL
        else:
            if tp is not None and price <= tp * (1.0 - confirm):
                return EXIT_TP
            if trail_sl is not None and price >= trail_sl:
                return EXIT_TRAILING_STOP
            if sl is not None and price >= sl:
                return EXIT_SL
        if max_hold > 0 and entry_ts > 0 and ts - entry_ts >= min(max_hold, MAX_HOLD_HARD_SEC):
            return EXIT_TIME_LIMIT
        if entry_ts > 0 and ts - entry_ts >= MAX_HOLD_HARD_SEC:
            return EXIT_TIME_LIMIT
        return None

    def close_trade(self, trade: dict[str, Any], exit_price: float, exit_ts: float, reason: str) -> int:
        """بستن معامله: پرشدن خروج واقع‌بینانه، کارمزد دو سمت (maker برای TP)، کیفِ همان دفتر."""
        settings = self._settings()
        reason = normalize_exit_reason(reason)
        trade_id = int(trade.get("id") or 0)
        side = str(trade.get("side") or "LONG")
        direction = 1.0 if side == "LONG" else -1.0
        entry = _f(trade.get("entry_price")) or 0.0
        qty = _f(trade.get("qty")) or 0.0
        position = _f(trade.get("position_usdt")) or 0.0
        leverage = _f(trade.get("leverage")) or 1.0
        wallet = str(trade.get("wallet_id") or WALLET_ENS).upper()

        quote = self.last_quote(str(trade.get("symbol") or "").upper()) or {}
        # خروجِ TP = سفارش لیمیت در سطح TP (بدون لغزش اضافه)؛ بقیه = خروج بازاریِ محافظه‌کارانه
        if reason == EXIT_TP and _f(trade.get("tp_price")):
            exit_fill = float(_f(trade.get("tp_price")) or 0.0)
            fee_exit_pct = max(0.0, _f(settings.get("bx_maker_fee_pct"), 0.02) or 0.0)
        else:
            exit_fill = self.fill_price(
                float(exit_price), self._exit_action(side), settings, quote.get("spread_pct"),
            )
            fee_exit_pct = max(0.0, _f(settings.get("bx_taker_fee_pct"), 0.06) or 0.0)

        gross = (exit_fill - entry) * qty * direction
        entry_fee = _f(trade.get("entry_fee"))
        if entry_fee is None:
            fee_taker = max(0.0, _f(settings.get("bx_taker_fee_pct"), 0.06) or 0.0)
            entry_fee = (position * leverage) * fee_taker / 100.0
        exit_fee = (exit_fill * qty) * fee_exit_pct / 100.0
        fee = float(entry_fee) + float(exit_fee)
        net = gross - fee
        outcome = "WIN" if net > 0 else ("LOSS" if net < 0 else "FLAT")

        self.db.bx_update_trade(trade_id, {
            "status": "CLOSED", "exit_ts": float(exit_ts), "exit_price": float(exit_fill),
            "exit_reason": str(reason), "gross_pnl": gross, "fee": fee, "net_pnl": net,
            "outcome": outcome, "closed_at": self._now(),
            "entry_fee": float(entry_fee), "exit_fee": float(exit_fee),
        })
        self.db.bx_update_wallet_after_close(net, fee, outcome, wallet_id=wallet)
        # نتیجهٔ معتبر و بسته‌شده → ورودیِ یادگیری وزن Brain_C (بدون نگاه به آینده)
        self.learn_brain_c_weights()
        closed_row = dict(trade)
        closed_row.update({
            "status": "CLOSED", "exit_price": float(exit_fill), "exit_reason": str(reason),
            "outcome": outcome, "net_pnl": net, "fee": fee, "closed_at": self._now(),
            "wallet_id": wallet,
        })
        # مالکیت یادگیری: کیف B3 → وزن‌های مغز ۳ (فقط خودش)؛ کیف ENS → تحلیل مغز ۴
        hook = getattr(self, "on_wallet_trade_closed", None)
        if hook is not None:
            try:
                hook(closed_row)
            except Exception:
                pass
        return trade_id

    # ==== یادگیری وزن Brain_C از outcome های مستقل بیت‌یونیکس ====

    def learn_brain_c_weights(self, apply_fn: Callable[[dict[str, float], str], None] | None = None) -> dict[str, Any] | None:
        """اصلاح وزن‌های معیارهای Brain_C از نتایج بسته‌شدهٔ همین کیف — محافظت‌شده در برابر Overfitting.

        قاعده: وزن‌ها فقط وقتی تغییر می‌کنند که (۱) حداقل `bx_weight_min_samples` معاملهٔ
        بستهٔ معتبر داشته باشیم، (۲) از آخرین اصلاح دسته‌ای `bx_weight_min_batch_weight`
        گذشته باشد، (۳) تفکیک معیار بین برد/باخت از `bx_weight_min_abs_diff` بیشتر باشد.
        گام تغییر هر وزن حداکثر `bx_weight_max_step_pct` درصد؛ همهٔ وزن‌ها نرمال (جمع=۱)؛
        هر تغییر با علت/قبلی/جدید/منبع/تعداد نمونه + **شواهدِ معاملات همان دسته (evidence)**
        در bx_weight_log ثبت می‌شود — یادگیری فقط از معاملات بسته/بالغ، هرگز از آینده.
        """
        settings = self._settings()
        min_n = int(settings.get("bx_weight_min_samples", 20) or 20)
        min_batch = int(settings.get("bx_weight_min_batch_weight", 12) or 12)
        max_step = float(settings.get("bx_weight_max_step_pct", 10.0) or 10.0) / 100.0
        alpha = float(settings.get("bx_weight_alpha", 0.25) or 0.25)
        min_diff = float(settings.get("bx_weight_min_abs_diff", 0.05) or 0.05)

        closed = self.db.bx_get_all_trades(status="CLOSED")
        valid = [
            t for t in closed
            if t.get("quality") == "OK"
            and t.get("outcome") in ("WIN", "LOSS")
            and normalize_exit_reason(t.get("exit_reason")) not in DEFENSIVE_EXIT_REASONS
        ]
        if len(valid) < min_n:
            return None
        last_change_ts = self.db.bx_last_weight_change_ts()
        batch = [t for t in valid if float(t.get("closed_at") or 0.0) > float(last_change_ts or 0.0)]
        if len(batch) < min_batch:
            return None

        wins = [t for t in valid if t.get("outcome") == "WIN"]
        losses = [t for t in valid if t.get("outcome") == "LOSS"]
        if len(wins) < 3 or len(losses) < 3:
            return None

        def _crit_mean(rows: list[dict], name: str) -> float | None:
            vals = []
            for t in rows:
                try:
                    crit = json.loads(t.get("criteria_json") or "{}")
                except (TypeError, ValueError):
                    continue
                v = _f((crit.get("details") or crit).get(name))
                if v is not None:
                    vals.append(v)
            return sum(vals) / len(vals) if len(vals) >= 3 else None

        current = {
            name: float(settings.get(key, 0.0) or 0.0)
            for name, key in CRITERIA_SETTING_KEYS.items()
        }
        total = sum(current.values()) or 1.0
        current = {k: v / total for k, v in current.items()}

        # شواهد: دقیقاً کدام معامله‌ها باعث تغییر شدند + میانگین‌های برد/باخت هر معیار
        evidence = {
            "trade_ids": [int(t.get("id") or 0) for t in valid][:50],
            "n_win": len(wins), "n_loss": len(losses),
            "batch_n": len(batch),
            "batch_from_ts": min((float(t.get("closed_at") or 0.0) for t in batch), default=0.0),
            "batch_to_ts": max((float(t.get("closed_at") or 0.0) for t in batch), default=0.0),
            "means_win": {n: _crit_mean(wins, n) for n in CRITERIA_NAMES},
            "means_loss": {n: _crit_mean(losses, n) for n in CRITERIA_NAMES},
            "lookahead": "none: matured closed trades only",
        }

        proposed = dict(current)
        changes = []
        for name in CRITERIA_NAMES:
            win_mean = _crit_mean(wins, name)
            loss_mean = _crit_mean(losses, name)
            if win_mean is None or loss_mean is None:
                continue
            diff = win_mean - loss_mean
            if abs(diff) < min_diff:
                continue
            step = max(-max_step, min(max_step, alpha * diff))
            old = current[name]
            new = max(0.02, min(0.8, old * (1.0 + step)))
            if abs(new - old) > 1e-9:
                proposed[name] = new
                changes.append({
                    "criterion": name, "old_value": round(old, 6), "new_value": round(new, 6),
                    "reason": (f"outcome-conditional criterion mean: win={win_mean:.3f} "
                               f"loss={loss_mean:.3f} diff={diff:+.3f} step={step:+.3f}"),
                    "sample_n": len(valid),
                })
        if not changes:
            return None

        norm = sum(proposed.values()) or 1.0
        final = {k: v / norm for k, v in proposed.items()}
        now = self._now()
        evidence_json = json.dumps(evidence, ensure_ascii=False, default=str)
        for change in changes:
            name = change["criterion"]
            change["new_value"] = round(final[name], 6)
            change["ts"] = now
            change["source"] = "bitunix_virtual_outcomes"
            change["evidence"] = evidence_json
        # اعمال: تنظیمات (پایدار) + ثبت تاریخچه
        for name, key in CRITERIA_SETTING_KEYS.items():
            self.db.set_setting(key, round(final[name], 6))
        for change in changes:
            self.db.bx_log_weight_change(change)
        apply = apply_fn or self.weights_apply
        if apply is not None:
            apply(final, "bitunix_virtual_outcomes")
        return {"applied_at": now, "weights": final, "changes": changes, "evidence": evidence}

    # ==== خواندنی‌ها برای API/داشبورد ====

    def quote_history(self, symbol: str, limit: int = 500) -> list[dict[str, Any]]:
        """آخرین مظنه‌های واقعی بیت‌یونیکس برای رسم چارت زنده (حداکثر `limit` نقطه)."""
        rows = list(self._quote_history.get(str(symbol or "").upper(), ()))
        return rows[-max(1, int(limit)):]

    def _ens_breakdown(self) -> dict[str, dict[str, Any]]:
        """Split closed ENS trades into clean (single/multi_same) vs flagged (conflict/weak)."""
        buckets: dict[str, list[dict[str, Any]]] = {"clean": [], "flagged": [], "other": []}
        for t in self.db.bx_get_trades(limit=500, status="CLOSED", wallet_id=WALLET_ENS):
            ag = str(t.get("agreement_type") or "").lower()
            if ag in ("single", "multi_same"):
                buckets["clean"].append(t)
            elif ag in ("conflict_recorded", "weak_recorded"):
                buckets["flagged"].append(t)
            else:
                buckets["other"].append(t)
        out: dict[str, dict[str, Any]] = {}
        for k, rows in buckets.items():
            n = len(rows)
            wins = sum(1 for r in rows if float(r.get("net_pnl") or 0.0) > 0.0)
            net = sum(float(r.get("net_pnl") or 0.0) for r in rows)
            fee = sum(float(r.get("fee") or 0.0) for r in rows)
            out[k] = {
                "n": n,
                "wins": wins,
                "win_rate_pct": round((wins / n * 100.0) if n else 0.0, 1),
                "net_pnl": round(net, 4),
                "fee": round(fee, 4),
            }
        return out

    def _fee_comparison(self) -> dict[str, dict[str, Any]]:
        """Read-only comparison: actual net_pnl vs estimated Maker RT fee (2 * maker_fee_pct)."""
        settings = self._settings()
        maker_rt_pct = 2.0 * float(settings.get("bx_maker_fee_pct", 0.02) or 0.02)
        out: dict[str, dict[str, Any]] = {}
        for wid in (WALLET_B3, WALLET_ENS):
            rows = self.db.bx_get_trades(limit=500, status="CLOSED", wallet_id=wid)
            n = len(rows)
            gross = sum(float(r.get("gross_pnl") or 0.0) for r in rows)
            actual_fee = sum(float(r.get("fee") or 0.0) for r in rows)
            actual_net = sum(float(r.get("net_pnl") or 0.0) for r in rows)
            maker_fee = sum(
                (float(r.get("position_usdt") or 0.0) * float(r.get("leverage") or 0.0)) * (maker_rt_pct / 100.0)
                for r in rows
            )
            out[wid] = {
                "n": n,
                "gross_pnl": round(gross, 4),
                "actual_fee": round(actual_fee, 4),
                "actual_net_pnl": round(actual_net, 4),
                "est_maker_fee": round(maker_fee, 4),
                "est_maker_net_pnl": round(gross - maker_fee, 4),
                "est_fee_saved": round(actual_fee - maker_fee, 4),
            }
        return out

    def _sl_slippage_summary(self) -> dict[str, dict[str, Any]]:
        """Read-only diagnostic: actual EXIT_SL fill vs configured sl_price (%)."""
        out: dict[str, dict[str, Any]] = {}
        for wid in (WALLET_B3, WALLET_ENS):
            rows = self.db.bx_get_trades(limit=500, status="CLOSED", wallet_id=wid)
            sl_gaps: list[float] = []
            gapped_gt_05bps = 0
            for r in rows:
                if str(r.get("exit_reason") or "").upper() != "EXIT_SL":
                    continue
                ep = float(r.get("entry_price") or 0.0)
                slp = float(r.get("sl_price") or 0.0)
                xp = float(r.get("exit_price") or 0.0)
                if ep <= 0 or slp <= 0 or xp <= 0:
                    continue
                side = str(r.get("side") or "").upper()
                # Positive value = exited worse than sl_price (adverse gap/slippage)
                gap_pct = ((slp - xp) / ep * 100.0) if side == "LONG" else ((xp - slp) / ep * 100.0)
                sl_gaps.append(gap_pct)
                if gap_pct > 0.05:
                    gapped_gt_05bps += 1
            out[wid] = {
                "n_exit_sl": len(sl_gaps),
                "n_gapped_gt_05bps": gapped_gt_05bps,
                "avg_sl_slippage_pct": round(sum(sl_gaps) / len(sl_gaps), 4) if sl_gaps else 0.0,
                "worst_sl_slippage_pct": round(max(sl_gaps), 4) if sl_gaps else 0.0,
            }
        return out

    def overview(self) -> dict[str, Any]:
        settings = self._settings()
        wallets = self.db.bx_get_wallets()
        from .settings import DEFAULT_SETTINGS as _DS
        return {
            "enabled": bool(int(settings.get("bx_enabled", 1) or 0)),
            "wallets": wallets,
            "wallet": next((w for w in wallets if w.get("wallet_id") == WALLET_ENS), (wallets[0] if wallets else {})),
            "per_brain": self.db.bx_performance_by_brain(),
            "ens_breakdown": self._ens_breakdown(),
            "fee_comparison": self._fee_comparison(),
            "sl_slippage_summary": self._sl_slippage_summary(),
            "weights": {
                name: round(float(settings.get(key) if settings.get(key) is not None else _DS.get(key, 0.0)), 6)
                for name, key in CRITERIA_SETTING_KEYS.items()
            },
            "params": {
                "position_usdt": settings.get("bx_position_usdt"),
                "leverage": settings.get("bx_leverage"),
                "taker_fee_pct": settings.get("bx_taker_fee_pct"),
                "maker_fee_pct": settings.get("bx_maker_fee_pct"),
                "tp_pct": settings.get("bx_tp_pct"),
                "sl_pct": settings.get("bx_sl_pct"),
                "max_hold_sec": settings.get("bx_max_hold_sec"),
                "b3_max_hold_sec": settings.get("bx_b3_max_hold_sec"),
                "stale_quote_sec": settings.get("bx_stale_quote_sec"),
                "fill_model": settings.get("bx_fill_model"),
                "assumed_spread_pct": settings.get("bx_assumed_spread_pct"),
                "slippage_pct": settings.get("bx_slippage_pct"),
                "fill_confirm_bps": settings.get("bx_fill_confirm_bps"),
                "trailing_enabled": settings.get("bx_trailing_enabled"),
                "trail_activate_pct": settings.get("bx_trail_activate_pct"),
                "trail_distance_pct": settings.get("bx_trail_distance_pct"),
            },
            "b4": {k: settings.get(k) for k in B4_SETTING_KEYS},
            "quotes": {
                sym: {
                    "price": q.get("price"),
                    "spread_pct": q.get("spread_pct"),
                    "age_sec": round(self._now() - float(q.get("ts") or 0.0), 1),
                }
                for sym, q in self._last_quote.items()
            },
        }
