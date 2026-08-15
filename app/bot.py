"""Telegram-бот: выбор шаблона, текст пользователя, оплата звёздами, готовый стикер."""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import os
import re
import secrets
import tempfile
from collections import OrderedDict
from dataclasses import dataclass, replace

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

from . import library, render
from .config import (
    ADMIN_IDS,
    ALLOW_USER_TEMPLATES,
    BOT_TOKEN,
    COLORS,
    MAX_TEXT_LEN,
    MIN_READABLE_PX,
    STARS_PRICE,
    UserPrefs,
    prefs_store,
)
from .template import apply_text, text_metrics
from .text_engine import TextStyle, available_fonts, supported_text

log = logging.getLogger("emojitext")
router = Router()

GREETING = (
    "Привет! Здесь ты можешь создать кастомные эмодзи/стикеры. "
    "Выбирай какой хочешь и я пришлю тебе готовый стикер."
)
ASK_TEXT = "Пришли текст для стикера."
DEMO_TEXT = "Ваш текст"
PAGE_SIZE = 8


class Flow(StatesGroup):
    waiting_text = State()


@dataclass(frozen=True)
class Order:
    """Что именно оплачивает пользователь."""

    user_id: int
    slug: str
    text: str
    prefs: UserPrefs


# Незакрытые заказы: живут от выставления счёта до выдачи стикера
_ORDERS: "OrderedDict[str, Order]" = OrderedDict()
_ORDERS_LIMIT = 512

_BUILD_CACHE: "OrderedDict[tuple, tuple[bytes, render.TgsReport]]" = OrderedDict()
_CACHE_LIMIT = 32


# ------------------------------------------------------------------ клавиатуры


def templates_kb(page: int = 0) -> InlineKeyboardMarkup:
    items = library.list_templates()
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    chunk = items[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    rows = [
        [
            InlineKeyboardButton(text=f"{t.emoji} {t.title}", callback_data=f"tpl:{t.slug}")
            for t in chunk[i : i + 2]
        ]
        for i in range(0, len(chunk), 2)
    ]
    if pages > 1:
        rows.append(
            [
                InlineKeyboardButton(text="‹", callback_data=f"page:{page - 1}"),
                InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"),
                InlineKeyboardButton(text="›", callback_data=f"page:{page + 1}"),
            ]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=rows or [[InlineKeyboardButton(text="Пока пусто", callback_data="noop")]]
    )


def editor_kb(prefs: UserPrefs) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔤 Шрифт", callback_data="fonts"),
                InlineKeyboardButton(text="🎨 Цвет", callback_data="colors"),
                InlineKeyboardButton(
                    text="🖋 Контур: вкл" if prefs.outline else "🖋 Контур: выкл",
                    callback_data="toggle:outline",
                ),
            ],
            [InlineKeyboardButton(text="🖼 Другой стикер", callback_data="page:0")],
        ]
    )


def done_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✏️ Ещё с этим стикером", callback_data="again"),
                InlineKeyboardButton(text="🖼 Другой стикер", callback_data="page:0"),
            ]
        ]
    )


