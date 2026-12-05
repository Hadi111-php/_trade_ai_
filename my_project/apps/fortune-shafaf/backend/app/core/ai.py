"""لایهٔ AI اختیاری — با پرامپت گاردریل‌شده و پاکسازی خروجی.

اگر کلید API نباشد، همهٔ متن‌ها از موتورهای محلی ساخته می‌شوند و اپ کامل کار می‌کند.
هیچ ورودی خامی در لاگ نمی‌نشیند؛ فقط هش پرامپت و پاسخ.
"""

from __future__ import annotations

import hashlib

import httpx

from app.core.config import settings
from app.core.guardrails import SAFE_MODE_PROMPT, check_user_input, sanitize


def prompt_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:64]


async def _call_openai(user_prompt: str) -> str:
    async with httpx.AsyncClient(timeout=settings.AI_TIMEOUT) as client:
        r = await client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
            json={
                "model": settings.AI_MODEL,
                "temperature": 0.7,
                "max_tokens": 180,
                "messages": [
                    {"role": "system", "content": SAFE_MODE_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            },
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


async def _call_anthropic(user_prompt: str) -> str:
    async with httpx.AsyncClient(timeout=settings.AI_TIMEOUT) as client:
        r = await client.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": settings.ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
            },
            json={
                "model": settings.AI_MODEL,
                "max_tokens": 200,
                "system": SAFE_MODE_PROMPT,
                "messages": [{"role": "user", "content": user_prompt}],
            },
        )
        r.raise_for_status()
        return r.json()["content"][0]["text"]


async def generate(user_prompt: str, fallback: str) -> dict:
    """تولید متن امن با fallback محلی.

    خروجی همیشه شامل mode=entertainment و دیسکلیمر است.
    """
    # ۱) ورودی را قبل از هر چیز بررسی کن
    guard = check_user_input(user_prompt)
    if guard["crisis"]:
        return {"text": guard["guidance"], "source": "guardrail", "mode": "entertainment",
                "disclaimer": sanitize("")["disclaimer"], "flagged": True}

    # ۲) اگر تصمیم جدی/درخواست کلاهبرداری بود، AI را صدا نزن
    if not guard["safe"]:
        body = f"{guard['guidance']}\n\n{fallback}" if guard["guidance"] else fallback
        out = sanitize(body, max_sentences=6)
        return {"text": out["text"], "source": "guardrail", "mode": "entertainment",
                "disclaimer": out["disclaimer"], "flagged": False}

    # ۳) در غیر این صورت تلاش برای AI، با fallback امن
    if not settings.ai_enabled:
        out = sanitize(fallback)
        return {"text": out["text"], "source": "local-engine", "mode": "entertainment",
                "disclaimer": out["disclaimer"], "flagged": out["flagged"]}

    try:
        if settings.AI_PROVIDER == "openai":
            raw = await _call_openai(user_prompt)
        else:
            raw = await _call_anthropic(user_prompt)
        out = sanitize(raw)
        return {"text": out["text"], "source": settings.AI_PROVIDER, "mode": "entertainment",
                "disclaimer": out["disclaimer"], "flagged": out["flagged"],
                "prompt_hash": prompt_hash(user_prompt)}
    except Exception:
        out = sanitize(fallback)
        return {"text": out["text"], "source": "local-engine (fallback)", "mode": "entertainment",
                "disclaimer": out["disclaimer"], "flagged": out["flagged"]}
