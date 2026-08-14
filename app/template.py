"""Шаблоны Lottie: поиск текстового слота, подстановка текста, импорт новых шаблонов.

Ключевая идея: текст вставляется ровно в ту группу шаблона, где он был у автора,
поэтому все родительские трансформы и анимации (нулевые объекты, прекомпы, wave)
действуют на него автоматически — текст не «съезжает» с эмодзи ни на одном кадре.
"""

from __future__ import annotations

import copy
import json
import os
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, Iterator

from .text_engine import TextStyle, build_text_group

SLOT_KEY = "tgsTextSlot"
META_KEY = "tgsMeta"
TEXT_GROUP_NAME = "#TEXT"
_TEXT_LAYER_RE = re.compile(r"^[#\s]*(text|txt|текст|надпись)\b", re.IGNORECASE)


@dataclass
class TextSlot:
    """Куда и как класть текст внутри шаблона."""

    # Где живёт слой: ("root", index) либо ("asset", asset_id, index)
    layer_ref: list[Any]
    # Путь до группы-контейнера внутри layer["shapes"]; пустой — текст кладём в сам слой
    group_path: list[int] = field(default_factory=list)
    # Прямоугольник (x, y, w, h) в координатах контейнера
    box: list[float] = field(default_factory=lambda: [-200.0, -60.0, 400.0, 120.0])
    # Накопленный масштаб контейнера относительно композиции (для пропорций переноса строк)
    scale_xy: list[float] = field(default_factory=lambda: [1.0, 1.0])
    style: dict[str, Any] = field(default_factory=dict)
    source: str = "auto"

    @classmethod
    def from_dict(cls, data: dict) -> "TextSlot":
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- поиск


def _iter_layers(anim: dict) -> Iterator[tuple[list[Any], dict]]:
    for i, layer in enumerate(anim.get("layers", [])):
        yield ["root", i], layer
    for asset in anim.get("assets", []):
        if "layers" not in asset:
            continue
        for i, layer in enumerate(asset["layers"]):
            yield ["asset", asset.get("id"), i], layer


def _resolve_layer(anim: dict, ref: list[Any]) -> dict:
    if ref[0] == "root":
        return anim["layers"][ref[1]]
    for asset in anim.get("assets", []):
        if asset.get("id") == ref[1]:
            return asset["layers"][ref[2]]
    raise KeyError(f"Слой {ref} не найден")


def _static(prop: dict | None, default):
    if not prop:
        return default
    k = prop.get("k")
    if prop.get("a"):
        k = k[0].get("s", default) if isinstance(k, list) and k else default
    return k if k is not None else default


def _is_glyph_group(item: dict) -> bool:
    """Группа-глиф: в After Effects такая группа названа самим символом («ж», «2», «!»)."""
    if item.get("ty") != "gr":
        return False
    name = re.sub(r"\s+\d+$", "", str(item.get("nm") or "").strip())
    if len(name) != 1 or name.isspace():
        return False
    if not (name.isalnum() or unicodedata.category(name)[0] in "PS"):
        return False
    return any(sub.get("ty") == "sh" for sub in item.get("it", []))


