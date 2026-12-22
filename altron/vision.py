"""Зрение Джарвиса: снимок экрана и анализ изображений мультимодальными моделями.

Правила (их проверяют тесты):
  * снимок делается только по просьбе хозяина — кнопкой в разделе «Зрение» или инструментом
    look_at_screen после «Разрешить?» в окне Джарвиса; скрытого наблюдения нет;
  * снимок сначала показывается хозяину (можно выделить область или отменить) и только потом
    отправляется модели; кому — написано на карточке;
  * снимки живут в памяти процесса (SHOT_TTL) и не пишутся на диск, пока хозяин не нажмёт «Сохранить»;
  * если выбранная модель не видит картинки, Джарвис говорит об этом и предлагает подходящую.

Анализ — отдельный запрос с картинкой к Claude, Gemini, Grok или Ollama; в историю разговора
попадает только текст ответа, не картинка.
"""
from __future__ import annotations

import base64
import io
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .storage import Store, now_local

SHOT_TTL = 15 * 60           # сколько минут снимок живёт в памяти
MAX_SHOTS = 12
MAX_UPLOAD_MB = 25
SETTINGS_KEY = "vision"
MODES = {
    "general": "Опиши, что на изображении, и ответь на вопрос хозяина.",
    "ui": "Это снимок экрана. Перечисли главные элементы интерфейса (окна, кнопки, поля, меню) и где они, "
          "затем ответь на вопрос хозяина.",
    "ocr": "Распознай и выпиши весь текст на изображении как есть, сохраняя строки и порядок. Ничего не придумывай; "
           "неразборчивое отметь [неразборчиво].",
    "error": "На изображении сообщение об ошибке или проблема в программе. Выпиши текст ошибки дословно, объясни "
             "простыми словами, в чём причина, и дай пошаговое решение. В конце — одна строка «Решение: …» "
             "(её можно сохранить в память).",
    "chart": "На изображении график, диаграмма или таблица. Опиши, что показано (оси, единицы, ряды), главные "
             "значения и выводы. Цифры бери только с картинки.",
    "help": "Это снимок экрана программы. Определи программу и подскажи по шагам, как сделать то, что спрашивает "
            "хозяин, указывая, где на экране нужные кнопки.",
}
MODE_NAMES = {"general": "Описание", "ui": "Интерфейс", "ocr": "Текст (OCR)", "error": "Ошибка программы",
              "chart": "График или картинка", "help": "Помощь по программе"}
DEFAULTS = {"max_side": 1600, "quality": 82, "brain": "auto", "ollama_model": "", "hide_window": True,
            "save_shots": False}
# Модели Ollama, которые видят картинки (подсказка хозяину; качать — только по кнопке).
OLLAMA_VISION_SUGGEST = ("qwen2.5vl:7b", "gemma3:4b", "llava:7b", "minicpm-v:8b")
CLAUDE_VISION = True
VISION_HINT_WORDS = ("vl", "vision", "llava", "gemma3", "minicpm-v", "moondream", "bakllava", "llama3.2-vision",
                     "qwen3-vl", "qwen3.5", "mistral-small3", "granite3.2-vision")


class VisionError(Exception):
    """Понятная ошибка (что сделать хозяину)."""


def settings(store: Store) -> dict:
    raw = store.get_json(SETTINGS_KEY, {}) or {}
    out = dict(DEFAULTS)
    for k, v in raw.items():
        if k in DEFAULTS and isinstance(v, type(DEFAULTS[k])):
            out[k] = v
    out["max_side"] = max(480, min(int(out["max_side"]), 3840))
    out["quality"] = max(40, min(int(out["quality"]), 95))
    return out


def save_settings(store: Store, values: dict) -> dict:
    cur = settings(store)
    for k, v in values.items():
        if k not in DEFAULTS:
            raise VisionError(f"неизвестная настройка зрения: {k}")
        want = type(DEFAULTS[k])
        if want is int and isinstance(v, float) and v.is_integer():
            v = int(v)
        if not isinstance(v, want) or (want is int and isinstance(v, bool)):
            raise VisionError(f"{k}: неверное значение")
        cur[k] = v
    if cur["brain"] not in ("auto", "claude", "gemini", "grok", "ollama"):
        raise VisionError("brain: auto, claude, gemini, grok или ollama")
    store.set_json(SETTINGS_KEY, cur)
    return settings(store)


