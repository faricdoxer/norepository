"""Библиотека шаблонов: файлы на диске + метаданные + кэш превью."""

from __future__ import annotations

import difflib
import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable

from . import render
from .template import META_KEY, SLOT_KEY, TextSlot, find_slot, load_template, save_template, strip_text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES_DIR = os.environ.get("TEMPLATES_DIR", os.path.join(ROOT, "templates"))
CACHE_DIR = os.environ.get("CACHE_DIR", os.path.join(ROOT, ".cache"))


@dataclass
class Template:
    slug: str
    path: str
    title: str
    emoji: str = "✨"
    tags: list[str] = field(default_factory=list)

    def load(self) -> dict:
        return load_template(self.path)

    def slot(self) -> TextSlot:
        return find_slot(self.load())


def slugify(name: str) -> str:
    name = unicodedata.normalize("NFKD", name)
    name = re.sub(r"[^\w\s-]", "", name, flags=re.UNICODE).strip().lower()
    name = re.sub(r"[\s_-]+", "-", name)
    return name or "template"


def _meta(anim: dict, slug: str) -> dict:
    meta = anim.get(META_KEY) or {}
    return {
        "title": meta.get("title") or slug.replace("-", " ").capitalize(),
        "emoji": meta.get("emoji") or "✨",
        "tags": meta.get("tags") or [],
    }


def list_templates() -> list[Template]:
    if not os.path.isdir(TEMPLATES_DIR):
        return []
    out: list[Template] = []
    for fname in sorted(os.listdir(TEMPLATES_DIR)):
        if not fname.endswith(".json"):
            continue
        path = os.path.join(TEMPLATES_DIR, fname)
        slug = fname[:-5]
        try:
            with open(path, "r", encoding="utf-8") as fh:
                head = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        meta = _meta(head, slug)
        out.append(Template(slug=slug, path=path, **meta))
    return out


def get(slug: str) -> Template | None:
    return next((t for t in list_templates() if t.slug == slug), None)


def find_by_name(query: str) -> Template | None:
    """Шаблон по названию: точное совпадение, потом вхождение, потом опечатки."""
    items = list_templates()
    if not items:
        return None
    q = query.strip().lower().lstrip("/")
    if not q:
        return None
    for tpl in items:
        if q in (tpl.slug.lower(), tpl.title.lower(), tpl.emoji):
            return tpl
    partial = [t for t in items if q in t.title.lower() or q in t.slug.lower()]
    if len(partial) == 1:
        return partial[0]
    names = {t.title.lower(): t for t in items} | {t.slug.lower(): t for t in items}
    close = difflib.get_close_matches(q, list(names), n=1, cutoff=0.62)
    return names[close[0]] if close else (partial[0] if partial else None)


def add_template(
    anim: dict,
    slug: str,
    title: str | None = None,
    emoji: str = "✨",
    tags: Iterable[str] = (),
) -> Template:
    """Импортирует шаблон: снимает старый текст и запоминает слот прямо в файле."""
    empty, slot = strip_text(anim)
    empty[SLOT_KEY] = slot.to_dict()
    empty[META_KEY] = {
        "title": title or slug.replace("-", " ").capitalize(),
        "emoji": emoji,
        "tags": list(tags),
    }
    slug = slugify(slug)
    path = os.path.join(TEMPLATES_DIR, f"{slug}.json")
    save_template(empty, path)
    drop_preview(slug)
    return Template(slug=slug, path=path, title=empty[META_KEY]["title"], emoji=emoji, tags=list(tags))


def delete_template(slug: str) -> bool:
    tpl = get(slug)
    if not tpl:
        return False
    os.remove(tpl.path)
    drop_preview(slug)
    return True


def preview_path(slug: str, kind: str = "mp4") -> str:
    return os.path.join(CACHE_DIR, f"{slug}.preview.{kind}")


def drop_preview(slug: str) -> None:
    for kind in ("mp4", "png"):
        p = preview_path(slug, kind)
        if os.path.exists(p):
            os.remove(p)


def preview(tpl: Template, text: str = "Ваш текст", kind: str = "mp4") -> str:
    """Готовит (и кэширует) превью шаблона с демо-текстом."""
    from .text_engine import TextStyle
    from .template import apply_text

    os.makedirs(CACHE_DIR, exist_ok=True)
    path = preview_path(tpl.slug, kind)
    if os.path.exists(path) and os.path.getmtime(path) >= os.path.getmtime(tpl.path):
        return path
    anim = apply_text(tpl.load(), text, TextStyle())
    if kind == "png":
        with open(path, "wb") as fh:
            fh.write(render.frame_png(anim, frame=int(anim.get("op", 30) * 0.6), size=320))
    else:
        render.render_video(anim, path, size=320, fps=30)
    return path
