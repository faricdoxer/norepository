"""Telegram-бот: шаблон + текст пользователя → готовый анимированный стикер (.tgs)."""

from __future__ import annotations

import asyncio
import gzip
from collections import OrderedDict
import json
import logging
import os
import re
import tempfile

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from . import library, render
from .config import (
    ADMIN_IDS,
    ALLOW_USER_TEMPLATES,
    BOT_TOKEN,
    COLORS,
    MAX_TEXT_LEN,
    MIN_READABLE_PX,
    UserPrefs,
    prefs_store,
)
from .template import apply_text, text_metrics
from .text_engine import TextStyle, available_fonts, supported_text

log = logging.getLogger("emojitext")
router = Router()

PAGE_SIZE = 8
DEMO_TEXT = "Ваш текст"


class Flow(StatesGroup):
    waiting_text = State()
    waiting_upload_name = State()


# ------------------------------------------------------------------ клавиатуры


def templates_kb(page: int = 0) -> InlineKeyboardMarkup:
    items = library.list_templates()
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    chunk = items[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    rows = [
        [InlineKeyboardButton(text=f"{t.emoji} {t.title}", callback_data=f"tpl:{t.slug}")]
        for t in chunk
    ]
    if pages > 1:
        rows.append(
            [
                InlineKeyboardButton(text="◀️", callback_data=f"page:{page - 1}"),
                InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"),
                InlineKeyboardButton(text="▶️", callback_data=f"page:{page + 1}"),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows or [[InlineKeyboardButton(text="Шаблонов пока нет", callback_data="noop")]])


def result_kb(prefs: UserPrefs) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✏️ Другой текст", callback_data="again"),
                InlineKeyboardButton(text="🖼 Другой шаблон", callback_data="page:0"),
            ],
            [
                InlineKeyboardButton(text="😀 100×100", callback_data="emoji"),
                InlineKeyboardButton(text="🔤 Шрифт", callback_data="fonts"),
                InlineKeyboardButton(text="🎨 Цвет", callback_data="colors"),
                InlineKeyboardButton(
                    text=("🟦 Контур: вкл" if prefs.outline else "⬜️ Контур: выкл"),
                    callback_data="toggle:outline",
                ),
            ],
        ]
    )


def fonts_kb() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=os.path.splitext(f)[0], callback_data=f"font:{f}")]
        for f in available_fonts()
    ]
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def colors_kb() -> InlineKeyboardMarkup:
    names = list(COLORS)
    rows = [
        [InlineKeyboardButton(text=n, callback_data=f"color:{n}") for n in names[i : i + 2]]
        for i in range(0, len(names), 2)
    ]
    rows.append([InlineKeyboardButton(text="🎭 Как в шаблоне", callback_data="color:auto")])
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="back")])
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


_BUILD_CACHE: "OrderedDict[tuple, tuple[bytes, bytes, render.TgsReport]]" = OrderedDict()
_CACHE_LIMIT = 32


def _build(slug: str, text: str, prefs: UserPrefs) -> tuple[bytes, bytes, render.TgsReport]:
    """Синхронная сборка: .tgs + mp4-превью. Вызывается в отдельном потоке."""
    key = (slug, text, prefs.font, prefs.color, prefs.outline, prefs.uppercase)
    cached = _BUILD_CACHE.get(key)
    if cached is not None:
        _BUILD_CACHE.move_to_end(key)
        return cached

    tpl = library.get(slug)
    if tpl is None:
        raise LookupError("Шаблон не найден")
    anim = apply_text(tpl.load(), text, _style(prefs))
    payload, report = render.pack(anim)
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as fh:
        mp4_path = fh.name
    try:
        render.render_video(anim, mp4_path, size=512, fps=30)
        with open(mp4_path, "rb") as fh:
            mp4 = fh.read()
    finally:
        os.unlink(mp4_path)

    _BUILD_CACHE[key] = (payload, mp4, report)
    while len(_BUILD_CACHE) > _CACHE_LIMIT:
        _BUILD_CACHE.popitem(last=False)
    return payload, mp4, report


