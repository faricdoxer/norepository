"""Превращение строки текста в векторные контуры Lottie.

Глифы берутся из TTF/OTF, шейпинг (кернинг, лигатуры, кириллица) — через HarfBuzz.
Результат — обычная shape-группа Lottie, которую можно вставить в любой слой шаблона.
"""

from __future__ import annotations

import functools
import math
import os
import re
from dataclasses import dataclass, field
from typing import Iterable, Sequence

import uharfbuzz as hb
from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont

FONTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fonts")


class _LottiePen(BasePen):
    """Собирает контуры глифа в вершины/касательные Lottie."""

    def __init__(self, glyph_set):
        super().__init__(glyph_set)
        self.contours: list[dict] = []
        self._v: list[list[float]] = []
        self._in: list[list[float]] = []
        self._out: list[list[float]] = []

    def _flush(self) -> None:
        if len(self._v) > 1:
            self.contours.append({"i": self._in, "o": self._out, "v": self._v, "c": True})
        self._v, self._in, self._out = [], [], []

    def _add(self, pt) -> None:
        self._v.append([pt[0], pt[1]])
        self._in.append([0.0, 0.0])
        self._out.append([0.0, 0.0])

    def _moveTo(self, pt):
        self._flush()
        self._add(pt)

    def _lineTo(self, pt):
        self._add(pt)

    def _curveToOne(self, c1, c2, pt):
        prev = self._v[-1]
        self._out[-1] = [c1[0] - prev[0], c1[1] - prev[1]]
        self._add(pt)
        self._in[-1] = [c2[0] - pt[0], c2[1] - pt[1]]

    def _closePath(self):
        # Совпадающие первая/последняя вершины склеиваем, касательные не теряем.
        if len(self._v) > 1 and _close(self._v[0], self._v[-1]):
            self._in[0] = self._in[-1]
            self._v.pop()
            self._in.pop()
            self._out.pop()
        self._flush()

    def _endPath(self):
        self._closePath()


def _close(a: Sequence[float], b: Sequence[float], eps: float = 1e-6) -> bool:
    return abs(a[0] - b[0]) < eps and abs(a[1] - b[1]) < eps


@dataclass
class TextStyle:
    """Как рисовать текст."""

    font: str = "Nunito-ExtraBold.ttf"
    fill: tuple[float, float, float] | None = None  # None — взять цвет из шаблона
    stroke: tuple[float, float, float] | None = None
    stroke_width: float = 0.0  # в долях кегля, 0 — без обводки
    letter_spacing: float = 0.0  # в долях кегля
    line_height: float = 1.15
    uppercase: bool = False
    max_lines: int = 3
    rotation: float = 0.0


@dataclass
class TextLayout:
    """Готовая геометрия строки текста в единицах em (y вниз)."""

    contours: list[dict]
    width: float
    height: float
    lines: int = 1
    bbox: tuple[float, float, float, float] = field(default=(0.0, 0.0, 0.0, 0.0))


@functools.lru_cache(maxsize=16)
def _load_font(path: str) -> tuple[TTFont, hb.Face, float]:
    tt = TTFont(path, fontNumber=0, lazy=True)
    with open(path, "rb") as fh:
        face = hb.Face(fh.read())
    return tt, face, float(tt["head"].unitsPerEm)


def available_fonts() -> list[str]:
    if not os.path.isdir(FONTS_DIR):
        return []
    return sorted(f for f in os.listdir(FONTS_DIR) if f.lower().endswith((".ttf", ".otf")))


def font_path(name: str) -> str:
    direct = name if os.path.isabs(name) else os.path.join(FONTS_DIR, name)
    if os.path.exists(direct):
        return direct
    fonts = available_fonts()
    if not fonts:
        raise FileNotFoundError("В каталоге fonts/ нет ни одного шрифта")
    lowered = name.lower()
    for f in fonts:
        if lowered in f.lower():
            return os.path.join(FONTS_DIR, f)
    return os.path.join(FONTS_DIR, fonts[0])


def supported_text(text: str, font: str) -> tuple[str, set[str]]:
    """Убирает символы, которых нет в шрифте; возвращает текст и список потерянных."""
    tt, _, _ = _load_font(font_path(font))
    cmap = tt.getBestCmap()
    kept, missing = [], set()
    for ch in text:
        if ch in "\n\r\t " or ord(ch) in cmap:
            kept.append(ch)
        else:
            missing.add(ch)
    return "".join(kept), missing


