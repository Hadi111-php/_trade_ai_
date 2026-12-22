"""اعتبارسنجی ریسک سفارش (مشترک paper و live). فقط با داده‌ی تنظیمات و ورودی سفارش."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class OrderIn:
    symbol: str
    side: str            # BUY | SELL
    order_type: str      # MARKET | LIMIT
    qty: float
    price: float
    sl: float | None
    tp: float | None
    leverage: float
    margin_mode: str     # isolated | cross
    effect: str = "GTC"  # GTC | IOC | FOK | POST_ONLY (برای LIMIT)


@dataclass
class RiskResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    notional: float = 0.0
    margin: float = 0.0
    risk_amount: float = 0.0
    risk_pct: float = 0.0
    max_risk_amount: float = 0.0


def check(o: OrderIn, wallet: dict) -> RiskResult:
    errs: list[str] = []
    eq = float(wallet["initial_equity"])  # سرمایه‌ی مبنا؛ منبع حساب واقعی هنوز پیاده‌سازی نشده
    max_risk = eq * wallet["max_risk_pct"] / 100
    if o.symbol not in ("BTCUSDT", "ETHUSDT"):
        errs.append("نماد مجاز نیست")
    if o.side not in ("BUY", "SELL"):
        errs.append("جهت نامعتبر")
    if o.order_type not in ("MARKET", "LIMIT"):
        errs.append("نوع سفارش نامعتبر")
    if o.qty <= 0 or o.price <= 0:
        errs.append("مقدار و قیمت باید مثبت باشند")
    if o.leverage <= 0 or o.leverage > wallet["leverage"]:
        errs.append(f"اهرم باید بین 0 و {wallet['leverage']} باشد")
    if o.margin_mode != wallet["margin_mode"]:
        errs.append(f"حاشیه باید {wallet['margin_mode']} باشد (طبق تنظیمات کیف‌پول)")
    if o.sl is None:
        errs.append("حد ضرر (SL) الزامی است")
    if o.tp is None:
        errs.append("حد سود (TP) الزامی است")
    if o.order_type == "LIMIT" and o.effect not in ("GTC", "IOC", "FOK", "POST_ONLY"):
        errs.append("effect نامعتبر")
    notional = o.qty * o.price
    margin = notional / max(o.leverage, 1e-9)
    if notional > eq * wallet["leverage"]:
        errs.append("حجم بیشتر از سرمایه × اهرم مجاز است")
    risk_amt = 0.0
    if o.sl is not None and o.price > 0 and o.qty > 0:
        risk_amt = o.qty * abs(o.price - o.sl)
        if o.side == "BUY" and not (o.sl < o.price):
            errs.append("برای BUY حد ضرر باید پایین‌تر از قیمت باشد")
        if o.side == "SELL" and not (o.sl > o.price):
            errs.append("برای SELL حد ضرر باید بالاتر از قیمت باشد")
        if risk_amt > max_risk:
            errs.append(f"ریسک {risk_amt:.2f} بیشتر از سقف {max_risk:.2f} USDT ({wallet['max_risk_pct']}٪) است")
    if o.tp is not None and o.price > 0:
        if o.side == "BUY" and not (o.tp > o.price):
            errs.append("برای BUY حد سود باید بالاتر از قیمت باشد")
        if o.side == "SELL" and not (o.tp < o.price):
            errs.append("برای SELL حد سود باید پایین‌تر از قیمت باشد")
    return RiskResult(ok=not errs, errors=errs, notional=notional, margin=margin, risk_amount=risk_amt,
                      risk_pct=(risk_amt / eq * 100) if eq else 0.0, max_risk_amount=max_risk)
