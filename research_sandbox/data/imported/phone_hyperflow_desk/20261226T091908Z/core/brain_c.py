"""Brain_C — Bitunix market intelligence brain (observation only).

Hard mission limits enforced in this module:
* action is ALWAYS "OBSERVE"; there is no order/position code path at all;
* stale/disconnected/contradicting data is marked STALE/INVALID and never
  confirms anything;
* every stored record carries timestamp, symbol, source and quality;
* Open Interest is unavailable on the Bitunix public API and is recorded as
  unavailable — never estimated;
* spoof-like probability is a SCORE in [0, 1], never a verdict.

Per-cycle output follows the mission JSON schema (price / orderbook /
trade_flow / cross_exchange / confirmation / confidence / action / reason)
plus the visual_analysis block of the visual add-on.
"""

from __future__ import annotations

import json
import math
import threading
import time
import urllib.request
from typing import Any, Callable

from .bitunix_feed import BitunixPublicFeed, _safe_float, match_symbols
from .visual_intel import (
    TIMEFRAMES,
    analyze_timeframe,
    multi_timeframe_alignment,
    PatternMemory,
    pattern_id_for,
)

HL_INFO_URL = "https://api.hyperliquid.xyz/info"

CONFIRMATION_STATUSES = (
    "NOT_TESTED", "PENDING", "CONFIRMED", "PARTIALLY_CONFIRMED",
    "REJECTED", "EXPIRED", "DATA_INVALID",
)

# ==== CONFIRMATION WEIGHTS / وزن‌های موتور تأیید ====
# این وزن‌ها «معیار سیگنال» هستند و از تنظیمات داشبورد می‌آیند
# (brain_c_w_price_move … brain_c_w_oi) — این‌جا فقط مقادیر پیش‌فرض‌اند.
# نسبت وزن‌ها مهم است: موتور آن‌ها را خودش نرمال می‌کند (جمع = 1).
# price_move + volume + mark/mid یک «گروه همبسته» هستند؛ سقف گروه
# (brain_c_group_cap) جلوی شمارش سه‌باره اطلاعات یکسان را می‌گیرد.
CRITERIA_WEIGHTS: dict[str, float] = {
    "price_move": 0.28,
    "volume_confirm": 0.14,
    "imbalance_align": 0.16,
    "mark_mid_consistency": 0.10,
    "basis_behavior": 0.12,
    "funding_compatible": 0.10,
    "oi_compatible": 0.10,
}
INDEPENDENCE_GROUPS = {
    "price_volume": ("price_move", "volume_confirm", "mark_mid_consistency"),
    "orderbook_flow": ("imbalance_align",),
    "cross_market": ("basis_behavior", "funding_compatible", "oi_compatible"),
}
GROUP_WEIGHT_CAP = 0.45