def fonts_kb() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=os.path.splitext(f)[0], callback_data=f"font:{f}")]
        for f in available_fonts()
    ]
    rows.append([InlineKeyboardButton(text="‹ Назад", callback_data="back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def colors_kb() -> InlineKeyboardMarkup:
    names = list(COLORS)
    rows = [
        [InlineKeyboardButton(text=n, callback_data=f"color:{n}") for n in names[i : i + 2]]
        for i in range(0, len(names), 2)
    ]
    rows.append([InlineKeyboardButton(text="🎭 Как на шаблоне", callback_data="color:auto")])
    rows.append([InlineKeyboardButton(text="‹ Назад", callback_data="back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# --------------------------------------------------------------------- сборка


def _style(prefs: UserPrefs) -> TextStyle:
    return TextStyle(
        font=prefs.font,
        fill=COLORS.get(prefs.color) if prefs.color else None,
        stroke=(0.05, 0.05, 0.07) if prefs.outline else None,
        stroke_width=0.055 if prefs.outline else 0.0,
        uppercase=prefs.uppercase,
    )


def _build_tgs(order: Order) -> tuple[bytes, render.TgsReport]:
    """Синхронная сборка стикера. Вызывается в отдельном потоке."""
    prefs = order.prefs
    key = (order.slug, order.text, prefs.font, prefs.color, prefs.outline, prefs.uppercase)
    cached = _BUILD_CACHE.get(key)
    if cached is not None:
        _BUILD_CACHE.move_to_end(key)
        return cached

    tpl = library.get(order.slug)
    if tpl is None:
        raise LookupError("шаблон недоступен")
    anim = apply_text(tpl.load(), order.text, _style(prefs))
    result = render.pack(anim)

    _BUILD_CACHE[key] = result
    while len(_BUILD_CACHE) > _CACHE_LIMIT:
        _BUILD_CACHE.popitem(last=False)
    return result


def _remember(order: Order) -> str:
    order_id = secrets.token_hex(8)
    _ORDERS[order_id] = order
    while len(_ORDERS) > _ORDERS_LIMIT:
        _ORDERS.popitem(last=False)
    return order_id


async def deliver(message: Message, order: Order, charge_id: str | None = None) -> None:
    """Собирает и отправляет стикер; при неудаче возвращает звёзды."""
    note = await message.answer("⏳ Собираю стикер…")
    try:
        payload, report = await asyncio.to_thread(_build_tgs, order)
    except Exception as exc:  # noqa: BLE001 — пользователю нужен понятный ответ
        log.exception("build failed")
        await note.edit_text(f"Не получилось собрать стикер: {exc}")
        if charge_id:
            try:
                await message.bot.refund_star_payment(order.user_id, charge_id)
                await message.answer("Звёзды вернул.")
            except Exception:  # noqa: BLE001
                log.exception("refund failed")
        return
    await note.delete()

    name = re.sub(r"\W+", "_", order.text.lower())[:20] or "sticker"
    file = BufferedInputFile(payload, filename=f"{name}.tgs")
    try:
        await message.answer_sticker(file)
        await message.answer_document(
            BufferedInputFile(payload, filename=f"{name}.tgs"),
            caption="Готово ✨ Файл пригодится, чтобы добавить стикер в свой набор через @Stickers.",
            reply_markup=done_kb(),
        )
    except Exception:  # noqa: BLE001 — некоторые чаты не принимают .tgs напрямую
        log.info("sendSticker rejected, отправляю файлом")
        await message.answer_document(
            BufferedInputFile(payload, filename=f"{name}.tgs"),
            caption="Готово ✨ Добавь стикер в свой набор через @Stickers.",
            reply_markup=done_kb(),
        )
    if not report.ok:
        await message.answer("⚠️ " + "; ".join(report.problems))


async def send_invoice(message: Message, order: Order) -> None:
    tpl = library.get(order.slug)
    title = tpl.title if tpl else "Стикер"
    emoji = tpl.emoji if tpl else "✨"
    order_id = _remember(order)
    await message.answer_invoice(
        title=f"Стикер «{order.text}»",
        description=f"{emoji} {title} — анимированный стикер с твоим текстом.",
        payload=order_id,
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=f"Стикер «{order.text}»", amount=STARS_PRICE)],
        start_parameter="sticker",
    )


# -------------------------------------------------------------------- хендлеры


@router.message(CommandStart())
async def start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(GREETING, reply_markup=templates_kb(0))


@router.message(Command("templates"))
async def templates_cmd(message: Message) -> None:
    await message.answer("Выбирай:", reply_markup=templates_kb(0))


@router.message(Command("help"))
async def help_cmd(message: Message) -> None:
    text = (
        "Выбери стикер, пришли текст и оплати "
        f"{STARS_PRICE} ⭐ — пришлю готовый.\n\n"
        "/templates — выбрать стикер\n"
        "/help — эта справка"
    )
    if message.from_user and message.from_user.id in ADMIN_IDS:
        text += "\n\nАдмин: .json или .tgs файлом — добавить шаблон, /drop <slug> — удалить."
    await message.answer(text)


async def open_editor(target: Message, user_id: int, state: FSMContext, tpl: library.Template) -> None:
    """Показывает выбранный стикер и просит текст."""
    prefs = prefs_store.get(user_id)
    prefs.template = tpl.slug
    prefs_store.set(user_id, prefs)
    await state.set_state(Flow.waiting_text)
    caption = f"{tpl.emoji} <b>{tpl.title}</b>\n{ASK_TEXT}"
    try:
        path = await asyncio.to_thread(library.preview, tpl, DEMO_TEXT, "mp4")
        await target.answer_animation(
            FSInputFile(path), caption=caption, reply_markup=editor_kb(prefs), parse_mode=ParseMode.HTML
        )
    except Exception:  # noqa: BLE001 — превью не критично, текст всё равно принимаем
        log.exception("preview failed")
        await target.answer(caption, reply_markup=editor_kb(prefs), parse_mode=ParseMode.HTML)


@router.callback_query(F.data.startswith("page:"))
async def page_cb(cq: CallbackQuery) -> None:
    page = int(cq.data.split(":", 1)[1])
    await cq.answer()
    await cq.message.answer("Выбирай:", reply_markup=templates_kb(page))


@router.callback_query(F.data.startswith("tpl:"))
async def pick_template(cq: CallbackQuery, state: FSMContext) -> None:
    tpl = library.get(cq.data.split(":", 1)[1])
    if tpl is None:
        await cq.answer("Этот стикер уже недоступен", show_alert=True)
        return
    await cq.answer()
    await open_editor(cq.message, cq.from_user.id, state, tpl)


@router.callback_query(F.data == "again")
async def again_cb(cq: CallbackQuery, state: FSMContext) -> None:
    await cq.answer()
    await state.set_state(Flow.waiting_text)
    await cq.message.answer(ASK_TEXT)


@router.callback_query(F.data == "fonts")
async def fonts_cb(cq: CallbackQuery) -> None:
    await cq.answer()
    await cq.message.answer("Шрифт:", reply_markup=fonts_kb())


@router.callback_query(F.data == "colors")
async def colors_cb(cq: CallbackQuery) -> None:
    await cq.answer()
    await cq.message.answer("Цвет текста:", reply_markup=colors_kb())


@router.callback_query(F.data == "back")
async def back_cb(cq: CallbackQuery) -> None:
    await cq.answer()
    await cq.message.edit_text("Выбирай:", reply_markup=templates_kb(0))


@router.callback_query(F.data.startswith(("font:", "color:", "toggle:")))
async def settings_cb(cq: CallbackQuery, state: FSMContext) -> None:
    kind, value = cq.data.split(":", 1)
    prefs = prefs_store.get(cq.from_user.id)
    if kind == "font":
        prefs.font = value
        label = f"Шрифт: {os.path.splitext(value)[0]}"
    elif kind == "color":
        prefs.color = None if value == "auto" else value
        label = "Цвет: как на шаблоне" if value == "auto" else f"Цвет: {value}"
    else:
        prefs.outline = not prefs.outline
        label = f"Контур: {'вкл' if prefs.outline else 'выкл'}"
    prefs_store.set(cq.from_user.id, prefs)
    await cq.answer(label)
    await state.set_state(Flow.waiting_text)
    await cq.message.answer(f"{label}. {ASK_TEXT}", reply_markup=editor_kb(prefs))


@router.callback_query(F.data == "noop")
async def noop_cb(cq: CallbackQuery) -> None:
    await cq.answer()


@router.message(F.text & ~F.text.startswith("/"))
async def text_input(message: Message, state: FSMContext) -> None:
    prefs = prefs_store.get(message.from_user.id)
    tpl = library.get(prefs.template) if prefs.template else None
    if tpl is None:
        by_name = library.find_by_name(message.text)
        if by_name is not None:
            await open_editor(message, message.from_user.id, state, by_name)
            return
        await message.answer("Сначала выбери стикер:", reply_markup=templates_kb(0))
        return

    text = message.text.strip()[:MAX_TEXT_LEN]
    clean, missing = supported_text(text, prefs.font)
    if not clean.strip():
        await message.answer("Такой текст не получится набрать этим шрифтом.")
        return
    if missing:
        await message.answer("Эти символы шрифт не знает, пропустил: " + " ".join(sorted(missing)))

    metrics = await asyncio.to_thread(text_metrics, tpl.load(), clean, _style(prefs))
    if metrics.height_px < MIN_READABLE_PX:
        await message.answer("Текст влезет, но будет мелким — лучше сократить.")

    order = Order(user_id=message.from_user.id, slug=tpl.slug, text=clean, prefs=replace(prefs))
    if message.from_user.id in ADMIN_IDS:
        await deliver(message, order)
        return
    await send_invoice(message, order)


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery) -> None:
    if query.invoice_payload in _ORDERS:
        await query.answer(ok=True)
    else:
        await query.answer(ok=False, error_message="Заказ устарел, собери стикер заново.")


@router.message(F.successful_payment)
async def paid(message: Message, state: FSMContext) -> None:
    payment = message.successful_payment
    order = _ORDERS.pop(payment.invoice_payload, None)
    if order is None:
        await message.answer("Заказ не нашёлся. Напиши текст ещё раз — соберу без оплаты.")
        return
    await state.set_state(Flow.waiting_text)
    await deliver(message, order, charge_id=payment.telegram_payment_charge_id)


@router.message(F.document)
async def upload_template(message: Message, state: FSMContext) -> None:
    is_admin = message.from_user.id in ADMIN_IDS
    if not (is_admin or ALLOW_USER_TEMPLATES):
        await message.answer("Файлы принимаю только от администратора.")
        return
    doc = message.document
    if not (doc.file_name or "").lower().endswith((".json", ".tgs")):
        await message.answer("Нужен файл .json или .tgs.")
        return

    buf = await message.bot.download(doc)
    raw = buf.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    try:
        anim = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        await message.answer("Не смог прочитать файл.")
        return

    problems = render.check_animation(anim)
    if problems:
        await message.answer(
            "Telegram не примет такой файл:\n• " + "\n• ".join(problems) +
            "\nНужно 512×512, ≤60 fps, ≤3 с."
        )
        return

    slug = library.slugify(os.path.splitext(doc.file_name)[0])
    tpl = await asyncio.to_thread(library.add_template, anim, slug, None, "✨", [])
    slot = tpl.slot()
    await message.answer(
        f"Добавил «{tpl.title}» (<code>{tpl.slug}</code>). Слот: {slot.source}, "
        f"рамка [{', '.join(f'{v:.0f}' for v in slot.box)}].",
        parse_mode=ParseMode.HTML,
    )
    await open_editor(message, message.from_user.id, state, tpl)


@router.message(Command("drop"))
async def drop_cmd(message: Message) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Использование: /drop <slug>")
        return
    ok = library.delete_template(parts[1].strip())
    await message.answer("Удалил." if ok else "Такого нет.")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not BOT_TOKEN:
        raise SystemExit("Не задан BOT_TOKEN")
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=None))
    dp = Dispatcher()
    dp.include_router(router)
    log.info("шаблоны: %s", ", ".join(t.slug for t in library.list_templates()) or "нет")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
