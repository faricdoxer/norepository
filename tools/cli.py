"""CLI: импорт шаблонов и сборка стикеров без Telegram.

    python -m tools.cli import путь/*.json          # шаблон с текстом → шаблон со слотом
    python -m tools.cli make flag "Привет" -o out   # .tgs + mp4 + полоска кадров
    python -m tools.cli list                        # что лежит в библиотеке
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import library, render  # noqa: E402
from app.config import COLORS  # noqa: E402
from app.template import SLOT_KEY, apply_text, find_slot, save_template  # noqa: E402
from app.text_engine import TextStyle  # noqa: E402


def _read_lottie(path: str) -> dict:
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def cmd_import(args: argparse.Namespace) -> None:
    paths = [p for pattern in args.paths for p in sorted(glob.glob(pattern))]
    if not paths:
        raise SystemExit("Файлы не найдены")
    for path in paths:
        anim = _read_lottie(path)
        problems = render.check_animation(anim)
        slug = library.slugify(args.slug or os.path.splitext(os.path.basename(path))[0])
        tpl = library.add_template(anim, slug, args.title, args.emoji, args.tags or [])
        if args.grow is not None:
            _patch_slot(tpl, height_grow=args.grow)
        slot = find_slot(tpl.load())
        box = ", ".join(f"{v:.1f}" for v in slot.box)
        scale = "×".join(f"{v:.2f}" for v in slot.scale_xy)
        print(f"{path} → templates/{tpl.slug}.json  слот={slot.source}  рамка=[{box}]  масштаб={scale}")
        if problems:
            print("  ⚠️  Telegram не примет: " + "; ".join(problems))


def _patch_slot(tpl, **changes) -> dict:
    """Правит слот прямо в файле шаблона: рамку, запас по высоте, позицию в стопке."""
    anim = tpl.load()
    slot = find_slot(anim).to_dict()
    slot.update({k: v for k, v in changes.items() if v is not None})
    anim[SLOT_KEY] = slot
    save_template(anim, tpl.path)
    library.drop_preview(tpl.slug)
    return slot


def cmd_slot(args: argparse.Namespace) -> None:
    tpl = library.get(args.slug)
    if tpl is None:
        raise SystemExit(f"Нет шаблона {args.slug}")
    changes: dict = {}
    if args.box:
        changes["box"] = [float(v) for v in args.box]
    if args.grow is not None:
        changes["height_grow"] = args.grow
    if args.insert_at is not None:
        changes["insert_at"] = args.insert_at
    slot = _patch_slot(tpl, **changes) if changes else find_slot(tpl.load()).to_dict()
    for key in ("source", "layer_ref", "group_path", "box", "scale_xy", "insert_at", "height_grow", "style"):
        print(f"{key:12} {slot[key]}")


def cmd_list(_: argparse.Namespace) -> None:
    for tpl in library.list_templates():
        slot = tpl.slot()
        print(f"{tpl.slug:24} {tpl.emoji} {tpl.title:24} слот={slot.source}")


def cmd_make(args: argparse.Namespace) -> None:
    tpl = library.get(args.slug)
    if tpl is None:
        raise SystemExit(f"Нет шаблона {args.slug}")
    style = TextStyle(
        font=args.font,
        fill=COLORS.get(args.color) if args.color else None,
        stroke=(0.05, 0.05, 0.07) if args.outline else None,
        stroke_width=0.055 if args.outline else 0.0,
        uppercase=args.upper,
    )
    anim = apply_text(tpl.load(), args.text, style)
    os.makedirs(args.out, exist_ok=True)
    base = os.path.join(args.out, args.slug)
    payload, report = render.pack(anim)
    with open(base + ".tgs", "wb") as fh:
        fh.write(payload)
    render.render_video(anim, base + ".mp4", size=512, fps=30)
    render.render_strip(anim, base + ".strip.png", count=args.frames, size=256)
    status = "ok" if report.ok else "; ".join(report.problems)
    print(f"{base}.tgs  {report.size / 1024:.1f} КБ  [{status}]")


def main() -> None:
    ap = argparse.ArgumentParser(prog="emojitext")
    sub = ap.add_subparsers(dest="cmd", required=True)

    imp = sub.add_parser("import", help="добавить шаблон(ы) в библиотеку")
    imp.add_argument("paths", nargs="+")
    imp.add_argument("--slug")
    imp.add_argument("--title")
    imp.add_argument("--emoji", default="✨")
    imp.add_argument("--tags", nargs="*")
    imp.add_argument("--grow", type=float, help="во сколько раз рамке можно подрасти на 2–3 строки")
    imp.set_defaults(func=cmd_import)

    lst = sub.add_parser("list", help="показать библиотеку")
    lst.set_defaults(func=cmd_list)

    sl = sub.add_parser("slot", help="показать или поправить слот шаблона")
    sl.add_argument("slug")
    sl.add_argument("--box", nargs=4, metavar=("X", "Y", "W", "H"))
    sl.add_argument("--grow", type=float)
    sl.add_argument("--insert-at", type=int, dest="insert_at")
    sl.set_defaults(func=cmd_slot)

    mk = sub.add_parser("make", help="собрать стикер")
    mk.add_argument("slug")
    mk.add_argument("text")
    mk.add_argument("-o", "--out", default="out")
    mk.add_argument("--font", default="Nunito-ExtraBold.ttf")
    mk.add_argument("--color", choices=list(COLORS))
    mk.add_argument("--outline", action="store_true")
    mk.add_argument("--upper", action="store_true")
    mk.add_argument("--frames", type=int, default=5)
    mk.set_defaults(func=cmd_make)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