async def send_result(message: Message, slug: str, text: str, prefs: UserPrefs) -> None:
    note = await message.answer("⏳ Рисую…")
    try:
        payload, mp4, report = await asyncio.to_thread(_build, slug, text, prefs)
    except Exception as exc:  # noqa: BLE001 — пользователю нужен понятный ответ
        log.exception("build failed")
        await note.edit_text(f"Не получилось собрать стикер: {exc}")
        return
    await note.delete()

    safe = re.sub(r"\W+", "_", text.lower())[:20] or "sticker"
    caption = f"«{text}» · {len(payload) / 1024:.1f} КБ"
    if not report.ok:
        caption += "\n⚠️ " + "; ".join(report.problems)
    await message.answer_animation(
        BufferedInputFile(mp4, filename=f"{safe}.mp4"),
        caption=caption,
        reply_markup=result_kb(prefs),
    )

    tgs = BufferedInputFile(payload, filename=f"{safe}.tgs")
    try:
        await message.answer_sticker(tgs)
    except Exception:  # noqa: BLE001 — не все аккаунты могут получать .tgs напрямую
        log.info("sendSticker rejected, отправляю файлом")
        await message.answer_document(
            BufferedInputFile(payload, filename=f"{safe}.tgs"),
            caption="Файл .tgs — добавьте его в свой стикерпак через @Stickers",
        )


# -------------------------------------------------------------------- хендлеры


@router.message(CommandStart())
async def start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "Привет! Я делаю анимированные эмодзи с твоим текстом.\n\n"
        "1. Выбери шаблон — кнопкой или просто напиши название\n"
        "2. Пришли текст\n3. Получи готовый стикер .tgs\n\n"
        "Текст автоматически вписывается в надпись шаблона и живёт вместе с анимацией — "
        "он не съезжает ни на одном кадре.\n\n" + templates_list_text(),
        reply_markup=templates_kb(0),
        parse_mode=ParseMode.HTML,
    )


def templates_list_text() -> str:
    items = library.list_templates()
    if not items:
        return "Шаблонов пока нет."
    lines = [f"{t.emoji} <b>{t.title}</b> — /t {t.slug}" for t in items]
    return (
        "Шаблоны в библиотеке:\n" + "\n".join(lines) +
        "\n\nМожно нажать кнопку, отправить команду или просто написать название."
    )


@router.message(Command("templates"))
async def templates_cmd(message: Message) -> None:
    await message.answer(
        templates_list_text(), reply_markup=templates_kb(0), parse_mode=ParseMode.HTML
    )


async def select_template(
    message: Message, user_id: int, state: FSMContext, tpl: library.Template
) -> None:
    """Ставит шаблон текущим и просит текст — общий путь для кнопки, команды и названия."""
    prefs = prefs_store.get(user_id)
    prefs.template = tpl.slug
    prefs_store.set(user_id, prefs)
    await state.set_state(Flow.waiting_text)
    try:
        path = await asyncio.to_thread(library.preview, tpl, DEMO_TEXT, "mp4")
        await message.answer_animation(
            FSInputFile(path),
            caption=f"{tpl.emoji} {tpl.title}\nПришли текст (до {MAX_TEXT_LEN} символов).",
        )
    except Exception:  # noqa: BLE001 — превью не критично, текст всё равно принимаем
        log.exception("preview failed")
        await message.answer(f"{tpl.emoji} {tpl.title}\nПришли текст.")


@router.message(Command("t"))
async def pick_by_name_cmd(message: Message, state: FSMContext) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer(templates_list_text(), reply_markup=templates_kb(0), parse_mode=ParseMode.HTML)
        return
    tpl = library.find_by_name(parts[1])
    if tpl is None:
        await message.answer(
            f"Не нашёл шаблон «{parts[1].strip()}».\n\n" + templates_list_text(),
            reply_markup=templates_kb(0),
            parse_mode=ParseMode.HTML,
        )
        return
    await select_template(message, message.from_user.id, state, tpl)


