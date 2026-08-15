"""Генератор встроенных шаблонов для папке templates/.

Каждый шаблон собран по той же схеме, что и присланный «флаг»: силуэт эмодзи,
его копия в роли track matte и прекомп с надписью, привязанный к анимированному
нулевому объекту. Поэтому текст подставляется ровно тем же кодом, что и раньше, —
он наследует всю анимацию и обрезается по силуэту.

    python -m tools.gen_templates
"""

from __future__ import annotations

import copy
import os
import sys
from typing import Any, Sequence

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import library  # noqa: E402
from app.template import SLOT_KEY  # noqa: E402

FR = 60
OP = 180
SIZE = 512

HEART = {
    "v": [[0, 150], [-180, -70], [-90, -160], [0, -100], [90, -160], [180, -70]],
    "i": [[90, -90], [0, 60], [-40, 0], [-12, -30], [-45, 0], [0, -60]],
    "o": [[-90, -90], [0, -60], [45, 0], [12, -30], [40, 0], [0, 60]],
    "c": True,
}
TAIL = {
    "v": [[-150, 80], [-70, 80], [-120, 170]],
    "i": [[0, 0], [0, 0], [0, 0]],
    "o": [[0, 0], [0, 0], [0, 0]],
    "c": True,
}


def _keys(prop: str, frames: Sequence[tuple[int, list[float]]]) -> dict:
    """Ключи с плавным ease-in-out, как их пишет After Effects.

    На последнем ключе ручки не ставим: он лишь замыкает анимацию, и rlottie
    на ключе-терминаторе с ручками ломает всё свойство целиком.
    """
    out = []
    for idx, (t, value) in enumerate(frames):
        key: dict[str, Any] = {"t": t, "s": list(value)}
        if idx < len(frames) - 1:
            n = len(value)
            key["i"] = {"x": [0.833] * n, "y": [0.833] * n}
            key["o"] = {"x": [0.167] * n, "y": [0.167] * n}
        out.append(key)
    return {"a": 1, "k": out, "ix": {"p": 2, "s": 6, "r": 10}.get(prop, 1)}


def _fixed(value: Any, ix: int) -> dict:
    return {"a": 0, "k": value, "ix": ix}


def transform(
    position: Any = (SIZE / 2, SIZE / 2, 0),
    anchor: Any = (0, 0, 0),
    scale: Any = (100, 100, 100),
    rotation: Any = 0,
    opacity: Any = 100,
) -> dict:
    def prop(value, ix, name):
        return value if isinstance(value, dict) else _fixed(list(value) if isinstance(value, tuple) else value, ix)

    return {
        "o": prop(opacity, 11, "o"),
        "r": prop(rotation, 10, "r"),
        "p": prop(position, 2, "p"),
        "a": prop(anchor, 1, "a"),
        "s": prop(scale, 6, "s"),
    }


def path_item(path: dict, name: str = "path") -> dict:
    return {"ind": 0, "ty": "sh", "ix": 1, "ks": _fixed(copy.deepcopy(path), 2), "nm": name, "hd": False}


def rect_item(w: float, h: float, r: float, center: Sequence[float] = (0, 0)) -> dict:
    return {
        "ty": "rc",
        "d": 1,
        "s": _fixed([w, h], 2),
        "p": _fixed(list(center), 3),
        "r": _fixed(r, 4),
        "nm": "rect",
        "hd": False,
    }


def star_item(outer: float, inner: float, points: int = 5) -> dict:
    return {
        "ty": "sr",
        "sy": 1,
        "d": 1,
        "pt": _fixed(points, 3),
        "p": _fixed([0, 0], 4),
        "r": _fixed(0, 5),
        "or": _fixed(outer, 7),
        "os": _fixed(0, 9),
        "ir": _fixed(inner, 6),
        "is": _fixed(0, 8),
        "nm": "star",
        "hd": False,
    }


def fill(rgb: Sequence[float]) -> dict:
    return {
        "ty": "fl",
        "c": _fixed([*rgb, 1], 3),
        "o": _fixed(100, 4),
        "r": 1,
        "nm": "Fill",
        "hd": False,
    }


def shape_group(items: list[dict], name: str = "shape") -> dict:
    return {
        "ty": "gr",
        "nm": name,
        "np": len(items) + 1,
        "cix": 2,
        "bm": 0,
        "hd": False,
        "it": items
        + [
            {
                "ty": "tr",
                "p": _fixed([0, 0], 2),
                "a": _fixed([0, 0], 1),
                "s": _fixed([100, 100], 3),
                "r": _fixed(0, 6),
                "o": _fixed(100, 7),
                "sk": _fixed(0, 4),
                "sa": _fixed(0, 5),
                "nm": "Transform",
            }
        ],
    }


def layer(
    ind: int,
    ty: int,
    name: str,
    ks: dict,
    *,
    shapes: list[dict] | None = None,
    ref_id: str | None = None,
    parent: int | None = None,
    matte: str | None = None,
) -> dict:
    out: dict[str, Any] = {
        "ddd": 0,
        "ind": ind,
        "ty": ty,
        "nm": name,
        "sr": 1,
        "ks": ks,
        "ao": 0,
        "ip": 0,
        "op": OP,
        "st": 0,
        "bm": 0,
    }
    if shapes is not None:
        out["shapes"] = shapes
    if ref_id:
        out["refId"] = ref_id
        out["w"] = SIZE
        out["h"] = SIZE
    if parent is not None:
        out["parent"] = parent
    if matte == "source":
        out["td"] = 1
    elif matte == "target":
        out["tt"] = 1
    return out


