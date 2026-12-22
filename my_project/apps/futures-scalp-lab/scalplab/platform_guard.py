"""نگه‌داشتن موتور در پس‌زمینه (Termux/Android) و heartbeat.

- WakeLock: در Termux با `termux-wake-lock` پردازنده هنگام خاموش شدن صفحه نمی‌خوابد؛
  هنگام خروج با `termux-wake-unlock` آزاد می‌شود. خارج از Termux (یا بدون پکیج
  termux-api) بی‌صدا no-op است و پیام راهنما چاپ می‌کند.
- Heartbeat: سیگنال زندگی سبک در حلقهٔ اصلی؛ هر `every_sec` ثانیه یک خط لاگ.
- self_ping: درخواست loopback به سرور خودی تا پشتهٔ شبکه فعال بماند.
"""
from __future__ import annotations

import atexit
import shutil
import signal
import subprocess
import threading
import time
import urllib.request
from typing import Callable, Optional


def _run_quiet(cmd: list, timeout: float = 5.0) -> bool:
    try:
        subprocess.run(cmd, timeout=timeout, check=False, capture_output=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


class WakeLock:
    def __init__(self, log: Callable[[str], None] = print):
        self.log = log
        self.acquire_cmd = shutil.which("termux-wake-lock")
        self.release_cmd = shutil.which("termux-wake-unlock")
        self.active = False
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return bool(self.acquire_cmd)

    def acquire(self) -> bool:
        with self._lock:
            if self.active:
                return True
            if not self.acquire_cmd:
                self.log("[keep-awake] termux-wake-lock پیدا نشد (خارج از Termux یا بدون termux-api)؛ بدون wake-lock ادامه می‌دهم.")
                return False
            self.active = _run_quiet([self.acquire_cmd])
            self.log("[keep-awake] wake-lock فعال شد." if self.active
                     else "[keep-awake] فعال‌سازی wake-lock ناموفق بود.")
            return self.active

    def release(self) -> None:
        with self._lock:
            if not self.active:
                return
            if self.release_cmd:
                _run_quiet([self.release_cmd])
            self.active = False
            self.log("[keep-awake] wake-lock آزاد شد.")

    def install_exit_hooks(self) -> None:
        """آزادسازی در خروج عادی، Ctrl-C و SIGTERM (مثلاً بستن Termux)."""
        atexit.register(self.release)
        if threading.current_thread() is threading.main_thread():
            def _on_term(signum, _frame):
                self.release()
                raise SystemExit(128 + signum)
            signal.signal(signal.SIGTERM, _on_term)


class Heartbeat:
    def __init__(self, every_sec: float = 60.0, log: Callable[[str], None] = print):
        self.every = every_sec
        self.log = log
        self.beats = 0
        self._last_log = 0.0

    def beat(self, detail: str = "") -> None:
        self.beats += 1
        now = time.time()
        if now - self._last_log >= self.every:
            self._last_log = now
            self.log(f"♥ heartbeat #{self.beats} {detail}".rstrip())


def self_ping(url: str, timeout: float = 3.0) -> Optional[bool]:
    """True/False = پاسخ داده/نداده؛ None = خطای غیرمنتظره (هرگز استثنا پرتاب نمی‌کند)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False