@router.message(Command("help"))
async def help_cmd(message: Message) -> None:
    admin = "\n\nАдмин: пришли .json или .tgs файлом, чтобы добавить шаблон. /drop <slug> — удалить."
    await message.answer(
        "/templates — список шаблонов\n"
        "/t <название> — выбрать шаблон по названию\n"
        "/fonts — шрифт\n"
        "/color — цвет текста\n"
        "Просто пришли текст, если шаблон уже выбран."
        + (admin if message.from_user and message.from_user.id in ADMIN_IDS else "")
    )


@router.message(Command("fonts"))
async def fonts_cmd(message: Message) -> None:
    await message.answer("Шрифт:", reply_markup=fonts_kb())


@router.message(Command("color"))
async def color_cmd(message: Message) -> None:
    await message.answer("Цвет текста:", reply_markup=colors_kb())


@router.callback_query(F.data.startswith("page:"))
async def page_cb(cq: CallbackQuery) -> None:
    page = int(cq.data.split(":", 1)[1])
    await cq.message.edit_text("Выбери шаблон:", reply_markup=templates_kb(page))
    await cq.answer()


@router.callback_query(F.data.startswith("tpl:"))
async def pick_template(cq: CallbackQuery, state: FSMContext) -> None:
    tpl = library.get(cq.data.split(":", 1)[1])
    if tpl is None:
        await cq.answer("Шаблон пропал", show_alert=True)
        return
    await cq.answer()
    await select_template(cq.message, cq.from_user.id, state, tpl)


@router.callback_query(F.data == "again")
async def again_cb(cq: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Flow.waiting_text)
    await cq.message.answer("Давай новый текст.")
    await cq.answer()


@router.callback_query(F.data == "fonts")
async def fonts_cb(cq: CallbackQuery) -> None:
    await cq.message.answer("Шрифт:", reply_markup=fonts_kb())
    await cq.answer()


@router.callback_query(F.data == "colors")
async def colors_cb(cq: CallbackQuery) -> None:
    await cq.message.answer("Цвет текста:", reply_markup=colors_kb())
    await cq.answer()


@router.callback_query(F.data == "back")
async def back_cb(cq: CallbackQuery) -> None:
    await cq.message.edit_text("Выбери шаблон:", reply_markup=templates_kb(0))
    await cq.answer()


@router.callback_query(F.data.startswith(("font:", "color:", "toggle:")))
async def settings_cb(cq: CallbackQuery, state: FSMContext) -> None:
    kind, value = cq.data.split(":", 1)
    prefs = prefs_store.get(cq.from_user.id)
    if kind == "font":
        prefs.font = value
        label = f"Шрифт: {os.path.splitext(value)[0]}"
    elif kind == "color":
        prefs.color = None if value == "auto" else value
        label = f"Цвет: {value}"
    else:
        prefs.outline = not prefs.outline
        label = f"Контур: {'вкл' if prefs.outline else 'выкл'}"
    prefs_store.set(cq.from_user.id, prefs)
    await cq.answer(label)

    data = await state.get_data()
    last = data.get("last_text")
    if last and prefs.template:
        await send_result(cq.message, prefs.template, last, prefs)
    else:
        await cq.message.answer(f"{label}. Пришли текст.")


@router.callback_query(F.data == "emoji")
async def emoji_cb(cq: CallbackQuery, state: FSMContext) -> None:
    """Тот же стикер, но холстом 100×100 — формат кастом-эмодзи Telegram."""
    prefs = prefs_store.get(cq.from_user.id)
    data = await state.get_data()
    text = data.get("last_text")
    if not (text and prefs.template):
        await cq.answer("Сначала пришли текст", show_alert=True)
        return
    await cq.answer("Собираю 100×100…")

    def build() -> tuple[bytes, render.TgsReport]:
        tpl = library.get(prefs.template)
        anim = render.resize(apply_text(tpl.load(), text, _style(prefs)), render.CUSTOM_EMOJI_SIZE)
        return render.pack(anim)

    payload, report = await asyncio.to_thread(build)
    safe = re.sub(r"\W+", "_", text.lower())[:20] or "emoji"
    caption = "Кастом-эмодзи 100×100 — загрузите в @Stickers как эмодзи-пак."
    if not report.ok:
        caption += "\n⚠️ " + "; ".join(report.problems)
    await cq.message.answer_document(
        BufferedInputFile(payload, filename=f"{safe}_100.tgs"), caption=caption
    )