def _group_bbox(items: list[dict], scale: tuple[float, float] = (1.0, 1.0)) -> tuple[float, ...] | None:
    """Габариты всех контуров внутри списка элементов (с учётом вложенных tr)."""
    minx = miny = float("inf")
    maxx = maxy = float("-inf")

    def walk(its: list[dict], off: tuple[float, float], sc: tuple[float, float]) -> None:
        nonlocal minx, miny, maxx, maxy
        tr = next((i for i in its if i.get("ty") == "tr"), None)
        if tr is not None:
            p = _static(tr.get("p"), [0, 0])
            a = _static(tr.get("a"), [0, 0])
            s = _static(tr.get("s"), [100, 100])
            sc = (sc[0] * s[0] / 100.0, sc[1] * s[1] / 100.0)
            off = (
                off[0] + p[0] * sc[0] / max(s[0] / 100.0, 1e-9) - a[0] * sc[0],
                off[1] + p[1] * sc[1] / max(s[1] / 100.0, 1e-9) - a[1] * sc[1],
            )
        for it in its:
            if it.get("ty") == "gr":
                walk(it.get("it", []), off, sc)
            elif it.get("ty") == "sh":
                k = it.get("ks", {}).get("k")
                if isinstance(k, list):
                    k = k[0].get("s", [{}])[0] if k else {}
                for vx, vy in (k or {}).get("v", []):
                    x, y = off[0] + vx * sc[0], off[1] + vy * sc[1]
                    minx, maxx = min(minx, x), max(maxx, x)
                    miny, maxy = min(miny, y), max(maxy, y)

    walk(items, (0.0, 0.0), (1.0, 1.0))
    if minx == float("inf"):
        return None
    return (minx, miny, maxx - minx, maxy - miny)


def _capture_style(items: list[dict]) -> dict:
    """Достаёт цвет заливки и обводки из существующих глифов шаблона."""
    style: dict[str, Any] = {}

    def walk(its: list[dict]) -> None:
        for it in its:
            if it.get("ty") == "gr":
                walk(it.get("it", []))
            elif it.get("ty") == "fl" and "fill" not in style:
                style["fill"] = [round(c, 4) for c in _static(it.get("c"), [1, 1, 1, 1])[:3]]
            elif it.get("ty") == "st" and "stroke" not in style:
                style["stroke"] = [round(c, 4) for c in _static(it.get("c"), [0, 0, 0, 1])[:3]]

    walk(items)
    return style


def _find_glyph_container(layer: dict) -> tuple[list[int], list[dict]] | None:
    """Группа, непосредственно содержащая глифы текста, и путь до неё."""

    def walk(items: list[dict], path: list[int]) -> tuple[list[int], list[dict]] | None:
        glyphs = [i for i in items if _is_glyph_group(i)]
        if len(glyphs) >= 1 and len(glyphs) >= len([i for i in items if i.get("ty") == "gr"]) / 2:
            return path, items
        for idx, it in enumerate(items):
            if it.get("ty") == "gr":
                found = walk(it.get("it", []), path + [idx])
                if found:
                    return found
        return None

    return walk(layer.get("shapes", []), [])


def _layer_scale_chain(anim: dict, ref: list[Any], layer: dict) -> tuple[float, float]:
    s = _static(layer.get("ks", {}).get("s"), [100, 100, 100])
    sx, sy = s[0] / 100.0, s[1] / 100.0
    if ref[0] == "asset":
        for _, host in _iter_layers(anim):
            if host.get("refId") == ref[1]:
                hs = _static(host.get("ks", {}).get("s"), [100, 100, 100])
                sx *= hs[0] / 100.0
                sy *= hs[1] / 100.0
                break
    return sx, sy