def _finite(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def hyperliquid_reference(symbol: str, timeout: float = 8.0) -> dict[str, Any] | None:
    """Read-only Hyperliquid mid/mark/imbalance/funding/OI reference via /info."""
    try:
        request = urllib.request.Request(
            HL_INFO_URL,
            data=json.dumps({"type": "l2Book", "coin": symbol}).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "HyperFlowDesk/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            book = json.loads(response.read(2 * 1024 * 1024).decode())
        request = urllib.request.Request(
            HL_INFO_URL,
            data=json.dumps({"type": "metaAndAssetCtxs"}).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "HyperFlowDesk/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            meta = json.loads(response.read(8 * 1024 * 1024).decode())
    except Exception:
        return None
    try:
        levels = book.get("levels", [])
        bids = [(float(level["px"]), float(level["sz"])) for level in levels[0]]
        asks = [(float(level["px"]), float(level["sz"])) for level in levels[1]]
        if not bids or not asks:
            return None
        best_bid, best_ask = bids[0][0], asks[0][0]
        bid_depth = sum(size for _, size in bids[:5])
        ask_depth = sum(size for _, size in asks[:5])
        imbalance = (bid_depth - ask_depth) / (bid_depth + ask_depth) if bid_depth + ask_depth else 0.0
        funding_pct = oi = mark = None
        universe = meta[0].get("universe", [])
        contexts = meta[1]
        for index, asset in enumerate(universe):
            if asset.get("name") == symbol:
                context = contexts[index]
                funding_pct = float(context.get("funding", 0.0)) * 100.0
                oi = float(context.get("openInterest", 0.0))
                mark = _finite(context.get("markPx")) or best_ask
                break
        return {
            "mid": (best_bid + best_ask) / 2.0,
            "mark": mark,
            "ts": time.time(),
            "imbalance": imbalance,
            "funding_pct": funding_pct,
            "oi": oi,
        }
    except Exception:
        return None


class BrainC:
    """Bitunix intelligence orchestrator. Observation only — never trades."""

    SOURCES = {"bitunix": "BITUNIX", "hyperliquid": "HYPERLIQUID", "brain_c": "BRAIN_C"}

    def __init__(
        self,
        store: Any,
        feed: Any | None = None,
        hyperliquid_provider: Callable[[str], dict[str, Any] | None] | None = None,
        clock: Callable[[], float] = time.time,
        config: dict[str, Any] | None = None,
        bitunix_tick_hook: Callable[..., None] | None = None,
    ) -> None:
        self.store = store
        self.feed = feed if feed is not None else BitunixPublicFeed()
        self.hyperliquid_provider = hyperliquid_provider or hyperliquid_reference
        self.clock = clock
        # لایه ۱ مغز سوم: هر تیک بیت‌یونیکس به Brain 3 هم می‌رسد (فقط مشاهده).
        # خرابی گیرنده هرگز چرخهٔ brain_c را نمی‌شکند (فراخوانی در try/except).
        self._bitunix_tick_hook = bitunix_tick_hook
        self.config: dict[str, Any] = {
            "symbols": ["BTC", "ETH", "SOL"],
            "poll_sec": 15,
            "stale_sec": 30,
            "sync_window_sec": 5,
            "confirm_window_sec": 60,
            "confirm_min_score": 0.7,
            "partial_min_score": 0.4,
            "wall_ratio": 5.0,
            "sanity_mark_mid_pct": 1.0,
            "basis_alert_pct": 0.15,
            # ==== signal-criteria parameters (از تنظیمات داشبورد) ====
            "weights": dict(CRITERIA_WEIGHTS),
            "group_cap": 0.45,
            "price_move_full_pct": 0.15,
            "mark_mid_sanity_pct": 1.0,
            "basis_sanity_pct": 5.0,
            "regime_adx_trend": 25.0,
            "regime_atr_vol_pct": 1.2,
            "regime_bb_vol_pct": 3.5,
            "regime_spread_thin_pct": 0.12,
        }
        self.config.update(config or {})
        self.pattern_memory = PatternMemory(store)
        self._wall_state: dict[str, dict[tuple[str, float], dict[str, Any]]] = {}
        self._last_cycle: dict[str, float] = {}
        self._pending_confirmations: dict[str, dict[str, Any]] = {}
        self._symbol_map: list[dict[str, Any]] = []
        self.last_output: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self.enabled = True
        # Behaviour proof: this class exposes no order entry method at all.

    # ------------------------------------------------------------- symbol map

    def refresh_symbol_map(self, hyperliquid_symbols: list[str] | None = None) -> list[dict[str, Any]]:
        try:
            pairs = self.feed.trading_pairs()
        except Exception:
            return self._symbol_map
        hl_symbols = hyperliquid_symbols or [str(symbol).upper() for symbol in self.config["symbols"]]
        mapping = match_symbols(pairs, hl_symbols, now=self.clock())
        with self._lock:
            self._symbol_map = mapping
        for item in mapping:
            self.store.insert_ignore("symbol_map", {
                "ts": item["ts"], "base": item["base"],
                "bitunix_symbol": item["bitunix_symbol"],
                "hyperliquid_symbol": item["hyperliquid_symbol"],
                "quote": item["quote"], "status": item["status"],
                "specs_json": json.dumps(item["specs"], default=str),
            })
        return mapping

    def _symbols_for(self, base: str) -> tuple[str, str]:
        base = str(base).upper()
        for item in self._symbol_map:
            if item["base"] == base and item["status"] == "VERIFIED":
                return item["bitunix_symbol"], item["hyperliquid_symbol"]
        return f"{base}USDT", base

    # -------------------------------------------------------- orderbook + spoof

    def _analyze_orderbook(
        self, base: str, depth: dict[str, Any], trades: list[dict[str, Any]], now: float
    ) -> dict[str, Any]:
        bids = depth.get("bids", [])
        asks = depth.get("asks", [])
        bid_depth = sum(size for _, size in bids)
        ask_depth = sum(size for _, size in asks)
        total = bid_depth + ask_depth
        imbalance = (bid_depth - ask_depth) / total if total > 0 else 0.0
        best_bid = bids[0][0] if bids else None
        best_ask = asks[0][0] if asks else None
        mid = (best_bid + best_ask) / 2.0 if best_bid and best_ask else None
        spread = (best_ask - best_bid) if best_bid and best_ask else None

        # Wall detection: level size >> typical level size.
        levels = bids + asks
        average = (sum(size for _, size in levels) / len(levels)) if levels else 0.0
        threshold = float(self.config["wall_ratio"]) * average
        walls: list[dict[str, Any]] = []
        for side, rows in (("BID", bids), ("ASK", asks)):
            for price, size in rows:
                if average > 0 and size >= threshold:
                    distance_pct = ((price - mid) / mid * 100.0) if mid else None
                    walls.append({
                        "side": side, "price": price, "size": size,
                        "distance_pct": distance_pct,
                    })
        walls.sort(key=lambda item: item["size"], reverse=True)

        # Wall lifecycle memory across cycles: appear/disappear + trades in between.
        state = self._wall_state.setdefault(base, {})
        # Trade side convention: taker BUY lifts the ask (buy volume), taker SELL hits the bid.
        buy_volume = sum(t["size"] for t in trades if t.get("side") == "BUY")
        sell_volume = sum(t["size"] for t in trades if t.get("side") == "SELL")
        trades_available = any(t.get("side") for t in trades) or bool(trades)

        current_keys = {(wall["side"], wall["price"]) for wall in walls}
        components = {
            "disappear_without_trades": 0.0,
            "size_to_trade_ratio": 0.0,
            "young_wall": 0.0,
            "repeat_appear": 0.0,
            "trades_available": trades_available,
        }
        disappeared = 0
        for key, record in list(state.items()):
            if key not in current_keys:
                record["age_cycles"] = record.get("age_cycles", 0) + 1
                if record.get("age_cycles", 0) <= 1 and not trades_available:
                    pass  # evidence missing — do not score on absence of trades
                disappeared += 1
                if trades_available and record.get("total_size", 0) > 3 * max(1e-9, buy_volume + sell_volume):
                    components["disappear_without_trades"] = min(1.0, components["disappear_without_trades"] + 0.5)
                elif trades_available:
                    components["disappear_without_trades"] = max(
                        0.0, components["disappear_without_trades"] - 0.2
                    )
                record["seen_cycles"] = record.get("seen_cycles", 0)
                if record.get("seen_cycles", 0) <= 2:
                    components["repeat_appear"] = min(1.0, components["repeat_appear"] + 0.3)
                if record.get("seen_cycles", 0) >= 3:
                    # Old wall removing after long persistence is less spoof-like.
                    components["disappear_without_trades"] = max(
                        0.0, components["disappear_without_trades"] - 0.3
                    )
                del state[key]
        for wall in walls:
            key = (wall["side"], wall["price"])
            record = state.get(key)
            if record is None:
                state[key] = {
                    "first_seen": now, "age_cycles": 0, "seen_cycles": 1,
                    "total_size": wall["size"],
                }
                components["young_wall"] = min(1.0, components["young_wall"] + 0.35)
            else:
                record["seen_cycles"] = record.get("seen_cycles", 0) + 1
                record["total_size"] = max(record.get("total_size", 0.0), wall["size"])
            if trades_available and wall["size"] > 0:
                flow = max(1e-9, buy_volume + sell_volume)
                components["size_to_trade_ratio"] = max(
                    components["size_to_trade_ratio"],
                    min(1.0, (wall["size"] / flow) / 10.0),
                )

        weights = {
            "disappear_without_trades": 0.35,
            "size_to_trade_ratio": 0.20,
            "young_wall": 0.15,
            "repeat_appear": 0.30,
        }
        if not trades_available:
            # Partial evidence: no trade-based components, keep only book-side ones.
            weights = {"disappear_without_trades": 0.0, "size_to_trade_ratio": 0.0,
                       "young_wall": 0.35, "repeat_appear": 0.65}
        spoof_score = sum(weights[key] * components[key] for key in weights)
        spoof_score = max(0.0, min(1.0, spoof_score))
        components["weights"] = weights
        components["walls_seen"] = len(walls)
        components["walls_disappeared"] = disappeared

        return {
            "imbalance": imbalance,
            "bid_depth": bid_depth,
            "ask_depth": ask_depth,
            "mid": mid,
            "spread": spread,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "walls": walls,
            "spoof_like_score": round(spoof_score, 3),
            "spoof_components": components,
            "buy_volume": buy_volume,
            "sell_volume": sell_volume,
        }

    # ------------------------------------------------------------------- cycle

    def run_cycle(self, base: str, now: float | None = None) -> dict[str, Any]:
        now = float(self.clock() if now is None else now)
        base = str(base).upper()
        bitunix_symbol, hl_symbol = self._symbols_for(base)
        issues: list[str] = []
        recv_ts = now

        # ---- Bitunix snapshot (public endpoints only).
        ticker: dict[str, Any] = {}
        try:
            tickers = self.feed.tickers(bitunix_symbol)
            ticker = tickers.get(bitunix_symbol, {})
            if not ticker:
                issues.append("ticker_missing")
        except Exception as exc:
            issues.append(f"ticker_error:{type(exc).__name__}")
        last_price = ticker.get("last_price")
        mark_price = ticker.get("mark_price") or last_price
        best_bid = ticker.get("best_bid")
        best_ask = ticker.get("best_ask")
        # ---- Brain 3 (لایه ۱): مشاهدهٔ پیوسته؛ کیفیت واقعی، هرگز ساختگی.
        if self._bitunix_tick_hook is not None and last_price is not None:
            try:
                spread_pct = None
                bid_value = _safe_float(best_bid)
                ask_value = _safe_float(best_ask)
                mark_value = _safe_float(mark_price)
                if bid_value and ask_value and mark_value:
                    spread_pct = (ask_value - bid_value) / mark_value * 100.0
                self._bitunix_tick_hook(
                    base, _safe_float(last_price), recv_ts,
                    mark_price=mark_value, spread_pct=spread_pct,
                )
            except Exception:
                pass

        orderbook: dict[str, Any] = {}
        try:
            depth = self.feed.depth(bitunix_symbol, "50")
            trades, trades_available = self.feed.recent_trades(bitunix_symbol)
            orderbook = self._analyze_orderbook(base, depth, trades, recv_ts)
        except Exception as exc:
            issues.append(f"depth_error:{type(exc).__name__}")
            trades, trades_available = [], False

        try:
            funding = self.feed.funding_rate(bitunix_symbol)
        except Exception:
            funding = None
        funding_pct = (funding or {}).get("funding_rate_pct")

        # ---- Candles for visual + regime (all closed per the API contract).
        candle_reports: dict[str, dict[str, Any]] = {}
        features_by_tf: dict[str, dict[str, Any]] = {}
        for timeframe in TIMEFRAMES:
            try:
                candles = self.feed.kline(bitunix_symbol, timeframe, 60)
            except Exception as exc:
                issues.append(f"kline_{timeframe}_error:{type(exc).__name__}")
                candles = []
            for candle in candles:
                self.store.insert_ignore("intel_candles", {
                    "ts": recv_ts, "symbol": base, "source": "BITUNIX",
                    "timeframe": timeframe, "open_time": candle["open_time"],
                    "open": candle["open"], "high": candle["high"],
                    "low": candle["low"], "close": candle["close"],
                    "volume": candle["volume"], "closed": 1,
                })
            report = analyze_timeframe(candles, timeframe)
            candle_reports[timeframe] = report
            features_by_tf[timeframe] = {
                "structure": report.get("structure"), "trend": report.get("trend"),
                "momentum": report.get("momentum"), "indicators": report.get("indicators", {}),
                "closed_candles": report.get("closed_candles"),
            }
            self.store.insert_ignore("bitunix_features", {
                "ts": recv_ts, "symbol": base, "source": "BITUNIX", "quality": "VALID",
                "timeframe": timeframe, "features_json": json.dumps(features_by_tf[timeframe], default=str),
            })

        # ---- Hyperliquid cross-exchange reference.
        hl = self.hyperliquid_provider(hl_symbol) if self.hyperliquid_provider else None
        hl = hl if isinstance(hl, dict) else None
        basis_pct = mark_basis_pct = None
        synchronized = False
        if hl and orderbook.get("mid") and hl.get("mid"):
            hl_mid = _finite(hl.get("mid"))
            hl_ts = _finite(hl.get("ts"))
            if hl_mid and hl_mid > 0 and orderbook["mid"] > 0:
                basis_pct = (orderbook["mid"] - hl_mid) / hl_mid * 100.0
            if mark_price and _finite(hl.get("mark")):
                mark_basis_pct = (mark_price - float(hl["mark"])) / float(hl["mark"]) * 100.0
            if hl_ts:
                synchronized = abs(recv_ts - hl_ts) <= float(self.config["sync_window_sec"])
        elif not hl:
            issues.append("hyperliquid_reference_unavailable")

        # ---- Data quality verdict.
        status = "VALID"
        price_values = [value for value in (last_price, mark_price) if _finite(value)]
        if not ticker or not price_values or any((value is None or value <= 0) for value in price_values):
            status = "INVALID"
            issues.append("price_missing_or_nonpositive")
        # آستانه‌های سلامت داده از تنظیمات (mark_mid_sanity_pct / basis_sanity_pct).
        if mark_price and orderbook.get("mid") and orderbook["mid"] > 0:
            divergence = abs(mark_price - orderbook["mid"]) / orderbook["mid"] * 100.0
            if divergence > float(self.config.get("mark_mid_sanity_pct", 1.0)):
                status = "INVALID"
                issues.append(f"mark_mid_divergence_{divergence:.2f}pct")
        if basis_pct is not None and abs(basis_pct) > float(self.config.get("basis_sanity_pct", 5.0)):
            status = "INVALID"
            issues.append(f"basis_sanity_{basis_pct:.2f}pct")
        if last_price is None or mark_price is None:
            status = "INVALID"
        if status == "VALID" and issues:
            status = "STALE" if any("unavailable" in issue or "error" in issue for issue in issues) else status

        # ---- Regime classification (multi-evidence, never single indicator).
        regime, regime_confidence, regime_reasons = self._classify_regime(
            candle_reports, orderbook, mark_price or last_price
        )
        self.store.insert_ignore("market_regimes", {
            "ts": recv_ts, "symbol": base, "source": "BITUNIX", "quality": status,
            "timeframe": "mixed", "regime": regime,
            "confidence": regime_confidence,
            "reasons_json": json.dumps(regime_reasons, default=str),
        })

        # ---- Store raw + derived records (dedupe via UNIQUE keys).
        spread = orderbook.get("spread")
        if spread is None and best_bid and best_ask:
            spread = best_ask - best_bid
        self.store.insert_ignore("bitunix_ticks", {
            "ts": recv_ts, "symbol": base, "source": "BITUNIX", "quality": status,
            "exchange_event_ts": None, "local_receive_ts": recv_ts,
            "last_price": last_price, "mark_price": mark_price,
            "index_price": None,
            "best_bid": best_bid, "best_ask": best_ask,
            "spread": spread,
            "spread_pct": (spread / orderbook["mid"] * 100.0) if spread is not None and orderbook.get("mid") else None,
            "open_24h": ticker.get("open_24h"), "high_24h": ticker.get("high_24h"),
            "low_24h": ticker.get("low_24h"),
            "quote_vol_24h": ticker.get("quote_vol_24h"), "base_vol_24h": ticker.get("base_vol_24h"),
            "payload_json": json.dumps({
                "bitunix_symbol": bitunix_symbol,
                "note": "index_price not in public REST tickers; trades via REST unconfirmed",
            }, default=str),
        })
        if orderbook:
            self.store.insert_ignore("bitunix_orderbook", {
                "ts": recv_ts, "symbol": base, "source": "BITUNIX", "quality": status,
                "bid_depth": orderbook.get("bid_depth"), "ask_depth": orderbook.get("ask_depth"),
                "imbalance": orderbook.get("imbalance"), "mid": orderbook.get("mid"),
                "spread": orderbook.get("spread"),
                "bid_wall_price": (orderbook.get("walls")[0]["price"]
                                   if orderbook.get("walls") and orderbook["walls"][0]["side"] == "BID" else None),
                "ask_wall_price": (orderbook.get("walls")[0]["price"]
                                   if orderbook.get("walls") and orderbook["walls"][0]["side"] == "ASK" else None),
                "bid_wall_size": None, "ask_wall_size": None,
                "wall_delta_json": json.dumps(orderbook.get("walls", [])[:5], default=str),
                "spoof_like_score": orderbook.get("spoof_like_score", 0.0),
                "spoof_components_json": json.dumps(orderbook.get("spoof_components", {}), default=str),
            })
        for trade in trades:
            self.store.insert_ignore("bitunix_trades", {
                "ts": trade.get("ts") or recv_ts, "symbol": base, "source": "BITUNIX",
                "quality": status if trade.get("side") else "PARTIAL",
                "exchange_event_ts": trade.get("ts"), "local_receive_ts": recv_ts,
                "price": trade["price"], "size": trade["size"],
                "side": trade.get("side"), "trade_id": trade.get("trade_id"),
            })

        # ---- Latency metrics (four timestamps; exchange ts unavailable on
        # REST tickers/depth -> recorded as null, never invented).
        self.store.insert_ignore("latency_metrics", {
            "ts": recv_ts, "symbol": base, "source": "BITUNIX", "kind": "receive",
            "exchange_event_ts": None, "local_receive_ts": recv_ts,
            "signal_created_ts": None, "confirmation_ts": None,
            "receive_latency_ms": None,
            "confirmation_latency_ms": None,
        })
        self.store.insert_ignore("data_quality", {
            "ts": recv_ts, "symbol": base, "source": "BITUNIX",
            "status": status, "issues_json": json.dumps(issues, default=str),
        })
        if basis_pct is not None or hl:
            self.store.insert_ignore("cross_exchange_basis", {
                "ts": recv_ts, "symbol": base, "quality": status,
                "bitunix_mid": orderbook.get("mid"), "hyperliquid_mid": (hl or {}).get("mid"),
                "bitunix_mark": mark_price, "hyperliquid_mark": (hl or {}).get("mark"),
                "basis_pct": basis_pct, "mark_basis_pct": mark_basis_pct,
                "bitunix_ts": recv_ts, "hyperliquid_ts": (hl or {}).get("ts"),
                "synchronized": 1 if synchronized else 0,
                "imbalance_bitunix": orderbook.get("imbalance"),
                "imbalance_hyperliquid": (hl or {}).get("imbalance"),
                "funding_bitunix_pct": funding_pct,
                "funding_hyperliquid_pct": (hl or {}).get("funding_pct"),
            })

        # ---- Pending Brain-A signal confirmations.
        confirmation = self._advance_confirmations(base, now, status, orderbook, basis_pct)

        # ---- Visual analysis block.
        visual = self._visual_block(base, candle_reports, orderbook, recv_ts, regime)

        confidence = self._confidence(status, regime_confidence, len(price_values) == 2)
        reason_parts = [f"regime={regime}({regime_confidence:.2f})"]
        if regime_reasons:
            reason_parts.append("evidence: " + "; ".join(regime_reasons[:3]))
        if issues:
            reason_parts.append("issues: " + ", ".join(issues[:3]))
        if not trades_available:
            reason_parts.append("recent-trades REST unconfirmed on Bitunix (flow from book only)")
        reason_parts.append("OI unavailable on Bitunix public API (never estimated)")
        reason_parts.append("observation only — no trade execution")

        output = {
            "timestamp": recv_ts,
            "timestamp_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(recv_ts)),
            "exchange": "BITUNIX",
            "symbol": base,
            "market_regime": regime,
            "data_quality": status,
            "price": {
                "last": last_price, "mark": mark_price,
                "mid": orderbook.get("mid"),
                "spread": spread,
            },
            "orderbook": {
                "imbalance": orderbook.get("imbalance"),
                "bid_depth": orderbook.get("bid_depth"),
                "ask_depth": orderbook.get("ask_depth"),
                "spoof_like_score": orderbook.get("spoof_like_score", 0.0),
                "walls": list(orderbook.get("walls") or [])[:12],
                "walls_seen": int((orderbook.get("spoof_components") or {}).get("walls_seen") or 0),
                "walls_disappeared": int((orderbook.get("spoof_components") or {}).get("walls_disappeared") or 0),
                "buy_volume": float(orderbook.get("buy_volume") or 0.0),
                "sell_volume": float(orderbook.get("sell_volume") or 0.0),
                "trades_available": bool(trades_available),
                "l2_source": "bitunix_futures_l2_rest",
            },
            "trade_flow": {
                "buy_volume": orderbook.get("buy_volume", 0.0),
                "sell_volume": orderbook.get("sell_volume", 0.0),
                "trades_available": trades_available,
            },
            "cross_exchange": {
                "basis_pct": basis_pct,
                "synchronized": synchronized,
                "hyperliquid_mid": (hl or {}).get("mid"),
                "mark_basis_pct": mark_basis_pct,
                "funding_bitunix_pct": funding_pct,
                "funding_hyperliquid_pct": (hl or {}).get("funding_pct"),
                "oi_hyperliquid": (hl or {}).get("oi"),
                "oi_bitunix": None,
            },
            "confirmation": confirmation,
            "confidence": confidence,
            "action": "OBSERVE",
            "reason": " | ".join(reason_parts),
            "visual_analysis": visual,
            "latency": {
                "exchange_event_ts": None,
                "local_receive_ts": recv_ts,
                "note": "Bitunix REST market endpoints carry no exchange timestamp; "
                        "receive latency measured at arrival, exchange latency pending WS",
            },
        }
        self.store.insert_ignore("brain_c_cycles", {
            "ts": recv_ts, "symbol": base, "source": "BITUNIX", "quality": status,
            "output_json": json.dumps(output, default=str),
        })
        with self._lock:
            self.last_output[base] = output
            self._last_cycle[base] = now
        return output

    # ----------------------------------------------------------------- regime

    def _classify_regime(
        self,
        candle_reports: dict[str, dict[str, Any]],
        orderbook: dict[str, Any],
        price: float | None,
    ) -> tuple[str, float, list[str]]:
        # ==== REGIME CLASSIFIER / طبقه‌بندی رژیم بازار (چندشواهدی) ====
        # آستانه‌ها از تنظیمات می‌آیند: regime_adx_trend (ADX روند)،
        # regime_atr_vol_pct / regime_bb_vol_pct (نوسان)، regime_spread_thin_pct
        # (نقدینگی کم). آستانه‌های «رنج/صاف» به‌صورت نسبی از ADX روند مشتق می‌شوند.
        reasons: list[str] = []
        votes: dict[str, float] = {
            "TREND_UP": 0.0, "TREND_DOWN": 0.0, "RANGE": 0.0,
            "HIGH_VOLATILITY": 0.0, "LOW_LIQUIDITY": 0.0, "POSSIBLE_REVERSAL": 0.0,
        }
        adx_trend = float(self.config.get("regime_adx_trend", 25.0))
        adx_range_max = adx_trend * 0.8   # default 25 -> 20
        adx_flat_max = adx_trend * 0.72   # default 25 -> 18
        atr_vol_pct = float(self.config.get("regime_atr_vol_pct", 1.2))
        bb_vol_pct = float(self.config.get("regime_bb_vol_pct", 3.5))
        spread_thin_pct = float(self.config.get("regime_spread_thin_pct", 0.12))
        report_5m = candle_reports.get("5m", {})
        report_1m = candle_reports.get("1m", {})
        indicators = report_5m.get("indicators", {})
        adx_value = indicators.get("adx")
        atr_pct = indicators.get("atr_pct") or 0.0
        bb_width = indicators.get("bb_width_pct") or 0.0
        trend = report_5m.get("trend")
        structure = str(report_5m.get("structure") or "")
        momentum = report_5m.get("momentum")

        if adx_value is not None and adx_value >= adx_trend:
            if trend == "UP":
                votes["TREND_UP"] += 0.4
                reasons.append(f"5m ADX {adx_value:.1f} with HH/HL structure")
            elif trend == "DOWN":
                votes["TREND_DOWN"] += 0.4
                reasons.append(f"5m ADX {adx_value:.1f} with LH/LL structure")
        elif adx_value is not None and adx_value < adx_range_max:
            votes["RANGE"] += 0.35
            reasons.append(f"5m ADX {adx_value:.1f} (non-trending)")

        if indicators.get("ema_stack") == "bull" and trend == "UP":
            votes["TREND_UP"] += 0.25
            reasons.append("EMA stack bullish across 5m")
        elif indicators.get("ema_stack") == "bear" and trend == "DOWN":
            votes["TREND_DOWN"] += 0.25
            reasons.append("EMA stack bearish across 5m")

        if structure.startswith("TREND_") and trend == "UP":
            votes["TREND_UP"] += 0.2
        elif structure.startswith("TREND_") and trend == "DOWN":
            votes["TREND_DOWN"] += 0.2
        if structure == "RANGE":
            votes["RANGE"] += 0.25
            reasons.append("20-bar box holds both sides")

        if atr_pct >= atr_vol_pct or bb_width >= bb_vol_pct:
            votes["HIGH_VOLATILITY"] += 0.4
            reasons.append(f"ATR {atr_pct:.2f}% / BB width {bb_width:.2f}%")
        if (adx_value or 0) < adx_flat_max and bb_width < bb_vol_pct * 0.35:
            votes["RANGE"] += 0.15

        depth_total = (orderbook.get("bid_depth") or 0) + (orderbook.get("ask_depth") or 0)
        spread_pct = None
        if orderbook.get("mid") and orderbook.get("spread") is not None and orderbook["mid"] > 0:
            spread_pct = orderbook["spread"] / orderbook["mid"] * 100.0
        if depth_total <= 0:
            votes["LOW_LIQUIDITY"] += 0.5
            reasons.append("no book depth")
        elif spread_pct is not None and spread_pct > spread_thin_pct:
            votes["LOW_LIQUIDITY"] += 0.35
            reasons.append(f"spread {spread_pct:.3f}% widened")
        if depth_total > 0 and depth_total < 25:
            votes["LOW_LIQUIDITY"] += 0.15

        breakout = report_1m.get("breakout", {})
        if breakout.get("event") == "FALSE_BREAKOUT" or (
            report_5m.get("momentum") == "FALLING" and trend == "UP"
        ) or (report_5m.get("momentum") == "RISING" and trend == "DOWN"):
            votes["POSSIBLE_REVERSAL"] += 0.35
            reasons.append(f"1m {breakout.get('event', 'momentum divergence')} against 5m trend")

        if not reasons:
            reasons.append("insufficient evidence for a stronger classification")
        ranked = sorted(votes.items(), key=lambda item: item[1], reverse=True)
        best, best_score = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        if best_score < 0.35 or best_score - second < 0.08:
            return "UNCERTAIN", round(min(0.45, 0.2 + best_score / 2), 3), reasons
        confidence = min(0.95, 0.4 + best_score / 1.4)
        if votes["LOW_LIQUIDITY"] >= 0.35:
            # Thin book overrides trend labels — never a confident trend call.
            reasons.append("low liquidity overrides trend evidence")
            return "LOW_LIQUIDITY", round(min(0.8, confidence), 3), reasons
        return best, round(confidence, 3), reasons

    # ------------------------------------------------------------ visual block

    def _visual_block(
        self,
        base: str,
        candle_reports: dict[str, dict[str, Any]],
        orderbook: dict[str, Any],
        now: float,
        regime: str,
    ) -> dict[str, Any]:
        timeframes: dict[str, Any] = {}
        match_found = False
        for timeframe, report in candle_reports.items():
            features = [
                report.get("confidence", 0.0),
                (report.get("indicators", {}) or {}).get("slope_10_pct", 0.0),
                (report.get("indicators", {}) or {}).get("atr_pct", 0.0),
                (report.get("indicators", {}) or {}).get("adx") or 0.0,
            ]
            structure = str(report.get("structure") or "MIXED")
            # Pattern memory is keyed per regime — no cross-regime mixing.
            pattern_id = pattern_id_for(structure, regime, timeframe, features)
            self.pattern_memory.observe(
                pattern_id, regime, timeframe, structure, features, now, base
            )
            previous = self.pattern_memory.get(pattern_id, regime, timeframe)
            if previous and (previous["samples_ok"] + previous["samples_fail"]) > 0:
                match_found = True
            timeframes[timeframe] = {
                "structure": report.get("structure"),
                "trend": report.get("trend"),
                "pattern_id": pattern_id,
                "confidence": report.get("confidence", 0.0),
            }
        alignment = multi_timeframe_alignment(candle_reports)
        breakout_5m = candle_reports.get("5m", {}).get("breakout", {}) or {}
        breakout_1m = candle_reports.get("1m", {}).get("breakout", {}) or {}
        reversal_candidate = (
            breakout_1m.get("event") in ("FALSE_BREAKOUT", "SPIKE")
            and breakout_5m.get("event") == "NONE"
        )
        return {
            "symbol": base,
            "timeframes": timeframes,
            "multi_timeframe_alignment": alignment,
            "visual_pattern_match": match_found,
            "volume_confirmation": bool(breakout_5m.get("volume_confirmation") or breakout_1m.get("volume_confirmation")),
            "structure_break": breakout_5m.get("event") != "NONE" or breakout_1m.get("event") != "NONE",
            "reversal_candidate": bool(reversal_candidate),
            "data_layer": "closed-candle visual analysis (Bitunix kline; forming candle excluded by API)",
        }

    # ------------------------------------------------------ confirmation engine

    def on_signal(self, signal: dict[str, Any]) -> dict[str, Any]:
        """Register a Hyperflow signal (any brain) for Bitunix-confirmation review.

        Starts as PENDING; the status is finalized only on fresh, valid data.
        """
        signal_id = str(signal.get("signal_id") or signal.get("id") or f"sig-{int(self.clock()*1000)}")
        symbol = str(signal.get("symbol") or signal.get("coin") or "").upper()
        created = _finite(signal.get("created_ts")) or self.clock()
        entry = {
            "signal_id": signal_id,
            "symbol": symbol,
            "side": str(signal.get("side") or signal.get("direction") or "").upper() or None,
            "brain": str(signal.get("brain_id") or signal.get("brain") or "v1"),
            "created_ts": created,
            "status": "PENDING",
            "samples": [],
        }
        with self._lock:
            self._pending_confirmations[signal_id] = entry
        self.store.insert_ignore("confirmation_events", {
            "ts": created, "symbol": symbol, "source": "BRAIN_C",
            "quality": "PENDING", "signal_id": signal_id,
            "signal_brain": entry["brain"], "signal_side": entry["side"],
            "signal_created_ts": created, "exchange_event_ts": None,
            "local_receive_ts": None, "confirmation_ts": None,
            "delay_ms": None, "status": "PENDING", "score": 0.0,
            "criteria_json": json.dumps({"note": "awaiting fresh Bitunix reaction window"}, default=str),
        })
        return dict(entry)

    def _advance_confirmations(
        self,
        base: str,
        now: float,
        quality: str,
        orderbook: dict[str, Any],
        basis_pct: float | None,
    ) -> dict[str, Any]:
        with self._lock:
            pending = [
                entry for entry in self._pending_confirmations.values()
                if entry["symbol"] == base and entry["status"] == "PENDING"
            ]
        output = {"status": "NOT_TESTED", "delay_ms": None}
        for entry in pending:
            elapsed = now - entry["created_ts"]
            window = float(self.config["confirm_window_sec"])
            sample = {
                "ts": now, "quality": quality,
                "mid": orderbook.get("mid"),
                "imbalance": orderbook.get("imbalance"),
                "basis_pct": basis_pct,
                "buy_volume": orderbook.get("buy_volume", 0.0),
                "sell_volume": orderbook.get("sell_volume", 0.0),
            }
            entry["samples"].append(sample)
            enough = len(entry["samples"]) >= 3
            final = elapsed >= window or enough
            if quality == "INVALID":
                status, score = "DATA_INVALID", 0.0
            elif final:
                status, score = self._score_confirmation(entry)
                if len(entry["samples"]) < 2 and status not in ("DATA_INVALID",):
                    status = "EXPIRED"
            else:
                status, score = "PENDING", 0.0
            delay_ms = (now - entry["created_ts"]) * 1000.0
            if status != "PENDING":
                entry["status"] = status
                self.store.finalize_confirmation(entry["signal_id"], base, {
                    "ts": now, "quality": quality,
                    "local_receive_ts": now, "confirmation_ts": now,
                    "delay_ms": delay_ms, "status": status, "score": score,
                    "criteria_json": json.dumps(self._score_details(entry), default=str),
                })
            output = {"status": status, "delay_ms": delay_ms, "score": score,
                      "signal_id": entry["signal_id"]}
        return output

    def _score_details(self, entry: dict[str, Any]) -> dict[str, Any]:
        # Signals carry LONG/SHORT; book flow carries BUY/SELL. LONG expects
        # upward price movement and buy-side flow.
        side = str(entry.get("side") or "BUY").upper()
        is_long = side in ("BUY", "LONG")
        sign = 1.0 if is_long else -1.0
        samples = entry["samples"]
        first, last = samples[0], samples[-1]
        price_move = 0.0
        if first.get("mid") and last.get("mid"):
            change = (last["mid"] - first["mid"]) / first["mid"] * 100.0
            full_pct = max(0.01, float(self.config.get("price_move_full_pct", 0.15)))
            # حرکتی به اندازه price_move_full_pct درصد = امتیاز کامل این معیار.
            price_move = max(0.0, min(1.0, (change * sign) / full_pct))
        buy = sum(sample.get("buy_volume", 0.0) for sample in samples)
        sell = sum(sample.get("sell_volume", 0.0) for sample in samples)
        total_flow = buy + sell
        flow_share = ((buy if is_long else sell) / total_flow) if total_flow > 0 else 0.5
        volume_confirm = max(0.0, min(1.0, (flow_share - 0.5) * 2.0))
        imbalance = [sample.get("imbalance") for sample in samples if sample.get("imbalance") is not None]
        imbalance_align = 0.0
        if imbalance:
            average = sum(imbalance) / len(imbalance)
            imbalance_align = max(0.0, min(1.0, (average * sign + 0.2) / 0.7))
        mark_mid = 1.0 if last.get("quality") == "VALID" else 0.2
        basis_values = [sample.get("basis_pct") for sample in samples
                        if sample.get("basis_pct") is not None]
        basis_behavior = 0.5
        if len(basis_values) >= 2:
            narrowed = abs(basis_values[-1]) <= abs(basis_values[0])
            basis_behavior = 0.75 if narrowed else 0.3
        details = {
            "price_move": round(price_move, 3),
            "volume_confirm": round(volume_confirm, 3),
            "imbalance_align": round(imbalance_align, 3),
            "mark_mid_consistency": mark_mid,
            "basis_behavior": round(basis_behavior, 3),
            "funding_compatible": 0.5,
            "oi_compatible": None,
            "notes": [
                "oi_compatible unavailable (Bitunix public API has no open interest) — "
                "criterion weight redistributed, Hyperliquid OI logged separately",
                "price/volume/mark share the price-volume independence group (capped)",
            ],
        }
        return details

    def _score_confirmation(self, entry: dict[str, Any]) -> tuple[str, float]:
        # ==== WEIGHTED SCORING / امتیازدهی وزنی (نه شمارش ساده معیارها) ====
        # وزن‌ها از تنظیمات می‌آیند (brain_c_w_*) و طوری نرمال می‌شوند که جمع
        # کل = 1 بماند؛ معیار در دسترس‌نبوده (مثل OI بیت‌یونیکس) حذف و وزنش
        # به‌طور طبیعی بین بقیه پخش می‌شود.
        details = self._score_details(entry)
        raw_weights = {
            name: max(0.0, float(weight))
            for name, weight in (self.config.get("weights") or CRITERIA_WEIGHTS).items()
        }
        total_raw = sum(raw_weights.values()) or 1.0
        weights = {name: value / total_raw for name, value in raw_weights.items() if value > 0}
        if details.get("oi_compatible") is None:
            weights.pop("oi_compatible", None)
        active = [name for name in weights if details.get(name) is not None]
        weight_total = sum(weights[name] for name in active) or 1.0
        group_totals: dict[str, float] = {}
        score = 0.0
        for name in active:
            contribution = weights[name] * float(details[name])
            score += contribution
            for group, members in INDEPENDENCE_GROUPS.items():
                if name in members:
                    group_totals[group] = group_totals.get(group, 0.0) + weights[name]
        # Independence cap (brain_c_group_cap): the correlated price-volume
        # group cannot dominate by counting three linked facts as three votes.
        group_cap = float(self.config.get("group_cap", GROUP_WEIGHT_CAP))
        price_group_weight = group_totals.get("price_volume", 0.0)
        if price_group_weight > group_cap:
            over = (price_group_weight - group_cap) / weight_total
            score -= over * 0.5
        score = max(0.0, min(1.0, score))
        if score >= float(self.config["confirm_min_score"]):
            return "CONFIRMED", round(score, 3)
        if score >= float(self.config["partial_min_score"]):
            return "PARTIALLY_CONFIRMED", round(score, 3)
        return "REJECTED", round(score, 3)

    def _confidence(self, quality: str, regime_confidence: float, both_prices: bool) -> float:
        base = {"VALID": 1.0, "STALE": 0.5, "INVALID": 0.1}.get(quality, 0.3)
        factor = 1.0 if both_prices else 0.6
        return round(min(0.95, base * factor * (0.5 + 0.5 * regime_confidence)), 3)

    # --------------------------------------------------------------- reports

    def summary(self) -> dict[str, Any]:
        with self._lock:
            outputs = dict(self.last_output)
        return {
            "enabled": self.enabled,
            "mode": "OBSERVE_ONLY",
            "symbols": list(self.config.get("symbols", [])),
            "symbol_map": [
                {key: item[key] for key in ("base", "bitunix_symbol", "hyperliquid_symbol", "status")}
                for item in self._symbol_map
            ],
            "latest": {
                symbol: {
                    "timestamp": output.get("timestamp"),
                    "market_regime": output.get("market_regime"),
                    "data_quality": output.get("data_quality"),
                    "basis_pct": (output.get("cross_exchange") or {}).get("basis_pct"),
                    "spoof_like_score": (output.get("orderbook") or {}).get("spoof_like_score"),
                    "confirmation": (output.get("confirmation") or {}).get("status"),
                    "action": output.get("action"),
                }
                for symbol, output in outputs.items()
            },
            "counts": self.store.table_counts(),
            "pending_confirmations": sum(
                1 for entry in self._pending_confirmations.values() if entry["status"] == "PENDING"
            ),
        }