@router.callback_query(F.data == "noop")
async def noop_cb(cq: CallbackQuery) -> None:
    await cq.answer()


@router.message(F.document)
async def upload_template(message: Message, state: FSMContext) -> None:
    is_admin = message.from_user.id in ADMIN_IDS
    if not (is_admin or ALLOW_USER_TEMPLATES):
        await message.answer("Загружать шаблоны может только администратор.")
        return
    doc = message.document
    if not (doc.file_name or "").lower().endswith((".json", ".tgs")):
        await message.answer("Нужен файл .json или .tgs с Lottie-анимацией.")
        return

    buf = await message.bot.download(doc)
    raw = buf.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    try:
        anim = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        await message.answer("Не смог прочитать Lottie JSON.")
        return

    problems = render.check_animation(anim)
    if problems:
        await message.answer(
            "Telegram не примет такой шаблон:\n• " + "\n• ".join(problems) +
            "\nПоправьте исходник (512×512, ≤60 fps, ≤3 с) и пришлите снова."
        )
        return

    slug = library.slugify(os.path.splitext(doc.file_name)[0])
    tpl = await asyncio.to_thread(library.add_template, anim, slug, None, "✨", [])
    slot = tpl.slot()
    await message.answer(
        f"Шаблон «{tpl.title}» добавлен (slug: <code>{tpl.slug}</code>).\n"
        f"Слот найден по: <b>{slot.source}</b>, рамка "
        f"[{', '.join(f'{v:.0f}' for v in slot.box)}].",
        parse_mode=ParseMode.HTML,
    )
    prefs = prefs_store.get(message.from_user.id)
    prefs.template = tpl.slug
    prefs_store.set(message.from_user.id, prefs)
    await state.set_state(Flow.waiting_text)
    await send_result(message, tpl.slug, DEMO_TEXT, prefs)


@router.message(Command("drop"))
async def drop_cmd(message: Message) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Использование: /drop <slug>")
        return
    ok = library.delete_template(parts[1].strip())
    await message.answer("Удалил." if ok else "Такого шаблона нет.")


@router.message(F.text & ~F.text.startswith("/"))
async def text_input(message: Message, state: FSMContext) -> None:
    prefs = prefs_store.get(message.from_user.id)
    if not prefs.template or library.get(prefs.template) is None:
        # Шаблон ещё не выбран — значит первое сообщение это его название.
        tpl = library.find_by_name(message.text)
        if tpl is not None:
            await select_template(message, message.from_user.id, state, tpl)
            return
        await message.answer(
            "Сначала выбери шаблон — нажми кнопку или напиши название.\n\n" + templates_list_text(),
            reply_markup=templates_kb(0),
            parse_mode=ParseMode.HTML,
        )
        return

    text = message.text.strip()[:MAX_TEXT_LEN]
    clean, missing = supported_text(text, prefs.font)
    if not clean.strip():
        await message.answer("В этом шрифте нет ни одного символа из твоего текста.")
        return
    if missing:
        await message.answer("Пропустил символы, которых нет в шрифте: " + " ".join(sorted(missing)))

    tpl = library.get(prefs.template)
    metrics = await asyncio.to_thread(text_metrics, tpl.load(), clean, _style(prefs))
    if metrics.height_px < MIN_READABLE_PX:
        await message.answer(
            f"Текст влезает, но получится мелким (~{metrics.height_px:.0f} px на 512×512). "
            "Сократи надпись, если читаемость важна."
        )

    await state.update_data(last_text=clean)
    await send_result(message, prefs.template, clean, prefs)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not BOT_TOKEN:
        raise SystemExit("Не задан BOT_TOKEN")
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=None))
    dp = Dispatcher()
    dp.include_router(router)
    log.info("templates: %s", ", ".join(t.slug for t in library.list_templates()) or "нет")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
