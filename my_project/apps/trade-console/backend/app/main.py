from __future__ import annotations

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from . import audit, config_store, data_store, orders, trade_store
from .live import gate

app = FastAPI(title="Trade Console API", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["GET", "PUT", "POST"], allow_headers=["Content-Type"])


def _err(e: Exception) -> HTTPException:
    if isinstance(e, PermissionError):  # شامل LiveBlocked
        return HTTPException(403, str(e))
    if isinstance(e, FileNotFoundError):
        return HTTPException(404, str(e))
    return HTTPException(400, str(e))


@app.get("/api/health")
def health():
    return {"ok": True, "live_trading": False}


@app.get("/api/dashboard")
def dashboard():
    try:
        return trade_store.dashboard()
    except Exception as e:  # خطا صریح؛ داده‌ی جایگزین ساخته نمی‌شود
        raise _err(e)


@app.get("/api/settings")
def get_settings():
    return config_store.load()


@app.put("/api/settings")
def put_settings(patch: dict):
    try:
        return config_store.update(patch)
    except Exception as e:
        raise _err(e)


@app.get("/api/datasets")
def datasets():
    try:
        return {"datasets": data_store.list_datasets()}
    except Exception as e:
        raise _err(e)


@app.get("/api/candles")
def candles(exchange: str, symbol: str, interval: str = "1h",
            start_ms: int | None = None, end_ms: int | None = None, limit: int | None = Query(None, gt=0)):
    try:
        return data_store.candles(exchange, symbol, interval, start_ms, end_ms, limit)
    except Exception as e:
        raise _err(e)


@app.get("/api/paper-trades/{brain}")
def paper_trades(brain: str):
    try:
        return trade_store.paper_trades(brain)
    except Exception as e:
        raise _err(e)


@app.get("/api/brains")
def brains():
    try:
        return {"checkpoints": trade_store.checkpoints()}
    except Exception as e:
        raise _err(e)


# ---------- معامله‌ی دستی: پیش‌نمایش، سفارش مجازی، و مسیر live (بسته تا تیکت + کلید + تأیید) ----------

@app.get("/api/live/status")
def live_status():
    return {**gate.status(), "live_trading": False, "mode": "PAPER"}


@app.post("/api/orders/preview")
def order_preview(body: dict):
    try:
        return orders.preview(body)
    except Exception as e:
        raise _err(e)


@app.post("/api/orders/paper")
def order_paper(body: dict):
    try:
        return orders.record_paper(body)
    except Exception as e:
        raise _err(e)


@app.get("/api/orders/paper")
def list_paper_orders():
    return {"orders": orders.list_paper()}


@app.post("/api/orders/live")
def order_live(body: dict):
    try:
        return orders.submit_live(body)
    except Exception as e:
        raise _err(e)


@app.post("/api/kill-switch")
def kill_switch():
    """فقط روشن‌کردن توقف اضطراری. خاموش‌کردن آن از API ممکن نیست."""
    config_store.update({"live": {"kill_switch": True}})
    audit.append("KILL_SWITCH_ENGAGED", {"source": "api"})
    return {"kill_switch": True}


@app.get("/api/audit")
def audit_log(limit: int = Query(200, gt=0, le=2000)):
    return {"events": audit.read(limit), "verify": audit.verify()}
