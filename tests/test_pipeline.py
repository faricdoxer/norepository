"""Проверки движка: слот, вписывание в рамку, привязка текста к анимации, лимиты .tgs."""

from __future__ import annotations

import copy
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
SAMPLE = os.path.join(ROOT, "assets", "sample_flag_with_text.json")


@pytest.fixture(scope="module")
def sample() -> dict:
    with open(SAMPLE, "r", encoding="utf-8") as fh:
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
        for asset in out["assets"]:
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
    out["layers"] = keep
    return out


def test_slot_detected_on_real_template(sample):
    slot = find_slot(sample)
    assert slot.source == "glyphs"
    assert slot.layer_ref[0] == "asset"
    assert slot.box[2] > 50 and slot.box[3] > 10


def test_strip_removes_glyphs_but_keeps_slot(sample):
    empty, slot = strip_text(sample)
    layer = [
        l
        for a in empty["assets"]
        if a.get("id") == slot.layer_ref[1]
        for l in [a["layers"][slot.layer_ref[2]]]
    ][0]
    items = layer["shapes"]
    for idx in slot.group_path:
        items = items[idx]["it"]
    assert all(it.get("ty") == "tr" for it in items)
    assert render.frame_png(empty, frame=0, size=64)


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


def test_text_follows_template_animation(sample):
    """Наш текст должен двигаться кадр в кадр так же, как оригинальная надпись."""
    ours = apply_text(strip_text(sample)[0], "Привет мир", TextStyle(font="Nunito-ExtraBold.ttf"))
    a, b = text_only(sample), text_only(ours)
    frames = [0, 20, 45, 70, 95, 120, 150, 179]
    deltas = []
    for f in frames:
        ca, cb = ink_center(a, f), ink_center(b, f)
        assert ca and cb, f"на кадре {f} текст не отрисован"
        deltas.append((cb[0] - ca[0], cb[1] - ca[1]))
    dx = [d[0] for d in deltas]
    dy = [d[1] for d in deltas]
    # Смещение относительно оригинала постоянно => текст жёстко сидит на эмодзи.
    assert max(dx) - min(dx) < 3.0, dx
    assert max(dy) - min(dy) < 3.0, dy


def test_tgs_within_telegram_limits(sample):
    anim = apply_text(strip_text(sample)[0], "Привет мир", TextStyle())
    payload, report = render.pack(anim)
    assert report.ok, report.problems
    assert len(payload) < render.TGS_MAX_BYTES


def test_long_text_wraps_into_lines():
    long_layout = layout_text("совсем длинная надпись на несколько слов", TextStyle(), target_ratio=3.0)
    assert long_layout.lines > 1
    short = layout_text("да", TextStyle(), target_ratio=3.0)
    assert short.lines == 1
