"""Логика бота, которую можно проверить без реального Telegram: заказ, оплата, сборка."""

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import replace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import bot as botmod  # noqa: E402
from app import library, render  # noqa: E402
from app.config import STARS_PRICE, UserPrefs  # noqa: E402


@pytest.fixture()
def order() -> botmod.Order:
    templates = library.list_templates()
    assert templates, "в библиотеке нет шаблонов"
    return botmod.Order(user_id=1, slug=templates[0].slug, text="Привет мир", prefs=UserPrefs())


def test_greeting_is_exactly_as_asked():
    assert botmod.GREETING == (
        "Привет! Здесь ты можешь создать кастомные эмодзи/стикеры. "
        "Выбирай какой хочешь и я пришлю тебе готовый стикер."
    )


def test_one_sticker_costs_one_star():
    assert STARS_PRICE == 1


def test_every_template_has_a_button():
    slugs = {t.slug for t in library.list_templates()}
    buttons = {
        b.callback_data.split(":", 1)[1]
        for row in botmod.templates_kb(0).inline_keyboard
        for b in row
        if (b.callback_data or "").startswith("tpl:")
    }
    assert buttons == slugs


def test_order_builds_valid_sticker(order):
    payload, report = botmod._build_tgs(order)
    assert report.ok, report.problems
    assert payload[:2] == b"\x1f\x8b" and len(payload) < render.TGS_MAX_BYTES


def test_build_cache_returns_same_payload(order):
    first, _ = botmod._build_tgs(order)
    second, _ = botmod._build_tgs(replace(order, user_id=2))
    assert first is second


class _Query:
    """Заглушка pre_checkout_query: хендлеру нужны только payload и answer()."""

    def __init__(self, payload: str) -> None:
        self.invoice_payload = payload
        self.result: tuple[bool, str | None] | None = None

    async def answer(self, ok: bool, error_message: str | None = None) -> None:
        self.result = (ok, error_message)


def test_pre_checkout_accepts_known_order_and_rejects_stale(order):
    order_id = botmod._remember(order)
    known, stale = _Query(order_id), _Query("нет такого")
    asyncio.run(botmod.pre_checkout(known))
    asyncio.run(botmod.pre_checkout(stale))
    assert known.result == (True, None)
    assert stale.result[0] is False and stale.result[1]


def test_orders_are_consumed_once(order):
    order_id = botmod._remember(order)
    assert botmod._ORDERS.pop(order_id) == order
    assert order_id not in botmod._ORDERS
