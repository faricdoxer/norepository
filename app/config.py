"""Настройки бота и простое хранилище пользовательских предпочтений."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_PATH = os.environ.get("STATE_PATH", os.path.join(ROOT, ".cache", "users.json"))

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(";", ",").split(",") if x.strip().isdigit()}
ALLOW_USER_TEMPLATES = os.environ.get("ALLOW_USER_TEMPLATES", "0") == "1"
MAX_TEXT_LEN = int(os.environ.get("MAX_TEXT_LEN", "60"))
# Цена одного стикера в звёздах Telegram (XTR)
STARS_PRICE = int(os.environ.get("STARS_PRICE", "1"))
# Ниже этой высоты (в пикселях холста 512×512) надпись читается плохо — предупреждаем
MIN_READABLE_PX = float(os.environ.get("MIN_READABLE_PX", "14"))

# Палитра для кнопок выбора цвета: подпись → RGB 0..1
COLORS: dict[str, tuple[float, float, float]] = {
    "⚪️ Белый": (1.0, 1.0, 1.0),
    "⚫️ Чёрный": (0.05, 0.05, 0.07),
    "🔴 Красный": (0.93, 0.19, 0.24),
    "🟡 Жёлтый": (1.0, 0.79, 0.13),
    "🟢 Зелёный": (0.18, 0.78, 0.36),
    "🔵 Синий": (0.16, 0.51, 0.96),
    "🟣 Фиолетовый": (0.65, 0.35, 0.94),
    "🩷 Розовый": (1.0, 0.42, 0.71),
}


@dataclass
class UserPrefs:
    font: str = "Nunito-ExtraBold.ttf"
    color: str | None = None  # None — цвет из шаблона
    outline: bool = False
    uppercase: bool = False
    template: str | None = None


class PrefsStore:
    """Файловое хранилище настроек: одного JSON достаточно для такой нагрузки."""

    def __init__(self, path: str = STATE_PATH) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    self._data = json.load(fh)
            except (OSError, json.JSONDecodeError):
                self._data = {}

    def get(self, user_id: int) -> UserPrefs:
        raw = self._data.get(str(user_id), {})
        known = {k: v for k, v in raw.items() if k in UserPrefs.__dataclass_fields__}
        return UserPrefs(**known)

    def set(self, user_id: int, prefs: UserPrefs) -> None:
        with self._lock:
            self._data[str(user_id)] = asdict(prefs)
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            tmp = f"{self.path}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self._data, fh, ensure_ascii=False)
            os.replace(tmp, self.path)


prefs_store = PrefsStore()
