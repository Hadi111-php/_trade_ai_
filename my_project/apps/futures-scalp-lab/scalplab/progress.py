"""Small standard-library heartbeat helper for long-running/backtest loops."""
from __future__ import annotations

from datetime import datetime
import time
from typing import Optional


class ProgressHeartbeat:
    def __init__(self, every: int = 100, seconds: float = 5.0):
        self.every = max(1, int(every))
        self.seconds = max(0.1, float(seconds))
        self.last_count = 0
        self.last_time = time.monotonic()

    def update(self, processed: int, total: Optional[int], price: Optional[float],
               signals: int, source: str, force: bool = False) -> None:
        now = time.monotonic()
        if not force and processed - self.last_count < self.every and \
                now - self.last_time < self.seconds:
            return
        stamp = datetime.now().astimezone().strftime("%H:%M:%S")
        count = f"{processed}/{total}" if total is not None else str(processed)
        price_text = f"{price:.8g}" if price is not None else "n/a"
        print(f"[{stamp} | bars={count} | price={price_text} | "
              f"signals={signals} | source={source}]", flush=True)
        self.last_count = processed
        self.last_time = now
