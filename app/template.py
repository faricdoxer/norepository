"""Шаблоны Lottie: поиск текстового слота, подстановка текста, импорт новых шаблонов.

Ключевая идея: текст вставляется ровно в ту группу шаблона, где он был у автора,
поэтому все родительские трансформы и анимации (нулевые объекты, прекомпы, wave)
действуют на него автоматически — текст не «съезжает» с эмодзи ни на одном кадре.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import statistics
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, Iterator, Sequence

from .text_engine import TextStyle, build_text_group, layout_text

SLOT_KEY = "tgsTextSlot"
META_KEY = "tgsMeta"
TEXT_GROUP_NAME = "#TEXT"
_TEXT_LAYER_RE = re.compile(r"^[#\s]*(text|txt|текст|надпись)\b", re.IGNORECASE)
# «y 2», «letter_a», «glyph A», «char-05», «символ м» — всё это имена глифов у разных авторов
_GLYPH_PREFIX_RE = re.compile(r"^(letter|glyph|char|symbol|буква|символ|глиф)[\s_.-]*", re.IGNORECASE)
_GLYPH_SUFFIX_RE = re.compile(r"[\s_.-]*\d+$")


@dataclass
class TextSlot:
    """Куда и как класть текст внутри шаблона."""

    # Где живёт слой: ("root", index) либо ("asset", asset_id, index)
    layer_ref: list[Any]
    # Путь до группы-контейнера внутри layer["shapes"]; пустой — текст кладём в сам слой
    group_path: list[int] = field(default_factory=list)
    # Прямоугольник (x, y, w, h) в координатах контейнера
    box: list[float] = field(default_factory=lambda: [-200.0, -60.0, 400.0, 120.0])
    # Накопленный масштаб контейнера относительно композиции (пропорции + оценка кегля в px)
    scale_xy: list[float] = field(default_factory=lambda: [1.0, 1.0])
    # Куда вставлять группу с текстом среди соседних элементов контейнера
    insert_at: int = 0
    # На сколько рамке разрешено подрасти по высоте, когда текст переносится на 2–3 строки
    height_grow: float = 1.25
    style: dict[str, Any] = field(default_factory=dict)
    source: str = "auto"

    @classmethod
    def from_dict(cls, data: dict) -> "TextSlot":
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TextMetrics:
    """Во что превратится текст в этом слоте — чтобы предупредить о мелком кегле."""

    lines: int
    height_px: float
    width_px: float
    fit: float


# --------------------------------------------------------------------------- утилиты


def _iter_layers(anim: dict) -> Iterator[tuple[list[Any], dict]]:
    for i, layer in enumerate(anim.get("layers", [])):
        yield ["root", i], layer
    for asset in anim.get("assets", []):
        if "layers" not in asset:
            continue
        for i, layer in enumerate(asset["layers"]):
            yield ["asset", asset.get("id"), i], layer


def _layer_list(anim: dict, ref: Sequence[Any]) -> list[dict]:
    if ref[0] == "root":
        return anim.get("layers", [])
    for asset in anim.get("assets", []):
        if asset.get("id") == ref[1]:
            return asset.get("layers", [])
    raise KeyError(f"Прекомп {ref[1]} не найден")


def _resolve_layer(anim: dict, ref: Sequence[Any]) -> dict:
    layers = _layer_list(anim, ref)
    return layers[ref[-1]]


def _value_at(prop: dict | None, t: float, default):
    """Значение свойства на кадре t: между ключами интерполируем линейно.

    Точная бизье-интерполяция здесь не нужна — значение идёт только в оценку
    масштаба и пропорций слота, а не в саму анимацию.
    """
    if not prop:
        return default
    k = prop.get("k")
    if not prop.get("a"):
        return k if k is not None else default
    if not isinstance(k, list) or not k:
        return default

    prev = k[0]
    for kf in k:
        if kf.get("t", 0) <= t:
            prev = kf
        else:
            nxt = kf
            start = prev.get("s", prev.get("e", default))
            end = nxt.get("s", prev.get("e", start))
            span = (nxt.get("t", 0) - prev.get("t", 0)) or 1
            f = max(0.0, min(1.0, (t - prev.get("t", 0)) / span))
            if isinstance(start, list) and isinstance(end, list) and len(start) == len(end):
                return [a + (b - a) * f for a, b in zip(start, end)]
            return start
    return prev.get("s", prev.get("e", default))


def _static(prop: dict | None, default):
    return _value_at(prop, 0.0, default)


def _scale_of(prop: dict | None, t: float) -> tuple[float, float]:
    s = _value_at(prop, t, [100, 100, 100]) or [100, 100, 100]
    return float(s[0]) / 100.0, float(s[1]) / 100.0


def _mean_scale(prop: dict | None, anim: dict, samples: int = 9) -> tuple[float, float]:
    """Средний масштаб за время анимации — устойчивее одного кадра при пульсации."""
    if not prop or not prop.get("a"):
        return _scale_of(prop, 0.0)
    ip, op = anim.get("ip", 0), anim.get("op", 60)
    pts = [ip + (op - ip) * i / (samples - 1) for i in range(samples)]
    values = [_scale_of(prop, t) for t in pts]
    return (
        statistics.fmean(v[0] for v in values),
        statistics.fmean(v[1] for v in values),
    )


# ------------------------------------------------------ накопленный масштаб до композиции


def _layer_chain_scale(anim: dict, ref: Sequence[Any], seen: frozenset[str]) -> tuple[float, float]:
    """Масштаб слоя с учётом его родителей и всех прекомпов, в которые он вложен."""
    layers = _layer_list(anim, ref)
    layer = layers[ref[-1]]

    sx, sy = _mean_scale(layer.get("ks", {}).get("s"), anim)
    parent_ind = layer.get("parent")
    visited_parents: set[int] = set()
    while parent_ind is not None and parent_ind not in visited_parents:
        visited_parents.add(parent_ind)
        parent = next((l for l in layers if l.get("ind") == parent_ind), None)
        if parent is None:
            break
        psx, psy = _mean_scale(parent.get("ks", {}).get("s"), anim)
        sx, sy = sx * psx, sy * psy
        parent_ind = parent.get("parent")

    if ref[0] == "asset" and ref[1] not in seen:
        for host_ref, host in _iter_layers(anim):
            if host.get("refId") != ref[1]:
                continue
            hsx, hsy = _layer_chain_scale(anim, host_ref, seen | {ref[1]})
            return sx * hsx, sy * hsy
    return sx, sy


def _group_path_scale(layer: dict, group_path: Sequence[int], anim: dict) -> tuple[float, float]:
    """Масштаб, который накапливают трансформы групп по пути до контейнера."""
    sx = sy = 1.0
    items = layer.get("shapes", [])
    for idx in group_path:
        group = items[idx]
        tr = next((i for i in group.get("it", []) if i.get("ty") == "tr"), None)
        if tr is not None:
            gsx, gsy = _mean_scale(tr.get("s"), anim)
            sx, sy = sx * gsx, sy * gsy
        items = group.get("it", [])
    return sx, sy


def accumulated_scale(anim: dict, ref: Sequence[Any], group_path: Sequence[int]) -> tuple[float, float]:
    """Во сколько раз координаты контейнера крупнее пикселей итоговой композиции.

    Обходим всю цепочку: трансформы групп → слой → его родители по `parent`
    → слои-хосты прекомпов, и так рекурсивно до корневой композиции.
    """
    layer = _resolve_layer(anim, ref)
    lsx, lsy = _layer_chain_scale(anim, ref, frozenset())
    gsx, gsy = _group_path_scale(layer, group_path, anim)
    return lsx * gsx, lsy * gsy


# ---------------------------------------------------------------------- габариты фигур


def _shape_points(item: dict) -> Iterator[tuple[float, float]]:
    k = item.get("ks", {}).get("k")
    if isinstance(k, list):  # анимированный контур — берём первый ключ
        k = (k[0].get("s") or [{}])[0] if k else {}
    for v in (k or {}).get("v", []) or []:
        yield float(v[0]), float(v[1])


def _bbox_of(items: Sequence[dict], apply_own_tr: bool = True) -> tuple[float, float, float, float] | None:
    """Габариты контуров списка элементов с учётом вложенных групповых трансформов."""
    minx = miny = math.inf
    maxx = maxy = -math.inf

    def walk(its: Sequence[dict], off: tuple[float, float], sc: tuple[float, float], own_tr: bool) -> None:
        nonlocal minx, miny, maxx, maxy
        tr = next((i for i in its if i.get("ty") == "tr"), None) if own_tr else None
        if tr is not None:
            p = _static(tr.get("p"), [0, 0])
            a = _static(tr.get("a"), [0, 0])
            s = _scale_of(tr.get("s"), 0.0)
            new_sc = (sc[0] * s[0], sc[1] * s[1])
            off = (off[0] + p[0] * sc[0] - a[0] * new_sc[0], off[1] + p[1] * sc[1] - a[1] * new_sc[1])
            sc = new_sc
        for it in its:
            if it.get("ty") == "gr":
                walk(it.get("it", []), off, sc, True)
            elif it.get("ty") == "sh":
                for vx, vy in _shape_points(it):
                    x, y = off[0] + vx * sc[0], off[1] + vy * sc[1]
                    minx, maxx = min(minx, x), max(maxx, x)
                    miny, maxy = min(miny, y), max(maxy, y)

    walk(items, (0.0, 0.0), (1.0, 1.0), apply_own_tr)
    if minx is math.inf or minx == math.inf:
        return None
    return (minx, miny, maxx - minx, maxy - miny)


# ------------------------------------------------------------------- детектор надписи


def _clean_glyph_name(raw: str) -> str:
    name = _GLYPH_SUFFIX_RE.sub("", _GLYPH_PREFIX_RE.sub("", str(raw or "").strip()))
    return name.strip()


def _looks_like_glyph_name(raw: str) -> bool:
    name = _clean_glyph_name(raw)
    if not 1 <= len(name) <= 2:
        return False
    return all(ch.isalnum() or unicodedata.category(ch)[0] in "PS" for ch in name)


def _has_shape(item: dict) -> bool:
    if item.get("ty") == "sh":
        return True
    return any(_has_shape(sub) for sub in item.get("it", []) if isinstance(sub, dict))


Entry = tuple[int, dict, tuple[float, float, float, float]]


def _text_run(entries: Sequence[Entry]) -> tuple[list[Entry], float]:
    """Выделяет из соседних фигур те, что складываются в строку, и оценивает уверенность.

    Имена глифов — сильный, но необязательный признак: чужие шаблоны называют группы
    и «letter_a», и просто «Группа 7». Поэтому основной сигнал геометрический: фигуры
    сопоставимы по высоте, сидят на общей базовой линии и вытянуты в строку. Всё, что
    в этот кластер не попало (подложки, блики, декор), остаётся в шаблоне нетронутым.
    """
    if not entries:
        return [], 0.0
    if len(entries) == 1:
        named = _looks_like_glyph_name(entries[0][1].get("nm"))
        return (list(entries), 2.0) if named else ([], 0.0)

    heights = sorted(b[3] for _, _, b in entries)
    h_med = statistics.median(heights) or 1e-6
    by_height = [e for e in entries if 0.35 * h_med <= e[2][3] <= 2.5 * h_med]
    if len(by_height) < 2:
        return [], 0.0

    cy_med = statistics.median(b[1] + b[3] / 2 for _, _, b in by_height)
    inliers = [e for e in by_height if abs(e[2][1] + e[2][3] / 2 - cy_med) <= 0.8 * h_med]
    if len(inliers) < 2:
        return [], 0.0

    named = sum(1 for _, it, _ in inliers if _looks_like_glyph_name(it.get("nm")))
    score = 0.5
    if named / len(inliers) >= 0.6:
        score += 2.0

    mean_h = statistics.fmean(b[3] for _, _, b in inliers) or 1e-6
    if statistics.pstdev([b[3] for _, _, b in inliers]) / mean_h < 0.75:
        score += 0.75
    if statistics.pstdev([b[1] + b[3] / 2 for _, _, b in inliers]) < 0.45 * mean_h:
        score += 1.0

    xs = sorted((b[0], b[0] + b[2]) for _, _, b in inliers)
    span = xs[-1][1] - xs[0][0]
    overlaps = sum(1 for a, b in zip(xs, xs[1:]) if b[0] < a[1] - 0.35 * (a[1] - a[0]))
    if span > 1.4 * mean_h and overlaps <= len(inliers) / 3:
        score += 1.0
    return inliers, score


def _find_text_run(layer: dict) -> tuple[list[int], list[dict], list[int], float] | None:
    """Ищет контейнер с надписью: путь, элементы, индексы глифов и уверенность."""
    best: tuple[float, list[int], list[dict], list[int]] | None = None

    def visit(items: list[dict], path: list[int]) -> None:
        nonlocal best
        entries: list[Entry] = []
        for idx, it in enumerate(items):
            if it.get("ty") not in ("gr", "sh") or not _has_shape(it):
                continue
            bbox = _bbox_of([it])
            if bbox and bbox[2] > 0 and bbox[3] > 0:
                entries.append((idx, it, bbox))
        inliers, raw = _text_run(entries)
        if inliers:
            # При равном счёте выигрывает более глубокий контейнер: это самая
            # внутренняя группа с глифами, а не обёртка вокруг неё.
            score = raw + 0.01 * len(path)
            if score >= 2.0 and (best is None or score >= best[0]):
                best = (score, path, items, [i for i, _, _ in inliers])
        for idx, it in enumerate(items):
            if it.get("ty") == "gr":
                visit(it.get("it", []), path + [idx])

    visit(layer.get("shapes", []), [])
    if best is None:
        return None
    score, path, items, indices = best
    return path, items, indices, score


def _capture_style(items: Sequence[dict]) -> dict:
    """Достаёт цвет заливки и обводки из существующих глифов шаблона."""
    style: dict[str, Any] = {}

    def walk(its: Sequence[dict]) -> None:
        for it in its:
            if it.get("ty") == "gr":
                walk(it.get("it", []))
            elif it.get("ty") == "fl" and "fill" not in style:
                style["fill"] = [round(float(c), 4) for c in (_static(it.get("c"), [1, 1, 1, 1]) or [])[:3]]
            elif it.get("ty") == "st" and "stroke" not in style:
                style["stroke"] = [round(float(c), 4) for c in (_static(it.get("c"), [0, 0, 0, 1]) or [])[:3]]

    walk(items)
    return style


def find_slot(anim: dict) -> TextSlot:
    """Определяет слот: из метаданных, из существующего текста, из пустого слоя-заглушки."""
    if SLOT_KEY in anim:
        return TextSlot.from_dict(anim[SLOT_KEY])

    # 1. Шаблон, в котором текст уже есть: садимся ровно на его место.
    best: tuple[float, TextSlot] | None = None
    for ref, layer in _iter_layers(anim):
        if layer.get("ty") != 4:
            continue
        found = _find_text_run(layer)
        if not found:
            continue
        path, items, indices, score = found
        box = _bbox_of([items[i] for i in indices], apply_own_tr=False)
        if not box:
            continue
        slot = TextSlot(
            layer_ref=list(ref),
            group_path=path,
            box=[round(v, 3) for v in box],
            scale_xy=[round(v, 5) for v in accumulated_scale(anim, ref, path)],
            insert_at=min(indices),
            style=_capture_style([items[i] for i in indices]),
            source="glyphs",
        )
        if best is None or score > best[0]:
            best = (score, slot)
    if best is not None:
        return best[1]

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
            layer_ref=list(ref),
            group_path=[],
            box=[a[0] - w / 2, a[1] - h / 2, w, h],
            scale_xy=[round(v, 5) for v in accumulated_scale(anim, ref, [])],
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


def _container(layer: dict, path: Sequence[int]) -> list[dict]:
    items = layer.setdefault("shapes", [])
    for idx in path:
        items = items[idx]["it"]
    return items


def _resolved_style(slot: TextSlot, style: TextStyle) -> TextStyle:
    if style.fill is None:
        style = copy.copy(style)
        style.fill = tuple(slot.style.get("fill") or (1.0, 1.0, 1.0))
    return style


def text_metrics(anim: dict, text: str, style: TextStyle, slot: TextSlot | None = None) -> TextMetrics:
    """Оценивает, какого размера получится надпись — в пикселях итоговой композиции."""
    slot = slot or find_slot(anim)
    bw, bh = slot.box[2], slot.box[3]
    sx, sy = slot.scale_xy if slot.scale_xy else (1.0, 1.0)
    ratio = (bw / max(bh, 1e-6)) * (sx / max(sy, 1e-6))
    layout = layout_text(text, _resolved_style(slot, style), target_ratio=max(ratio, 0.3))
    if layout.lines > 1:
        bh *= slot.height_grow
    pad = 2.0 * (style.stroke_width if style.stroke and style.stroke_width > 0 else 0.0)
    fit = min(bw / max(layout.width + pad, 1e-6), bh / max(layout.height + pad, 1e-6))
    return TextMetrics(
        lines=layout.lines,
        height_px=layout.height * fit * abs(sy),
        width_px=layout.width * fit * abs(sx),
        fit=fit,
    )


def apply_text(anim: dict, text: str, style: TextStyle, slot: TextSlot | None = None) -> dict:
    """Возвращает копию анимации с текстом пользователя в слоте шаблона."""
    result = copy.deepcopy(anim)
    slot = slot or find_slot(result)
    style = _resolved_style(slot, style)

    group = build_text_group(
        text,
        style,
        box=tuple(slot.box),
        name=TEXT_GROUP_NAME,
        scale_xy=tuple(slot.scale_xy),
        grow=slot.height_grow,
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
    # Соседние элементы (маски, merge paths, обводки контейнера) остаются на месте:
    # выкидываем только прошлый текст и вставляем новый на его позицию в стопке.
    items[:] = [it for it in items if it.get("nm") != TEXT_GROUP_NAME]
    items.insert(min(slot.insert_at, len(items)), group)
    return result


# ------------------------------------------------------------------------- импорт


def strip_text(anim: dict) -> tuple[dict, TextSlot]:
    """Делает из шаблона с текстом пустой шаблон со слотом (для импорта чужих файлов)."""
    slot = find_slot(anim)
    result = copy.deepcopy(anim)
    if slot.source == "glyphs":
        layer = _resolve_layer(result, slot.layer_ref)
        items = _container(layer, slot.group_path)
        found = _find_text_run(layer)
        # Удаляем только сами глифы: маски, merge paths и прочие соседи шаблону ещё нужны.
        glyphs = set(found[2]) if found and found[0] == slot.group_path else set()
        if glyphs:
            slot.insert_at = min(glyphs)
            items[:] = [it for i, it in enumerate(items) if i not in glyphs]
    result[SLOT_KEY] = slot.to_dict()
    return result, slot


def load_template(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save_template(anim: dict, path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(anim, fh, ensure_ascii=False, separators=(",", ":"))
