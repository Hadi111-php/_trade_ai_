"""Tarot engine — Rider-Waite-Smith، ۷۸ کارت، انتخاب تصادفی امن.

داده: `app/data/tarot_cards.json` (Tarot card data by Taro's Tarot، CC BY 4.0،
تصاویر اسکن دست ۱۹۰۹ RWS که مالکیت عمومی است).
انتخاب کارت با `secrets.choice` انجام می‌شود، نه `random.choice`.
"""

from __future__ import annotations

import json
import secrets
from functools import lru_cache
from pathlib import Path

DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "tarot_cards.json"
SPREADS = {"single": 1, "three": 3, "yes_no": 1}
POSITION_LABELS = {
    "single": ["پیام امروز"],
    "three": ["گذشته", "حال", "آینده"],
    "yes_no": ["پاسخ کارت"],
}


@lru_cache(maxsize=1)
def load_deck() -> tuple[dict, ...]:
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return tuple(raw["cards"])


@lru_cache(maxsize=1)
def deck_meta() -> dict:
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if k != "cards"}


def get_card(card_id: str) -> dict | None:
    return next((c for c in load_deck() if c["id"] == card_id), None)


def _orient() -> str:
    # ۵۰/۵۰ واقعی با منبع تصادفیِ امن
    return "upright" if secrets.randbelow(2) == 0 else "reversed"


def draw(spread: str = "three", seed: int | None = None) -> dict:
    """کشیدن کارت(ها). هر کارت فقط یک بار در یک spread تکرار می‌شود."""
    if spread not in SPREADS:
        raise ValueError(f"spread نامعتبر: {spread}")

    count = SPREADS[spread]
    deck = list(load_deck())
    labels = POSITION_LABELS[spread]

    picked: list[dict] = []
    for i in range(count):
        idx = secrets.randbelow(len(deck))
        card = deck.pop(idx)
        orientation = _orient()
        meaning = card["upright"] if orientation == "upright" else card["reversed"]
        picked.append(
            {
                "position": labels[i],
                "id": card["id"],
                "name": card["name"],
                "number": card["number"],
                "arcana": card["arcana"],
                "suit": card["suit"],
                "rank": card["rank"],
                "orientation": orientation,
                "meaning": meaning,
                "keywords": card["keywords"],
                "yes_no": card["yes_no"],
                "element": card["element"],
                "astrology": card["astrology"],
                "image": card["image"],
                "url": card.get("url"),
            }
        )

    return {
        "spread": spread,
        "cards": picked,
        "disclaimer": "این کارت‌ها فقط برای سرگرمی و خوداندیشی‌اند؛ هیچ پیش‌بینی قطعی‌ای در کار نیست.",
        "attribution": deck_meta().get("attribution"),
    }
