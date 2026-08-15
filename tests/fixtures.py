"""Синтетические Lottie-шаблоны для тестов: разные способы разметки надписи."""

from __future__ import annotations

from typing import Any, Sequence


def rect_shape(x: float, y: float, w: float, h: float, name: str = "sh") -> dict:
    pts = [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]
    return {
        "ind": 0,
        "ty": "sh",
        "ix": 1,
        "ks": {"a": 0, "k": {"i": [[0, 0]] * 4, "o": [[0, 0]] * 4, "v": pts, "c": True}},
        "nm": name,
        "hd": False,
    }


def glyph_group(name: str, x: float, y: float, w: float, h: float) -> dict:
    return {
        "ty": "gr",
        "nm": name,
        "it": [
            rect_shape(x, y, w, h, name),
            {"ty": "fl", "c": {"a": 0, "k": [1, 1, 1, 1]}, "o": {"a": 0, "k": 100}, "r": 1, "nm": "Fill"},
            {
                "ty": "tr",
                "p": {"a": 0, "k": [0, 0]}, "a": {"a": 0, "k": [0, 0]},
                "s": {"a": 0, "k": [100, 100]}, "r": {"a": 0, "k": 0},
                "o": {"a": 0, "k": 100}, "sk": {"a": 0, "k": 0}, "sa": {"a": 0, "k": 0},
                "nm": "Transform",
            },
        ],
    }


def word(names: Sequence[str], cell: float = 30.0, height: float = 60.0, y: float = -60.0) -> list[dict]:
    """Строка «глифов»: одинаковая высота, общая базовая линия, идут слева направо."""
    return [
        glyph_group(n, i * cell, y, cell * 0.7, height)
        for i, n in enumerate(names)
    ]


def group(name: str, items: list[dict], scale: float = 100.0, pos: Sequence[float] = (0, 0)) -> dict:
    return {
        "ty": "gr",
        "nm": name,
        "it": items
        + [
            {
                "ty": "tr",
                "p": {"a": 0, "k": list(pos)}, "a": {"a": 0, "k": [0, 0]},
                "s": {"a": 0, "k": [scale, scale]}, "r": {"a": 0, "k": 0},
                "o": {"a": 0, "k": 100}, "sk": {"a": 0, "k": 0}, "sa": {"a": 0, "k": 0},
                "nm": "Transform",
            }
        ],
    }


def shape_layer(
    shapes: list[dict],
    name: str = "text",
    ind: int = 1,
    scale: float = 100.0,
    parent: int | None = None,
    pos: Sequence[float] = (256, 256, 0),
) -> dict:
    layer: dict[str, Any] = {
        "ddd": 0, "ind": ind, "ty": 4, "nm": name, "sr": 1,
        "ks": {
            "o": {"a": 0, "k": 100}, "r": {"a": 0, "k": 0},
            "p": {"a": 0, "k": list(pos)}, "a": {"a": 0, "k": [0, 0, 0]},
            "s": {"a": 0, "k": [scale, scale, 100]},
        },
        "ao": 0, "shapes": shapes, "ip": 0, "op": 60, "st": 0, "bm": 0,
    }
    if parent is not None:
        layer["parent"] = parent
    return layer


def null_layer(ind: int, scale_keys: Sequence[tuple[int, float]]) -> dict:
    """Нулевой объект с анимированным масштабом — типичный «родитель» надписи."""
    keys = [
        {"i": {"x": [0.5], "y": [1]}, "o": {"x": [0.5], "y": [0]}, "t": t, "s": [v, v, 100]}
        for t, v in scale_keys
    ]
    return {
        "ddd": 0, "ind": ind, "ty": 3, "nm": "null", "sr": 1,
        "ks": {
            "o": {"a": 0, "k": 0}, "r": {"a": 0, "k": 0},
            "p": {"a": 0, "k": [256, 256, 0]}, "a": {"a": 0, "k": [0, 0, 0]},
            "s": {"a": 1, "k": keys},
        },
        "ao": 0, "ip": 0, "op": 60, "st": 0, "bm": 0,
    }


def precomp_layer(ref_id: str, ind: int, scale: float = 100.0, parent: int | None = None) -> dict:
    layer: dict[str, Any] = {
        "ddd": 0, "ind": ind, "ty": 0, "nm": ref_id, "refId": ref_id, "sr": 1,
        "ks": {
            "o": {"a": 0, "k": 100}, "r": {"a": 0, "k": 0},
            "p": {"a": 0, "k": [256, 256, 0]}, "a": {"a": 0, "k": [256, 256, 0]},
            "s": {"a": 0, "k": [scale, scale, 100]},
        },
        "ao": 0, "w": 512, "h": 512, "ip": 0, "op": 60, "st": 0, "bm": 0,
    }
    if parent is not None:
        layer["parent"] = parent
    return layer


def animation(layers: list[dict], assets: list[dict] | None = None) -> dict:
    return {
        "v": "5.7.0", "fr": 30, "ip": 0, "op": 60, "w": 512, "h": 512, "nm": "test",
        "ddd": 0, "assets": assets or [], "layers": layers,
    }


def nested_text_template(
    glyph_names: Sequence[str] = ("п", "р", "и"),
    inner_scale: float = 50.0,
    outer_scale: float = 200.0,
    null_scale: Sequence[tuple[int, float]] = ((0, 100), (59, 100)),
    extra_items: Sequence[dict] | None = None,
) -> dict:
    """Надпись в прекомпе внутри прекомпа, оба вложения — со своим масштабом."""
    items = list(word(glyph_names)) + list(extra_items or [])
    inner = {
        "id": "inner",
        "nm": "inner",
        "fr": 30,
        "layers": [shape_layer([group("wrap", items, scale=100.0)], name="letters", scale=inner_scale)],
    }
    middle = {
        "id": "middle",
        "nm": "middle",
        "fr": 30,
        "layers": [precomp_layer("inner", 1, scale=outer_scale)],
    }
    return animation(
        [null_layer(1, list(null_scale)), precomp_layer("middle", 2, scale=100.0, parent=1)],
        [inner, middle],
    )