def _shape_line(line: str, path: str, style: TextStyle) -> tuple[list[dict], float]:
    """Контуры одной строки в единицах em, базовая линия y=0, старт x=0."""
    tt, face, upem = _load_font(path)
    hb_font = hb.Font(face)
    buf = hb.Buffer()
    buf.add_str(line)
    buf.guess_segment_properties()
    hb.shape(hb_font, buf, {"kern": True, "liga": True})

    glyph_set = tt.getGlyphSet()
    order = tt.getGlyphOrder()
    contours: list[dict] = []
    pen_x = 0.0
    spacing = style.letter_spacing * upem
    for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
        name = order[info.codepoint]
        pen = _LottiePen(glyph_set)
        glyph_set[name].draw(pen)
        dx = pen_x + pos.x_offset
        dy = pos.y_offset
        for c in pen.contours:
            contours.append(
                {
                    "i": [[x / upem, -y / upem] for x, y in c["i"]],
                    "o": [[x / upem, -y / upem] for x, y in c["o"]],
                    "v": [[(x + dx) / upem, -(y + dy) / upem] for x, y in c["v"]],
                    "c": True,
                }
            )
        pen_x += pos.x_advance + spacing
    if spacing and buf.glyph_infos:
        pen_x -= spacing
    return contours, pen_x / upem


def _wrap(text: str, path: str, style: TextStyle, target_ratio: float) -> list[str]:
    """Переносит текст по словам так, чтобы пропорции блока были близки к слоту."""
    manual = [ln for ln in re.split(r"[\n\r]+", text)]
    if len(manual) > 1:
        return [ln for ln in manual if ln.strip()][: style.max_lines]

    words = text.split()
    if len(words) <= 1:
        return [text.strip()]

    widths = [_shape_line(w, path, style)[1] for w in words]
    space = _shape_line(" ", path, style)[1] or 0.25
    total = sum(widths) + space * (len(words) - 1)

    best: tuple[float, list[str]] | None = None
    for lines_count in range(1, min(style.max_lines, len(words)) + 1):
        limit = total / lines_count
        lines: list[list[int]] = [[]]
        acc = 0.0
        for idx, w in enumerate(widths):
            add = w if not lines[-1] else space + w
            if lines[-1] and acc + add > limit * 1.12 and len(lines) < lines_count:
                lines.append([idx])
                acc = w
            else:
                lines[-1].append(idx)
                acc += add
        if len(lines) != lines_count:
            continue
        line_widths = [
            sum(widths[i] for i in ln) + space * (len(ln) - 1) for ln in lines
        ]
        block_w = max(line_widths)
        block_h = lines_count * style.line_height
        ratio = block_w / block_h
        cost = abs(math.log(ratio / target_ratio)) if ratio > 0 else 1e9
        cost += 0.05 * (lines_count - 1)
        if best is None or cost < best[0]:
            best = (cost, [" ".join(words[i] for i in ln) for ln in lines])
    return best[1] if best else [text.strip()]


def layout_text(text: str, style: TextStyle, target_ratio: float = 3.0) -> TextLayout:
    """Раскладывает текст в контуры: строки центрированы, блок центрирован в (0,0)."""
    path = font_path(style.font)
    text = text.upper() if style.uppercase else text
    lines = [ln for ln in _wrap(text, path, style, target_ratio) if ln.strip()]
    if not lines:
        raise ValueError("Пустой текст")

    shaped = [_shape_line(ln, path, style) for ln in lines]
    block_w = max(w for _, w in shaped) or 1e-3
    n = len(shaped)
    block_h = style.line_height * n

    contours: list[dict] = []
    minx = miny = math.inf
    maxx = maxy = -math.inf
    for idx, (cs, w) in enumerate(shaped):
        off_x = -w / 2.0
        # Базовая линия строки: блок высотой block_h центрируем по нулю,
        # внутри строки текст сидит на ~0.72 высоты прописной от верха.
        off_y = -block_h / 2.0 + style.line_height * (idx + 0.78)
        for c in cs:
            v = [[x + off_x, y + off_y] for x, y in c["v"]]
            for px, py in v:
                minx, maxx = min(minx, px), max(maxx, px)
                miny, maxy = min(miny, py), max(maxy, py)
            contours.append({"i": c["i"], "o": c["o"], "v": v, "c": True})
    if not contours:
        raise ValueError("Не удалось построить контуры текста")
    return TextLayout(
        contours=contours,
        width=maxx - minx,
        height=maxy - miny,
        lines=n,
        bbox=(minx, miny, maxx, maxy),
    )


