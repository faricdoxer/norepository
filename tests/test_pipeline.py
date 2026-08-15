"""Сквозные проверки: слот на реальных шаблонах, вписывание, привязка к анимации, .tgs."""

from __future__ import annotations

import copy
import glob
import io
import json
import os
import sys

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import render  # noqa: E402
from app.template import apply_text, find_slot, strip_text  # noqa: E402
from app.text_engine import TextStyle, build_text_group, layout_text  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Шаблоны «как прислал автор», с ещё не снятой надписью: на них можно сверять
# положение текста покадрово с оригиналом. Достаточно положить сюда свои файлы.
SOURCES = sorted(glob.glob(os.path.join(ROOT, "assets", "*.json")))
LIBRARY = sorted(glob.glob(os.path.join(ROOT, "templates", "*.json")))


def load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def ink_center(anim: dict, frame: int, size: int = 256) -> tuple[float, float] | None:
    img = Image.open(io.BytesIO(render.frame_png(anim, frame=frame, size=size))).convert("RGBA")
    bbox = img.split()[3].getbbox()
    if bbox is None:
        return None
    return ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)


def text_only(anim: dict) -> dict:
    """Оставляет только слой с текстом, его родителей-нулёвки и слой-маску (track matte)."""
    slot = find_slot(anim)
    out = copy.deepcopy(anim)
    if slot.layer_ref[0] == "asset":
        for asset in out.get("assets", []):
            if asset.get("id") == slot.layer_ref[1]:
                asset["layers"] = [asset["layers"][slot.layer_ref[2]]]
        keep = [
            l
            for l in out["layers"]
            if l.get("refId") == slot.layer_ref[1] or l.get("ty") == 3 or l.get("td")
        ]
    else:
        keep = [
            l
            for i, l in enumerate(out["layers"])
            if i == slot.layer_ref[1] or l.get("ty") == 3 or l.get("td")
        ]
    out["layers"] = keep or out["layers"]
    return out


def frames_of(anim: dict, count: int = 6) -> list[int]:
    total = anim.get("op", 60) - anim.get("ip", 0)
    return [int(anim.get("ip", 0) + total * i / count) for i in range(count)]


# ----------------------------------------------------------- шаблоны с исходным текстом


@pytest.mark.parametrize("path", SOURCES, ids=[os.path.basename(p) for p in SOURCES])
def test_slot_found_in_source_template(path):
    slot = find_slot(load(path))
    assert slot.source == "glyphs", f"надпись в {os.path.basename(path)} не распознана"
    assert slot.box[2] > 10 and slot.box[3] > 5


@pytest.mark.parametrize("path", SOURCES, ids=[os.path.basename(p) for p in SOURCES])
def test_text_follows_template_animation(path):
    """Наш текст должен двигаться кадр в кадр так же, как оригинальная надпись."""
    source = load(path)
    ours = apply_text(strip_text(source)[0], "Привет мир", TextStyle())
    a, b = text_only(source), text_only(ours)

    deltas = []
    for f in frames_of(source, 8):
        ca, cb = ink_center(a, f), ink_center(b, f)
        if ca is None and cb is None:
            continue  # кадр, на котором надписи ещё нет ни там, ни там
        assert ca and cb, f"кадр {f}: текст отрисован только в одной из версий"
        deltas.append((cb[0] - ca[0], cb[1] - ca[1]))

    assert len(deltas) >= 3, "надпись почти не видна — сравнивать нечего"
    dx = [d[0] for d in deltas]
    dy = [d[1] for d in deltas]
    # Смещение относительно оригинала постоянно => текст жёстко сидит на эмодзи.
    assert max(dx) - min(dx) < 3.0, dx
    assert max(dy) - min(dy) < 3.0, dy


@pytest.mark.parametrize("path", SOURCES, ids=[os.path.basename(p) for p in SOURCES])
def test_strip_removes_glyphs_but_keeps_slot(path):
    empty, slot = strip_text(load(path))
    layer = (
        [a for a in empty["assets"] if a.get("id") == slot.layer_ref[1]][0]["layers"][slot.layer_ref[2]]
        if slot.layer_ref[0] == "asset"
        else empty["layers"][slot.layer_ref[1]]
    )
    items = layer["shapes"]
    for idx in slot.group_path:
        items = items[idx]["it"]
    assert not any(it.get("ty") == "sh" for it in items)
    assert render.frame_png(empty, frame=0, size=64)


# ------------------------------------------------------------------ библиотека шаблонов