def find_slot(anim: dict) -> TextSlot:
    """Определяет слот: из метаданных, из существующего текста, из пустого слоя-заглушки."""
    if SLOT_KEY in anim:
        return TextSlot.from_dict(anim[SLOT_KEY])

    # 1. Шаблон, в котором текст уже есть: садимся ровно на его место.
    for ref, layer in _iter_layers(anim):
        if layer.get("ty") != 4:
            continue
        found = _find_glyph_container(layer)
        if not found:
            continue
        path, items = found
        box = _group_bbox([i for i in items if i.get("ty") == "gr"])
        if not box:
            continue
        return TextSlot(
            layer_ref=ref,
            group_path=path,
            box=[round(v, 3) for v in box],
            scale_xy=list(_layer_scale_chain(anim, ref, layer)),
            style=_capture_style(items),
            source="glyphs",
        )

    # 2. Слой-заглушка: пустой shape-слой или слой с говорящим именем.
    for ref, layer in _iter_layers(anim):
        if layer.get("ty") != 4:
            continue
        named = bool(_TEXT_LAYER_RE.match(str(layer.get("nm") or "")))
        empty = not layer.get("shapes")
        if not (named or empty):
            continue
        a = _static(layer.get("ks", {}).get("a"), [0, 0, 0])
        span = max(abs(a[0]), abs(a[1])) * 2 or 512.0
        w, h = span * 0.92, span * 0.42
        return TextSlot(
            layer_ref=ref,
            group_path=[],
            box=[a[0] - w / 2, a[1] - h / 2, w, h],
            scale_xy=list(_layer_scale_chain(anim, ref, layer)),
            style={},
            source="placeholder" if empty else "named",
        )

    # 3. Ничего не нашли — центр композиции.
    w, h = anim.get("w", 512), anim.get("h", 512)
    return TextSlot(
        layer_ref=["root", len(anim.get("layers", []))],
        group_path=[],
        box=[w * 0.06, h * 0.34, w * 0.88, h * 0.32],
        scale_xy=[1.0, 1.0],
        style={},
        source="fallback",
    )


# --------------------------------------------------------------------- подстановка


def _container(layer: dict, path: list[int]) -> list[dict]:
    items = layer.setdefault("shapes", [])
    for idx in path:
        items = items[idx]["it"]
    return items


def apply_text(anim: dict, text: str, style: TextStyle, slot: TextSlot | None = None) -> dict:
    """Возвращает копию анимации с текстом пользователя в слоте шаблона."""
    result = copy.deepcopy(anim)
    slot = slot or find_slot(result)

    if slot.style.get("fill") and style.fill is None:
        style = copy.copy(style)
        style.fill = tuple(slot.style["fill"])
    if style.fill is None:
        style = copy.copy(style)
        style.fill = (1.0, 1.0, 1.0)

    group = build_text_group(
        text,
        style,
        box=tuple(slot.box),
        name=TEXT_GROUP_NAME,
        scale_xy=tuple(slot.scale_xy),
    )

    if slot.layer_ref[0] == "root" and slot.layer_ref[1] >= len(result.get("layers", [])):
        # Слот-заглушка: добавляем собственный слой поверх композиции.
        result.setdefault("layers", []).insert(
            0,
            {
                "ddd": 0,
                "ind": len(result.get("layers", [])) + 1,
                "ty": 4,
                "nm": TEXT_GROUP_NAME,
                "sr": 1,
                "ks": {
                    "o": {"a": 0, "k": 100},
                    "r": {"a": 0, "k": 0},
                    "p": {"a": 0, "k": [0, 0, 0]},
                    "a": {"a": 0, "k": [0, 0, 0]},
                    "s": {"a": 0, "k": [100, 100, 100]},
                },
                "ao": 0,
                "shapes": [group],
                "ip": result.get("ip", 0),
                "op": result.get("op", 60),
                "st": 0,
                "bm": 0,
            },
        )
        return result

    layer = _resolve_layer(result, slot.layer_ref)
    items = _container(layer, slot.group_path)
    keep = [it for it in items if it.get("ty") == "tr"]
    items[:] = [group] + keep
    return result


# ------------------------------------------------------------------------- импорт


def strip_text(anim: dict) -> tuple[dict, TextSlot]:
    """Делает из шаблона с текстом пустой шаблон со слотом (для импорта чужих файлов)."""
    slot = find_slot(anim)
    result = copy.deepcopy(anim)
    if slot.source == "glyphs":
        layer = _resolve_layer(result, slot.layer_ref)
        items = _container(layer, slot.group_path)
        items[:] = [it for it in items if it.get("ty") == "tr"]
    result[SLOT_KEY] = slot.to_dict()
    return result, slot


def load_template(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save_template(anim: dict, path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(anim, fh, ensure_ascii=False, separators=(",", ":"))