def build(
    slug: str,
    title: str,
    emoji: str,
    silhouette: list[dict],
    box: Sequence[float],
    text_fill: Sequence[float],
    null_ks: dict,
    height_grow: float = 1.25,
) -> dict:
    """Шаблон: силуэт + его копия как маска + прекомп с надписью на нулевом объекте."""
    text_asset = {
        "id": f"{slug}_text",
        "nm": "text",
        "fr": FR,
        "layers": [layer(1, 4, "text", transform(position=(SIZE / 2, SIZE / 2, 0)), shapes=[])],
    }
    anim = {
        "v": "5.12.2",
        "fr": FR,
        "ip": 0,
        "op": OP,
        "w": SIZE,
        "h": SIZE,
        "nm": title,
        "ddd": 0,
        "assets": [text_asset],
        "layers": [
            layer(1, 3, "null", null_ks),
            layer(
                2, 4, "matte",
                transform(position=(SIZE / 2, SIZE / 2, 0), anchor=(0, 0, 0)),
                shapes=copy.deepcopy(silhouette), parent=1, matte="source",
            ),
            layer(
                3, 0, "text", transform(position=(SIZE / 2, SIZE / 2, 0), anchor=(SIZE / 2, SIZE / 2, 0)),
                ref_id=text_asset["id"], parent=1, matte="target",
            ),
            layer(
                4, 4, "silhouette",
                transform(position=(SIZE / 2, SIZE / 2, 0), anchor=(0, 0, 0)),
                shapes=copy.deepcopy(silhouette), parent=1,
            ),
        ],
        "markers": [],
    }
    anim[SLOT_KEY] = {
        "layer_ref": ["asset", text_asset["id"], 0],
        "group_path": [],
        "box": [float(v) for v in box],
        "scale_xy": [1.0, 1.0],
        "insert_at": 0,
        "height_grow": height_grow,
        "style": {"fill": [round(float(c), 4) for c in text_fill]},
        "source": "builtin",
    }
    return anim


def templates() -> list[tuple[str, str, str, dict]]:
    heart = [shape_group([path_item(HEART, "heart"), fill((1.0, 0.3, 0.42))], "heart")]
    bubble = [
        shape_group([path_item(TAIL, "tail"), fill((1.0, 1.0, 1.0))], "tail"),
        shape_group([rect_item(400, 250, 70, (0, -30)), fill((1.0, 1.0, 1.0))], "bubble"),
    ]
    star = [shape_group([star_item(200, 100), fill((1.0, 0.78, 0.24))], "star")]
    banner = [shape_group([rect_item(430, 170, 46, (0, 0)), fill((0.49, 0.36, 1.0))], "banner")]

    center = (SIZE / 2, SIZE / 2, 0)
    pulse = transform(
        position=center,
        anchor=center,
        scale=_keys("s", [(0, [88, 88, 100]), (26, [113, 113, 100]), (58, [96, 96, 100]),
                          (96, [106, 106, 100]), (140, [99, 99, 100]), (179, [101, 101, 100])]),
        opacity=0,
    )
    bob = transform(
        anchor=center,
        position=_keys("p", [(0, [SIZE / 2, SIZE / 2 + 26, 0]), (60, [SIZE / 2, SIZE / 2 - 22, 0]),
                             (120, [SIZE / 2, SIZE / 2 + 16, 0]), (179, [SIZE / 2, SIZE / 2 + 26, 0])]),
        rotation=_keys("r", [(0, [-4]), (60, [4]), (120, [-3]), (179, [-4])]),
        opacity=0,
    )
    spin = transform(
        position=center,
        anchor=center,
        rotation=_keys("r", [(0, [-10]), (50, [10]), (110, [-6]), (179, [-10])]),
        scale=_keys("s", [(0, [92, 92, 100]), (34, [107, 107, 100]), (86, [98, 98, 100]), (179, [92, 92, 100])]),
        opacity=0,
    )
    slide = transform(
        anchor=center,
        position=_keys("p", [(0, [-SIZE * 0.4, SIZE / 2, 0]), (34, [SIZE / 2 + 14, SIZE / 2, 0]),
                             (56, [SIZE / 2, SIZE / 2, 0]), (150, [SIZE / 2, SIZE / 2, 0]),
                             (179, [SIZE * 1.4, SIZE / 2, 0])]),
        rotation=_keys("r", [(0, [-14]), (56, [0]), (150, [0]), (179, [12])]),
        opacity=0,
    )

    return [
        ("serdce", "Сердце", "❤️", build("serdce", "Сердце", "❤️", heart, (-150, -80, 300, 110), (1, 1, 1), pulse)),
        ("oblako", "Облако", "💬", build("oblako", "Облако", "💬", bubble, (-165, -125, 330, 145), (0.12, 0.13, 0.18), bob)),
        ("zvezda", "Звезда", "⭐", build("zvezda", "Звезда", "⭐", star, (-132, -34, 264, 68), (0.32, 0.19, 0.02), spin, 1.0)),
        ("plashka", "Плашка", "🏷", build("plashka", "Плашка", "🏷", banner, (-185, -58, 370, 116), (1, 1, 1), slide)),
    ]


def main() -> None:
    for slug, title, emoji, anim in templates():
        tpl = library.add_template(anim, slug, title, emoji, [])
        print(f"templates/{tpl.slug}.json  {emoji} {title}")


if __name__ == "__main__":
    main()