def _color_item(kind: str, rgb: Sequence[float], **extra) -> dict:
    item = {
        "ty": kind,
        "c": {"a": 0, "k": [round(float(c), 4) for c in rgb] + [1], "ix": 3},
        "o": {"a": 0, "k": 100, "ix": 4},
        "nm": "Fill" if kind == "fl" else "Stroke",
        "hd": False,
    }
    if kind == "fl":
        item["r"] = 1
    item.update(extra)
    return item


def build_text_group(
    text: str,
    style: TextStyle,
    box: tuple[float, float, float, float],
    name: str = "#TEXT",
    scale_xy: tuple[float, float] = (1.0, 1.0),
    grow: float = 1.25,
) -> dict:
    """Shape-группа с текстом, вписанным в box (x, y, w, h) координат слоя."""
    bx, by, bw, bh = box
    ratio = (bw / max(bh, 1e-6)) * (scale_xy[0] / max(scale_xy[1], 1e-6))
    layout = layout_text(text, style, target_ratio=max(ratio, 0.3))
    if layout.lines > 1:
        # Слот меряется по однострочной надписи шаблона; для нескольких строк
        # даём рамке подрасти по высоте вокруг того же центра, иначе текст мельчает.
        # Растём постепенно и не больше, чем разрешает шаблон: у узких слотов
        # (сердечко, лайк) запаса по вертикали почти нет.
        effective = 1.0 + (grow - 1.0) * min(layout.lines - 1, 2) / 2.0
        by -= bh * (effective - 1.0) / 2.0
        bh *= effective

    # Обводка расширяет силуэт наружу — закладываем её в расчёт масштаба,
    # иначе текст с толстым контуром вылезает за границы слота.
    pad = 2.0 * (style.stroke_width if style.stroke and style.stroke_width > 0 else 0.0)
    fit = min(bw / max(layout.width + pad, 1e-6), bh / max(layout.height + pad, 1e-6))
    cx = (layout.bbox[0] + layout.bbox[2]) / 2.0
    cy = (layout.bbox[1] + layout.bbox[3]) / 2.0

    # Масштаб запекаем прямо в координаты точек: так толщина обводки и позиция
    # текста живут в единицах слоя и не зависят от вложенных трансформов.
    items: list[dict] = []
    for idx, c in enumerate(layout.contours):
        scaled = {
            key: [[round(x * fit, 3), round(y * fit, 3)] for x, y in c[key]]
            for key in ("i", "o", "v")
        }
        scaled["c"] = True
        items.append(
            {
                "ind": idx,
                "ty": "sh",
                "ix": idx + 1,
                "ks": {"a": 0, "k": scaled, "ix": 2},
                "nm": f"g{idx}",
                "hd": False,
            }
        )
    # Обводка идёт после заливки: в Lottie более ранние элементы рисуются поверх,
    # поэтому заливка ложится на контур обводки и буквы не «худеют».
    items.append(_color_item("fl", style.fill or (1.0, 1.0, 1.0)))
    if style.stroke and style.stroke_width > 0:
        items.append(
            _color_item(
                "st",
                style.stroke,
                w={"a": 0, "k": round(style.stroke_width * fit * 2, 3), "ix": 5},
                lc=2,
                lj=2,
            )
        )
    items.append(
        {
            "ty": "tr",
            "p": {"a": 0, "k": [round(bx + bw / 2.0, 3), round(by + bh / 2.0, 3)], "ix": 2},
            "a": {"a": 0, "k": [round(cx * fit, 3), round(cy * fit, 3)], "ix": 1},
            "s": {"a": 0, "k": [100, 100], "ix": 3},
            "r": {"a": 0, "k": style.rotation, "ix": 6},
            "o": {"a": 0, "k": 100, "ix": 7},
            "sk": {"a": 0, "k": 0, "ix": 4},
            "sa": {"a": 0, "k": 0, "ix": 5},
            "nm": "Transform",
        }
    )
    return {"ty": "gr", "it": items, "nm": name, "np": len(items), "cix": 2, "bm": 0, "hd": False}