# ---------- снимки ----------
@dataclass
class Shot:
    id: str
    data: bytes                # PNG или JPEG как есть
    width: int
    height: int
    source: str                # screen, upload, browser
    created: float = field(default_factory=time.time)
    name: str = ""


class Shots:
    """Снимки в памяти процесса — на диск не пишутся."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, Shot] = {}

    def add(self, data: bytes, source: str, name: str = "") -> Shot:
        img = open_image(data)
        shot = Shot(uuid.uuid4().hex[:12], data, img.width, img.height, source, name=name)
        with self._lock:
            self._expire()
            self._items[shot.id] = shot
            while len(self._items) > MAX_SHOTS:
                self._items.pop(next(iter(self._items)))
        return shot

    def get(self, shot_id: str) -> Shot:
        with self._lock:
            self._expire()
            shot = self._items.get(shot_id)
        if shot is None:
            raise VisionError("снимок устарел или удалён — сделайте новый")
        return shot

    def drop(self, shot_id: str) -> bool:
        with self._lock:
            return self._items.pop(shot_id, None) is not None

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def _expire(self) -> None:
        cut = time.time() - SHOT_TTL
        for k in [k for k, s in self._items.items() if s.created < cut]:
            self._items.pop(k, None)


SHOTS = Shots()
# Окно Джарвиса прячется на время снимка (desktop.py задаёт функции), чтобы на снимок попал экран хозяина.
WINDOW: dict[str, Callable[[], Any] | None] = {"hide": None, "show": None}


def _pil() -> Any:
    try:
        from PIL import Image  # noqa: PLC0415
    except ImportError:
        raise VisionError("для снимков и картинок нужен пакет Pillow: pip install Pillow") from None
    return Image


def open_image(data: bytes) -> Any:
    Image = _pil()
    if len(data) > MAX_UPLOAD_MB * 2**20:
        raise VisionError(f"картинка больше {MAX_UPLOAD_MB} МБ")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:  # noqa: BLE001
        raise VisionError("это не картинка (нужен PNG, JPEG, WEBP, BMP или GIF)") from None
    return img


def grab_screen(hide_window: bool = True) -> bytes:
    """Снимок всего экрана (все мониторы) в PNG. Окно Джарвиса на это время прячется."""
    _pil()
    try:
        from PIL import ImageGrab  # noqa: PLC0415
    except ImportError:
        raise VisionError("снимок экрана здесь недоступен — загрузите картинку или снимите экран через браузер") from None
    hidden = False
    if hide_window and WINDOW.get("hide"):
        try:
            WINDOW["hide"]()  # type: ignore[misc]
            hidden = True
            time.sleep(0.35)          # окно успевает исчезнуть с экрана
        except Exception:  # noqa: BLE001
            hidden = False
    try:
        kw = {"all_screens": True} if sys.platform == "win32" else {}
        img = ImageGrab.grab(**kw)
    except Exception as e:  # noqa: BLE001
        hint = (" В Linux с Wayland снимок через Pillow не работает — нажмите «Снять через браузер»."
                if sys.platform.startswith("linux") else "")
        if sys.platform == "darwin":
            hint = " В macOS разрешите запись экрана: Системные настройки → Конфиденциальность → Запись экрана."
        raise VisionError(f"не удалось снять экран: {e}.{hint}") from None
    finally:
        if hidden and WINDOW.get("show"):
            try:
                WINDOW["show"]()  # type: ignore[misc]
            except Exception:  # noqa: BLE001
                pass
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def prepare(data: bytes, crop: list[int] | tuple[int, ...] | None = None, max_side: int = 1600,
            quality: int = 82) -> tuple[bytes, int, int]:
    """Выделенная область, уменьшение до max_side и JPEG — то, что уйдёт модели. (байты, ширина, высота)"""
    img = open_image(data)
    if crop:
        if len(crop) != 4:
            raise VisionError("область: x, y, ширина, высота")
        x, y, w, h = (int(v) for v in crop)
        x, y = max(0, x), max(0, y)
        w, h = min(w, img.width - x), min(h, img.height - y)
        if w < 8 or h < 8:
            raise VisionError("выделенная область слишком маленькая")
        img = img.crop((x, y, x + w, y + h))
    if img.mode not in ("RGB", "L"):
        bg = _pil().new("RGB", img.size, (255, 255, 255))
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    scale = min(1.0, max_side / max(img.width, img.height))
    if scale < 1.0:
        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), _pil().LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue(), img.width, img.height


def thumbnail(data: bytes, side: int = 1280) -> bytes:
    jpg, _, _ = prepare(data, None, side, 80)
    return jpg


# ---------- кто анализирует ----------
def ollama_sees(capabilities: set[str] | None, model: str) -> bool | None:
    """Видит ли модель Ollama картинки: по /api/show (capabilities: vision) или, если версия старая, по имени."""
    if capabilities is not None:
        return "vision" in capabilities
    low = model.lower()
    return True if any(w in low for w in VISION_HINT_WORDS) else None


def pick(brain: Any, current: str = "") -> tuple[str, str]:
    """(мозг, модель) для анализа. Порядок: настройка «Зрение» → мозг, который сейчас отвечает → первый доступный."""
    s = settings(brain.store)
    order: list[str] = []
    if s["brain"] != "auto":
        order.append(s["brain"])
    if current:
        order.append(current)
    from .providers import NAMES  # noqa: PLC0415

    order += [*brain.candidates()[0], *NAMES]   # в MiniBrain Only candidates() пуст, а снимок разбирает большая модель
    for p in dict.fromkeys(order):
        if p == "ollama":
            model = s["ollama_model"] or brain.ollama_model()
            if model:
                return "ollama", model
        elif brain.available(p):
            return p, model_for(brain, p)
    raise VisionError("нет ни одного мозга, который видит картинки. Вставьте ключ Claude, Gemini или Grok "
                      f"(⚙️ «Мозг и ключи») или подключите в Ollama модель со зрением, например "
                      f"{OLLAMA_VISION_SUGGEST[0]} или {OLLAMA_VISION_SUGGEST[1]}")


def model_for(brain: Any, provider: str) -> str:
    cfg = brain.cfg
    if provider == "claude":
        return brain.claude_setup()[0] if hasattr(brain, "claude_setup") else cfg.model
    if provider == "gemini":
        return str(cfg.get("gemini_model") or "gemini-flash-latest")
    if provider == "grok":
        return str(cfg.get("grok_model") or "grok-4")
    return settings(brain.store)["ollama_model"] or brain.ollama_model()


def is_external(brain: Any, provider: str) -> bool:
    """Уходит ли картинка за пределы компьютера (внешний сервис или Ollama на другом компьютере)."""
    if provider != "ollama":
        return True
    from .providers import is_local_url  # noqa: PLC0415

    return not is_local_url(brain.ollama_url())


def where(brain: Any, provider: str, model: str) -> str:
    from .providers import NAMES  # noqa: PLC0415

    if provider == "ollama":
        return f"своя модель {model} в Ollama" + (" на этом компьютере" if not is_external(brain, provider)
                                                     else f" по адресу {brain.ollama_url()}")
    company = {"claude": "Anthropic", "gemini": "Google", "grok": "xAI"}[provider]
    return f"{NAMES[provider]} ({company}, {model}) — через интернет"


def build_prompt(question: str, mode: str) -> str:
    task = MODES.get(mode, MODES["general"])
    q = question.strip() or "Что здесь?"
    return f"{task}\n\nВопрос хозяина: {q}\n\nОтвечай по-русски, если хозяин не писал на другом языке. Опирайся только на то, " \
           "что видно на изображении; если чего-то не видно, так и скажи."


def analyze(brain: Any, jpeg: bytes, question: str, mode: str = "general", provider: str = "",
            model: str = "") -> tuple[str, str, str]:
    """Отправить картинку модели. (ответ, мозг, модель). VisionError — с объяснением, что сделать."""
    from . import providers  # noqa: PLC0415

    if not provider:
        provider, model = pick(brain)
    model = model or model_for(brain, provider)
    prompt = build_prompt(question, mode)
    b64 = base64.b64encode(jpeg).decode("ascii")
    try:
        if provider == "claude":
            resp = brain.client.messages.create(
                model=model, max_tokens=4000,
                messages=[{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                    {"type": "text", "text": prompt}]}])
            text = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
        elif provider == "gemini":
            url = providers.GEMINI_URL.format(model=model)
            data = brain._http("POST", url, {"x-goog-api-key": brain.cfg.provider_key("gemini")}, {
                "contents": [{"role": "user", "parts": [
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64}}, {"text": prompt}]}]})
            parts = (((data or {}).get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        elif provider == "grok":
            data = brain._http("POST", f"{providers.XAI_URL}/chat/completions",
                               {"Authorization": f"Bearer {brain.cfg.provider_key('grok')}"}, {
                                   "model": model, "messages": [{"role": "user", "content": [
                                       {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}",
                                                                           "detail": "high"}},
                                       {"type": "text", "text": prompt}]}]})
            text = (((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        elif provider == "ollama":
            text = _ollama(brain, model, prompt, b64)
        else:
            raise VisionError(f"неизвестный мозг: {provider}")
    except VisionError:
        raise
    except providers.ProviderError as e:
        raise VisionError(e.message) from None
    except Exception as e:  # noqa: BLE001
        err = providers.explain(providers.NAMES.get(provider, provider), model, e) if provider != "claude" else e
        msg = getattr(err, "message", None) or f"{type(e).__name__}: {e}"
        low = msg.lower()
        if any(w in low for w in ("image", "vision", "multimodal", "does not support")):
            msg += f". Похоже, модель {model} не видит картинки — выберите другую в разделе «Зрение»"
        raise VisionError(msg) from None
    text = text.strip()
    if not text:
        raise VisionError(f"{providers.NAMES.get(provider, provider)} не ответил на картинку — попробуйте ещё раз")
    return text, provider, model


def _ollama(brain: Any, model: str, prompt: str, b64: str) -> str:
    from . import providers  # noqa: PLC0415

    s = brain.ollama_settings()
    base = providers.ollama_base(s.url)
    try:
        caps = providers.ollama_capabilities(url=s.url, model=model, key=brain._ollama_key(), request=brain._http)
    except providers.ProviderError:
        caps = None
    sees = ollama_sees(caps, model)
    if sees is False:
        raise VisionError(f"модель {model} в Ollama не видит картинки. Подойдут модели со зрением, например "
                          f"{', '.join(OLLAMA_VISION_SUGGEST[:3])} (скачать — ⚙️ → Ollama, по кнопке), "
                          "или выберите Claude/Gemini в разделе «Зрение»")
    body = {"model": model, "stream": False, "keep_alive": s.keep_alive,
            "options": {**s.options(), "num_predict": 1200},
            "messages": [{"role": "user", "content": prompt, "images": [b64]}]}
    # Размышляющей модели (qwen3.5) размышления выключаем: иначе они съедают весь предел и ответ пустой.
    think = providers.think_param(brain.ollama_probe(s.url, model)["version"], caps, False) if "thinking" in (caps or ()) else None
    if think is not None:
        body["think"] = think
    try:
        data = brain._http("POST", f"{base}/api/chat", providers._ollama_headers(brain._ollama_key()), body,
                           timeout=providers.OLLAMA_TIMEOUT)
    except Exception as e:  # noqa: BLE001
        raise providers.explain_ollama(base, model, e) from None
    text = ((data or {}).get("message") or {}).get("content") or ""
    f = providers.ThinkFilter()
    return f.feed(text) + f.flush()


# ---------- история ----------
def record(store: Store, *, question: str, mode: str, answer: str = "", brain: str = "", model: str = "",
           width: int = 0, height: int = 0, source: str = "", chat_id: str = "", error: str = "",
           saved_path: str = "") -> int:
    with store.tx() as con:
        cur = con.execute(
            "INSERT INTO vision_history(ts, question, mode, answer, brain, model, width, height, source, saved_path, "
            "chat_id, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now_local().isoformat(timespec="seconds"), question[:2000], mode, answer[:20000], brain, model, width,
             height, source, saved_path, chat_id, error[:1000]))
        con.execute("DELETE FROM vision_history WHERE id NOT IN (SELECT id FROM vision_history ORDER BY id DESC LIMIT 300)")
        return int(cur.lastrowid)


def history(store: Store, limit: int = 50) -> list[dict]:
    return store.rows("SELECT * FROM vision_history ORDER BY id DESC LIMIT ?", (limit,))


def save_shot(cfg: Any, shot: Shot, name: str = "") -> str:
    """Сохранить снимок в рабочую папку (только по кнопке хозяина). Возвращает путь относительно неё."""
    folder = cfg.workspace / "Снимки"
    folder.mkdir(parents=True, exist_ok=True)
    stem = "".join(ch for ch in (name or f"снимок-{now_local():%Y%m%d-%H%M%S}") if ch not in '<>:"/\\|?*').strip()[:80]
    img = open_image(shot.data)
    path = folder / f"{stem or 'снимок'}.png"
    n = 1
    while path.exists():
        n += 1
        path = folder / f"{stem}-{n}.png"
    img.save(path, "PNG")
    return path.relative_to(cfg.workspace).as_posix()