@pytest.mark.parametrize("path", LIBRARY, ids=[os.path.basename(p) for p in LIBRARY])
def test_library_template_renders_text_on_every_frame(path):
    tpl = load(path)
    anim = apply_text(tpl, "Привет", TextStyle())
    only = text_only(anim)
    seen = [ink_center(only, f, 192) for f in frames_of(tpl, 6)]
    assert any(c is not None for c in seen), "текст не виден ни на одном кадре"


@pytest.mark.parametrize("path", LIBRARY, ids=[os.path.basename(p) for p in LIBRARY])
def test_library_template_anchor_independent_of_text(path):
    """Разный текст — одна и та же траектория центра: якорь держит шаблон, а не строка."""
    tpl = load(path)
    a = text_only(apply_text(tpl, "Да", TextStyle()))
    b = text_only(apply_text(tpl, "Совсем другой текст", TextStyle()))
    pairs = [
        (ink_center(a, f, 192), ink_center(b, f, 192))
        for f in frames_of(tpl, 6)
    ]
    checked = 0
    for ca, cb in pairs:
        if ca is None or cb is None:
            continue
        assert abs(ca[0] - cb[0]) < 3.0 and abs(ca[1] - cb[1]) < 3.0
        checked += 1
    assert checked >= 3


@pytest.mark.parametrize("path", LIBRARY, ids=[os.path.basename(p) for p in LIBRARY])
def test_library_template_fits_telegram_limits(path):
    anim = apply_text(load(path), "Привет мир", TextStyle())
    payload, report = render.pack(anim)
    assert report.ok, report.problems
    assert len(payload) < render.TGS_MAX_BYTES
    emoji = render.resize(anim, render.CUSTOM_EMOJI_SIZE)
    payload_100, report_100 = render.pack(emoji)
    assert report_100.ok, report_100.problems


# ------------------------------------------------------------------------ геометрия


def test_text_fits_and_centers_in_box():
    box = (56.0, 156.0, 400.0, 200.0)
    anim = {
        "v": "5.7.0", "fr": 30, "ip": 0, "op": 30, "w": 512, "h": 512, "nm": "t",
        "ddd": 0, "assets": [], "layers": [
            {
                "ddd": 0, "ind": 1, "ty": 4, "nm": "t", "sr": 1,
                "ks": {
                    "o": {"a": 0, "k": 100}, "r": {"a": 0, "k": 0},
                    "p": {"a": 0, "k": [0, 0, 0]}, "a": {"a": 0, "k": [0, 0, 0]},
                    "s": {"a": 0, "k": [100, 100, 100]},
                },
                "ao": 0,
                "shapes": [build_text_group("ОФЫ", TextStyle(fill=(1, 1, 1)), box)],
                "ip": 0, "op": 30, "st": 0, "bm": 0,
            }
        ],
    }
    img = Image.open(io.BytesIO(render.frame_png(anim, 0, 512))).convert("RGBA")
    x0, y0, x1, y1 = img.split()[3].getbbox()
    assert abs((x0 + x1) / 2 - (box[0] + box[2] / 2)) < 2
    assert abs((y0 + y1) / 2 - (box[1] + box[3] / 2)) < 2
    assert x0 >= box[0] - 1 and x1 <= box[0] + box[2] + 1
    assert y0 >= box[1] - 1 and y1 <= box[1] + box[3] + 1


def test_outline_scales_together_with_letters():
    """Обводка живёт в тех же координатах, что и буквы: их соотношение не «прыгает»."""
    assert LIBRARY, "в библиотеке нет шаблонов"
    tpl = load(LIBRARY[0])
    plain = text_only(apply_text(tpl, "ПРИВЕТ", TextStyle()))
    outlined = text_only(
        apply_text(tpl, "ПРИВЕТ", TextStyle(stroke=(0, 0, 0), stroke_width=0.06))
    )
    ratios = []
    for f in frames_of(tpl, 6):
        img_p = Image.open(io.BytesIO(render.frame_png(plain, f, 512))).convert("RGBA").split()[3].getbbox()
        img_o = Image.open(io.BytesIO(render.frame_png(outlined, f, 512))).convert("RGBA").split()[3].getbbox()
        if not img_p or not img_o:
            continue
        ratios.append((img_o[3] - img_o[1]) / max(img_p[3] - img_p[1], 1))
    assert len(ratios) >= 3
    assert max(ratios) - min(ratios) < 0.1, ratios


def test_long_text_wraps_into_lines():
    long_layout = layout_text("совсем длинная надпись на несколько слов", TextStyle(), target_ratio=3.0)
    assert long_layout.lines > 1
    assert layout_text("да", TextStyle(), target_ratio=3.0).lines == 1
