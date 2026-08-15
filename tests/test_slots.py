"""Поиск слота в разной разметке шаблонов и корректность цепочки масштабов."""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.template import (  # noqa: E402
    TEXT_GROUP_NAME,
    accumulated_scale,
    apply_text,
    find_slot,
    strip_text,
    text_metrics,
)
from app.text_engine import TextStyle  # noqa: E402
from tests import fixtures as fx  # noqa: E402


@pytest.mark.parametrize(
    "names",
    [
        ("п", "р", "и", "в"),            # имена-символы, как в шаблонах с флагом
        ("y", "y 2", "t", "t 3"),        # дубли глифов из After Effects
        ("letter_a", "letter_b", "letter_c"),
        ("глиф м", "глиф и", "глиф р"),
        ("Группа 1", "Группа 2", "Группа 3", "Группа 4"),  # вообще без подсказок в именах
    ],
)
def test_glyph_run_found_by_names_and_geometry(names):
    anim = fx.nested_text_template(names)
    slot = find_slot(anim)
    assert slot.source == "glyphs"
    assert slot.layer_ref[0] == "asset" and slot.layer_ref[1] == "inner"
    # Рамка охватывает всю строку: ширина заметно больше высоты одного «глифа».
    assert slot.box[2] > slot.box[3]


def test_scale_chain_walks_all_precomps_and_animated_parent():
    """Масштаб слоя × вложенные прекомпы × анимированный нулевой родитель."""
    anim = fx.nested_text_template(inner_scale=50.0, outer_scale=200.0, null_scale=((0, 100), (59, 300)))
    slot = find_slot(anim)
    # 0.5 (слой) × 2.0 (внешний прекомп) × 2.0 (родитель 100→300 % в среднем за клип)
    assert slot.scale_xy[0] == pytest.approx(2.0, rel=0.05)
    assert slot.scale_xy[1] == pytest.approx(2.0, rel=0.05)

    flat = fx.animation([fx.shape_layer([fx.group("wrap", fx.word(("а", "б")))], scale=100.0)])
    assert accumulated_scale(flat, find_slot(flat).layer_ref, find_slot(flat).group_path)[0] == pytest.approx(1.0)


def test_group_path_scale_counts_in_metrics():
    """Масштаб групп по пути тоже влияет на оценку кегля в пикселях."""
    small = fx.nested_text_template(inner_scale=50.0, outer_scale=100.0)
    big = fx.nested_text_template(inner_scale=200.0, outer_scale=100.0)
    m_small = text_metrics(small, "Привет", TextStyle())
    m_big = text_metrics(big, "Привет", TextStyle())
    assert m_big.height_px == pytest.approx(m_small.height_px * 4, rel=0.05)


def test_strip_keeps_neighbours_and_apply_inserts_in_place():
    """Рядом с глифами живут маски и merge paths — их сносить нельзя."""
    decor = [
        {"ty": "mm", "mm": 1, "nm": "Объединить контуры"},
        fx.group("подложка", [fx.rect_shape(-300, -300, 20, 20, "bg")]),
    ]
    anim = fx.nested_text_template(("а", "б", "в"), extra_items=decor)
    empty, slot = strip_text(anim)

    layer = [a for a in empty["assets"] if a["id"] == "inner"][0]["layers"][slot.layer_ref[2]]
    items = layer["shapes"]
    for idx in slot.group_path:
        items = items[idx]["it"]
    kinds = [(it.get("ty"), it.get("nm")) for it in items]
    assert ("mm", "Объединить контуры") in kinds
    assert ("gr", "подложка") in kinds
    assert not any(nm in ("а", "б", "в") for _, nm in kinds)

    filled = apply_text(empty, "тест", TextStyle())
    layer = [a for a in filled["assets"] if a["id"] == "inner"][0]["layers"][slot.layer_ref[2]]
    items = layer["shapes"]
    for idx in slot.group_path:
        items = items[idx]["it"]
    names = [it.get("nm") for it in items]
    assert TEXT_GROUP_NAME in names
    assert names.index(TEXT_GROUP_NAME) == slot.insert_at
    assert "Объединить контуры" in names and "подложка" in names


def test_reapply_text_does_not_pile_up_groups():
    anim = fx.nested_text_template(("а", "б"))
    empty, _ = strip_text(anim)
    once = apply_text(empty, "раз", TextStyle())
    twice = apply_text(once, "два", TextStyle())
    layer = [a for a in twice["assets"] if a["id"] == "inner"][0]["layers"][0]
    items = layer["shapes"][0]["it"]
    assert sum(1 for it in items if it.get("nm") == TEXT_GROUP_NAME) == 1


def test_named_and_empty_placeholder_layers():
    named = fx.animation([fx.shape_layer([], name="#text")])
    assert find_slot(named).source in {"named", "placeholder"}

    empty_layer = fx.shape_layer([], name="Слой-фигура 1")
    empty_layer["ks"]["a"]["k"] = [500, 500, 0]
    anim = fx.animation([empty_layer])
    slot = find_slot(anim)
    assert slot.source == "placeholder"
    assert slot.box[2] == pytest.approx(920.0, rel=0.01)
