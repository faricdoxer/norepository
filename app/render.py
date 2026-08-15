"""Упаковка в .tgs и рендер превью (mp4/webm/png) через rlottie + ffmpeg."""

from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import subprocess
import tempfile
import copy
from dataclasses import dataclass

from PIL import Image
from rlottie_python import LottieAnimation

# Ограничения Telegram для анимированных стикеров (.tgs)
TGS_MAX_BYTES = 64 * 1024
TGS_SIZE = 512
TGS_MAX_SECONDS = 3.0
TGS_MAX_FPS = 60
CUSTOM_EMOJI_SIZE = 100


@dataclass
class TgsReport:
    ok: bool
    size: int
    problems: list[str]


def dumps(anim: dict) -> str:
    return json.dumps(anim, ensure_ascii=False, separators=(",", ":"))


def round_floats(obj, nd: int = 3):
    """Округляет числа — самый дешёвый способ ужать .tgs без потери качества."""
    if isinstance(obj, float):
        return round(obj, nd)
    if isinstance(obj, list):
        return [round_floats(v, nd) for v in obj]
    if isinstance(obj, dict):
        return {k: round_floats(v, nd) for k, v in obj.items()}
    return obj


def to_tgs(anim: dict, compact: bool = True) -> bytes:
    data = dumps(round_floats(anim) if compact else anim).encode("utf-8")
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9, mtime=0) as gz:
        gz.write(data)
    return buf.getvalue()


def pack(anim: dict) -> tuple[bytes, "TgsReport"]:
    """Пакует .tgs, при необходимости срезая точность чисел ради лимита в 64 КБ."""
    payload = to_tgs(anim)
    report = check_tgs(anim, payload)
    for nd in (2, 1):
        if len(payload) <= TGS_MAX_BYTES:
            break
        payload = to_tgs(round_floats(anim, nd), compact=False)
        report = check_tgs(anim, payload)
    return payload, report


def check_animation(anim: dict) -> list[str]:
    """Претензии Telegram к самой анимации: размер холста, частота кадров, длительность."""
    problems: list[str] = []
    expected = CUSTOM_EMOJI_SIZE if anim.get("w") == CUSTOM_EMOJI_SIZE else TGS_SIZE
    if anim.get("w") != expected or anim.get("h") != expected:
        problems.append(f"холст {anim.get('w')}×{anim.get('h')}, нужен {expected}×{expected}")
    fps = anim.get("fr", 60)
    frames = anim.get("op", 0) - anim.get("ip", 0)
    if fps > TGS_MAX_FPS:
        problems.append(f"{fps} fps, максимум {TGS_MAX_FPS}")
    if fps and frames / fps > TGS_MAX_SECONDS + 1e-3:
        problems.append(f"длительность {frames / fps:.2f} с, максимум {TGS_MAX_SECONDS:g} с")
    return problems


def check_tgs(anim: dict, payload: bytes) -> TgsReport:
    problems = check_animation(anim)
    if len(payload) > TGS_MAX_BYTES:
        problems.append(f"{len(payload) / 1024:.1f} КБ, максимум 64 КБ")
    return TgsReport(ok=not problems, size=len(payload), problems=problems)


def resize(anim: dict, size: int) -> dict:
    """Меняет размер холста, заворачивая все слои в прекомп со скейлом.

    Нужно для кастом-эмодзи Telegram: те же 512×512 шаблоны, но холст 100×100.
    """
    src = copy.deepcopy(anim)
    w, h = src.get("w", size), src.get("h", size)
    if (w, h) == (size, size):
        return src
    asset_id = "tgs_scaled_root"
    assets = src.get("assets") or []
    assets.append({"id": asset_id, "nm": "root", "fr": src.get("fr", 60), "layers": src["layers"]})
    scale = size / max(w, h) * 100.0
    src["assets"] = assets
    src["w"] = src["h"] = size
    src["layers"] = [
        {
            "ddd": 0,
            "ind": 1,
            "ty": 0,
            "nm": "scaled",
            "refId": asset_id,
            "sr": 1,
            "ks": {
                "o": {"a": 0, "k": 100},
                "r": {"a": 0, "k": 0},
                "p": {"a": 0, "k": [size / 2, size / 2, 0]},
                "a": {"a": 0, "k": [w / 2, h / 2, 0]},
                "s": {"a": 0, "k": [scale, scale, 100]},
            },
            "ao": 0,
            "w": w,
            "h": h,
            "ip": src.get("ip", 0),
            "op": src.get("op", 60),
            "st": 0,
            "bm": 0,
        }
    ]
    return src


def _animation(anim: dict) -> LottieAnimation:
    return LottieAnimation.from_data(dumps(anim))


def frame_png(anim: dict, frame: int = 0, size: int = 512) -> bytes:
    with _animation(anim) as a:
        img = a.render_pillow_frame(frame_num=frame, width=size, height=size)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def frames(anim: dict, size: int = 512, fps_limit: int = 30):
    """Кадры анимации как PIL.Image с прореживанием до fps_limit."""
    with _animation(anim) as a:
        total = a.lottie_animation_get_totalframe()
        fps = a.lottie_animation_get_framerate() or 60
        step = max(1, round(fps / fps_limit))
        for i in range(0, total, step):
            yield a.render_pillow_frame(frame_num=i, width=size, height=size), fps / step


def render_video(
    anim: dict,
    path: str,
    size: int = 512,
    fps: int = 30,
    alpha: bool = False,
    background: tuple[int, int, int] = (24, 26, 32),
) -> str:
    """MP4 (для быстрого превью в чате) или WebM/VP9 с альфой (видеостикер)."""
    tmp = tempfile.mkdtemp(prefix="lottie_")
    try:
        real_fps = fps
        for idx, (img, out_fps) in enumerate(frames(anim, size=size, fps_limit=fps)):
            real_fps = out_fps
            if not alpha:
                bg = Image.new("RGBA", img.size, background + (255,))
                bg.alpha_composite(img)
                img = bg.convert("RGB")
            img.save(os.path.join(tmp, f"{idx:04d}.png"))
        codec = (
            ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", "34"]
            if alpha
            else ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23", "-movflags", "+faststart"]
        )
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-framerate", f"{real_fps:g}", "-i", os.path.join(tmp, "%04d.png"),
            *codec, path,
        ]
        subprocess.run(cmd, check=True)
        return path
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def render_strip(anim: dict, path: str, count: int = 5, size: int = 256) -> str:
    """Контактная полоска кадров — удобно проверять, что текст не съезжает."""
    with _animation(anim) as a:
        total = a.lottie_animation_get_totalframe()
        picks = [round(i * (total - 1) / max(count - 1, 1)) for i in range(count)]
        imgs = [a.render_pillow_frame(frame_num=p, width=size, height=size) for p in picks]
    strip = Image.new("RGBA", (size * len(imgs), size), (24, 26, 32, 255))
    for i, img in enumerate(imgs):
        strip.alpha_composite(img, (i * size, 0))
    strip.convert("RGB").save(path)
    return path
