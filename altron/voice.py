"""Голос Джарвиса на этом компьютере: распознавание речи и озвучка без облака.

Распознавание (STT):
  browser — Web Speech API браузера (как раньше; Chrome и Edge отправляют звук в облако Google
            или Microsoft, а в окне Джарвиса на WebView2 часто не работает);
  whisper — faster-whisper: модель tiny…large-v3, на процессоре (int8) или видеокарте (float16);
  sherpa  — sherpa-onnx: папка с моделью (transducer или whisper в ONNX) в data/voice/sherpa. Русские модели
            из SHERPA_CATALOG скачиваются и включаются одной кнопкой (setup_sherpa) — так голос работает
            и в окне Джарвиса, где распознавания браузера нет.
Озвучка (TTS):
  browser — SpeechSynthesis браузера;
  piper   — Piper: голос .onnx + .onnx.json в data/voice/piper (русские голоса из PIPER_CATALOG
            скачиваются кнопкой). Высота голоса (pitch) у Piper — растяжка фразы и ускоренное
            проигрывание в окне без сохранения высоты: длительность та же, голос ниже или выше.

Английские слова в русской речи: распознавание пишет их кириллицей («клод код»). Поэтому
есть словарь замен (fixes, «что слышится = что имелось в виду») для всего, что сказано голосом,
а Whisper получает подсказку (initial_prompt) с этими словами, своими словами хозяина (hotwords)
и названиями программ на компьютере.

Локальные движки — необязательные пакеты, а модели к ним весят от десятков мегабайт до гигабайтов:
ничего не скачивается само, только кнопкой (setup_sherpa, download_whisper, download_piper);
свои модели sherpa-onnx и голоса Piper человек может положить в папки сам. Звук с микрофона уходит только во внутренний сервер
Джарвиса (127.0.0.1) и никуда дальше.
"""
from __future__ import annotations

import array
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import urllib.request
import wave
from dataclasses import asdict, dataclass, fields, replace
from http.client import HTTPException
from pathlib import Path
from typing import Any, Callable

from . import hardware

log = logging.getLogger("altron.voice")

SAMPLE_RATE = 16_000
MAX_SECONDS = 60
STT_ENGINES = ("browser", "whisper", "sherpa")
TTS_ENGINES = ("browser", "piper")
# Сколько памяти нужно модели Whisper (с запасом): float16 на видеокарте и int8 на процессоре.
WHISPER_MODELS = {
    "tiny": (0.4, 0.3), "base": (0.5, 0.4), "small": (1.0, 0.7), "medium": (2.2, 1.4),
    "large-v3": (4.2, 2.5), "large-v3-turbo": (2.4, 1.5),
}
SETTING = "voice_engines"
# Русские голоса Piper (rhasspy/piper-voices), качаются только кнопкой: имя → (папка, описание, МБ).
PIPER_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/{path}/{name}{ext}?download=true"
PIPER_CATALOG = {
    "ru_RU-dmitri-medium": ("ru/ru_RU/dmitri/medium", "Дмитрий — мужской, спокойный", 63),
    "ru_RU-denis-medium": ("ru/ru_RU/denis/medium", "Денис — мужской, бодрый", 63),
    "ru_RU-ruslan-medium": ("ru/ru_RU/ruslan/medium", "Руслан — мужской, низкий", 63),
    "ru_RU-irina-medium": ("ru/ru_RU/irina/medium", "Ирина — женский", 63),
}
# Русские модели sherpa-onnx (выпуски k2-fsa/sherpa-onnx на GitHub), качаются только кнопкой:
# папка → (описание, МБ, sha256 архива). Первая — та, что предлагается по умолчанию.
SHERPA_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{name}.tar.bz2"
SHERPA_CATALOG = {
    "sherpa-onnx-nemo-transducer-punct-giga-am-v3-russian-2025-12-16": (
        "GigaAM — точнее, пишет Discord и YouTube латиницей", 170,
        "f9620a0099019c6afcee26525ef9ed3297fa50dd5691c1902af0c948fc1a470b"),
    "sherpa-onnx-zipformer-ru-int8-2025-04-20": (
        "Vosk — легче и быстрее, для слабого компьютера", 60,
        "d6a651569aacc9a177259fa54705dd76acae23f6a4d62ea6797bd220d4b57163"),
}
# Как распознавание обычно записывает английские названия, сказанные по-русски. Хозяин правит список в ⚙️ «Голос».
DEFAULT_FIXES = """клод код = Claude Code
клауд код = Claude Code
клодкод = Claude Code
клод кот = Claude Code
клод = Claude
вс код = VS Code
ви эс код = VS Code
гитхаб = GitHub
ютуб = YouTube
чат гпт = ChatGPT
джемини = Gemini
оллама = Ollama"""
MAX_PROMPT = 800   # подсказка Whisper — не больше ~224 токенов


VOICE_MODES = ("button", "dialog", "wake")


def guess_lang(text: str) -> str:
    """Язык фразы по буквам: ru, uk, kk, en или "" (не понять). Для озвучки ответа нужным голосом."""
    letters = [ch for ch in text.lower() if ch.isalpha()]
    if not letters:
        return ""
    cyr = sum(1 for ch in letters if "а" <= ch <= "я" or ch in "ёіїєґәғқңөұүһ")
    if cyr >= len(letters) * 0.5:
        if any(ch in "әғқңөұүһ" for ch in letters):
            return "kk"
        if any(ch in "їєґ" for ch in letters):
            return "uk"
        return "ru"
    lat = sum(1 for ch in letters if "a" <= ch <= "z")
    return "en" if lat >= len(letters) * 0.5 else ""


@dataclass
class VoiceSettings:
    stt_engine: str = "browser"
    whisper_model: str = "small"
    whisper_device: str = "auto"      # auto, cpu, cuda
    sherpa_model: str = ""            # имя папки в data/voice/sherpa
    tts_engine: str = "browser"
    piper_voice: str = ""             # имя файла .onnx в data/voice/piper
    browser_voice: str = ""           # имя голоса SpeechSynthesis (пусто — лучший русский)
    rate: float = 1.0                 # скорость речи 0.5…2
    pitch: float = 1.0                # высота голоса 0.5…1.5 (ниже 1 — ниже голос)
    volume: float = 1.0               # громкость 0…1
    lang: str = "ru-RU"
    stream_sentences: bool = True     # говорить по предложениям, пока ответ печатается
    vad_silence_ms: int = 900         # сколько тишины считается концом фразы (локальные движки)
    vad_threshold: float = 0.015      # громкость, выше которой звук считается речью
    fixes: str = DEFAULT_FIXES        # «что слышится = что имелось в виду», по строке на замену
    hotwords: str = ""                # свои слова для распознавания через запятую: имена, названия, термины
    # Голос 2.0
    mode: str = "wake"                # button — по кнопке; dialog — разговор без имени; wake — по имени «Джарвис»
    barge_in: bool = True             # перебить Джарвиса голосом, пока он говорит
    barge_ratio: float = 2.5          # во сколько раз голос должен быть громче фона, чтобы перебить
    dialog_idle_s: int = 60           # в режиме диалога микрофон выключается сам после такой тишины (сек)
    lang_mode: str = "fixed"          # fixed — язык из lang; auto — Whisper сам определяет язык фразы
    adaptive_vad: bool = True         # порог речи подстраивается под шум комнаты

    def public(self) -> dict:
        return asdict(self)


def _check(name: str, value: Any) -> Any:
    if name == "stt_engine":
        if value not in STT_ENGINES:
            raise ValueError(f"stt_engine: одно из {', '.join(STT_ENGINES)}")
    elif name == "tts_engine":
        if value not in TTS_ENGINES:
            raise ValueError(f"tts_engine: одно из {', '.join(TTS_ENGINES)}")
    elif name == "whisper_model":
        if value not in WHISPER_MODELS:
            raise ValueError(f"whisper_model: одна из {', '.join(WHISPER_MODELS)}")
    elif name == "whisper_device":
        if value not in ("auto", "cpu", "cuda"):
            raise ValueError("whisper_device: auto, cpu или cuda")
    elif name in ("sherpa_model", "piper_voice"):
        value = str(value or "").strip()
        if value and (Path(value).name != value or value.startswith(".")):
            raise ValueError(f"{name}: только имя из списка, без пути")
    elif name in ("browser_voice", "lang"):
        value = str(value or "").strip()[:100]
    elif name == "rate":
        value = float(str(value).replace(",", "."))
        if not 0.5 <= value <= 2:
            raise ValueError("rate: от 0,5 до 2")
    elif name == "pitch":
        value = float(str(value).replace(",", "."))
        if not 0.5 <= value <= 1.5:
            raise ValueError("pitch: от 0,5 до 1,5")
    elif name in ("fixes", "hotwords"):
        value = str(value or "").replace("\r", "")
        if len(value) > (4000 if name == "fixes" else 1000):
            raise ValueError(f"{name}: слишком длинно")
        if name == "fixes":
            parse_fixes(value)
    elif name == "volume":
        value = float(str(value).replace(",", "."))
        if not 0 <= value <= 1:
            raise ValueError("volume: от 0 до 1")
    elif name in ("stream_sentences", "barge_in", "adaptive_vad"):
        value = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "on", "да")
    elif name == "mode":
        if value not in VOICE_MODES:
            raise ValueError(f"mode: одно из {', '.join(VOICE_MODES)}")
    elif name == "lang_mode":
        if value not in ("fixed", "auto"):
            raise ValueError("lang_mode: fixed или auto")
    elif name == "barge_ratio":
        value = float(str(value).replace(",", "."))
        if not 1.2 <= value <= 8:
            raise ValueError("barge_ratio: от 1,2 до 8")
    elif name == "dialog_idle_s":
        value = int(value)
        if not 10 <= value <= 900:
            raise ValueError("dialog_idle_s: от 10 до 900 секунд")
    elif name == "vad_silence_ms":
        value = int(value)
        if not 300 <= value <= 5000:
            raise ValueError("vad_silence_ms: от 300 до 5000")
    elif name == "vad_threshold":
        value = float(str(value).replace(",", "."))
        if not 0.001 <= value <= 0.3:
            raise ValueError("vad_threshold: от 0,001 до 0,3")
    else:
        raise ValueError(f"нет такой настройки: {name}")
    return value


def load_settings(store: Any, cfg: Any = None) -> VoiceSettings:
    s = VoiceSettings()
    if cfg is not None:
        s.lang = str((cfg.get("voice", {}) or {}).get("lang") or s.lang)
    try:
        saved = json.loads(store.get_setting(SETTING, "") or "{}")
    except ValueError:
        saved = {}
    names = {f.name for f in fields(VoiceSettings)}
    for k, v in saved.items():
        if k in names:
            try:
                setattr(s, k, _check(k, v))
            except (ValueError, TypeError):
                pass  # испорченное значение — остаётся по умолчанию
    return s


def save_settings(store: Any, values: dict, cfg: Any = None) -> VoiceSettings:
    """Сначала проверяются все значения, потом сохраняются: при ошибке (ValueError) не меняется ничего."""
    checked = {}
    for k, v in values.items():
        if v is None:
            continue
        try:
            checked[k] = _check(k, v)
        except ValueError as e:
            raise ValueError(str(e) if str(e).startswith(k) else f"{k}: неверное значение «{v}»") from None
        except TypeError:
            raise ValueError(f"{k}: неверное значение «{v}»") from None
    s = load_settings(store, cfg)
    for k, v in checked.items():
        setattr(s, k, v)
    current = asdict(s)
    store.set_setting(SETTING, json.dumps(current, ensure_ascii=False))
    return s


# ---------- английские слова в русской речи ----------
def parse_fixes(text: str) -> list[tuple[str, str]]:
    """«клод код = Claude Code» по строке → [(что слышится, что имелось в виду)], длинные первыми."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        heard, sep, meant = (line.partition("=") if "=" in line else line.partition("→"))
        heard, meant = " ".join(heard.split()), meant.strip()
        if not sep or not heard or not meant:
            raise ValueError(f"fixes: строка {n} — нужно «что слышится = что имелось в виду»")
        out.append((heard, meant))
    return sorted(out, key=lambda x: -len(x[0]))


def apply_fixes(text: str, fixes: str) -> str:
    """Заменить в сказанном слова из словаря целиком, без учёта регистра и разницы ё/е."""
    try:
        pairs = parse_fixes(fixes)
    except ValueError:
        return text
    for heard, meant in pairs:
        pattern = r"\s+".join(re.sub("[её]", "[её]", re.escape(w)) for w in heard.lower().split())
        text = re.sub(rf"(?<!\w){pattern}(?!\w)", lambda _m, m=meant: m, text, flags=re.IGNORECASE)
    return text


def whisper_prompt(s: VoiceSettings, app_names: list[str] = ()) -> str:
    """Подсказка Whisper: как пишутся слова, которые хозяин говорит. Сначала свои слова, потом словарь,
    потом программы с латинскими названиями."""
    words: list[str] = []
    try:
        meant = [m for _h, m in parse_fixes(s.fixes)]
    except ValueError:
        meant = []
    for w in [*re.split(r"[,;\n]+", s.hotwords), *meant, *app_names]:
        w = " ".join(w.split())
        if w and w not in words and (w in s.hotwords or not re.search(r"[а-яё]", w, re.I)):
            words.append(w)
    head = "Джарвис, открой Claude Code. "
    out = ""
    for w in words:
        if len(head) + len(out) + len(w) + 2 > MAX_PROMPT:
            break
        out += (", " if out else "") + w
    return head + (out + "." if out else "")


def own_words(s: VoiceSettings) -> list[str]:
    """Свои слова хозяина («имена, названия, термины») из раздела «Голос»."""
    return [w for w in (" ".join(x.split()) for x in re.split(r"[,;\n]+", s.hotwords)) if w]


# ---------- что установлено ----------
def voice_dir(data_dir: Path) -> Path:
    return data_dir / "voice"


def _importable(name: str) -> bool:
    import importlib.util  # noqa: PLC0415
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def piper_module() -> Any:
    for name in ("piper_tts", "piper"):
        try:
            module = __import__(name)
            if hasattr(module, "PiperVoice"):
                return module
        except Exception:  # noqa: BLE001
            continue
    return None


def piper_binary(data_dir: Path) -> str | None:
    exe = "piper.exe" if sys.platform == "win32" else "piper"
    local = voice_dir(data_dir) / "piper" / exe
    if local.exists():
        return str(local)
    return shutil.which("piper")


def sherpa_models(data_dir: Path) -> list[str]:
    root = voice_dir(data_dir) / "sherpa"
    if not root.is_dir():
        return []
    return sorted(d.name for d in root.iterdir()
                  if d.is_dir() and not d.name.startswith(".") and (d / "tokens.txt").exists())


def local_stt(data_dir: Path) -> dict:
    """Можно ли слушать прямо здесь, без браузера: движок, модели и что предложить скачать одной кнопкой."""
    name, (about, mb, _sha) = next(iter(SHERPA_CATALOG.items()))
    return {"installed": _importable("sherpa_onnx"), "models": sherpa_models(data_dir),
            "offer": {"name": name, "about": about, "mb": mb}}


def _piper_files(root: Path) -> list[Path]:
    """Голоса Piper в папке и подпапках (в том числе по ссылкам): .onnx рядом с .onnx.json."""
    out = []
    if root.is_dir():
        for folder, _dirs, files in os.walk(root, followlinks=True):
            out += [Path(folder) / f for f in files if f.endswith(".onnx") and f + ".json" in files]
    return sorted(out, key=lambda p: p.name)


def piper_voices(data_dir: Path) -> list[str]:
    return [p.name for p in _piper_files(voice_dir(data_dir) / "piper")]


def whisper_downloaded(data_dir: Path, model: str) -> bool:
    root = voice_dir(data_dir) / "whisper"
    try:
        import faster_whisper  # noqa: PLC0415
        faster_whisper.download_model(model, local_files_only=True, cache_dir=str(root))
        return True
    except Exception:  # noqa: BLE001
        return False


def availability(data_dir: Path) -> dict:
    """Какие движки можно включить: пакеты и модели на этом компьютере."""
    has_whisper = _importable("faster_whisper")
    frozen = getattr(sys, "frozen", False)
    # В Jarvis.exe pip нет: подсказка говорит, что делать именно этому человеку.
    hint = {"whisper": "в Jarvis.exe его нет — он есть в версии из исходников (pip install faster-whisper)",
            "sherpa": "в этой сборке Jarvis.exe его нет — возьмите сборку с голосом",
            "piper": "положите piper.exe в папку data/voice/piper или возьмите сборку с голосом"} if frozen else {
            "whisper": "pip install faster-whisper",
            "sherpa": "запустите install.ps1 (на macOS и Linux — install.sh) ещё раз или pip install sherpa-onnx", "piper": "pip install piper-tts"}
    return {
        "whisper": {"installed": has_whisper, "models": list(WHISPER_MODELS),
                    "downloaded": [m for m in WHISPER_MODELS if has_whisper and whisper_downloaded(data_dir, m)],
                    "install": hint["whisper"]},
        "sherpa": {"installed": _importable("sherpa_onnx"), "models": sherpa_models(data_dir),
                   "folder": str(voice_dir(data_dir) / "sherpa"), "install": hint["sherpa"],
                   "catalog": [{"name": n, "about": about, "mb": mb} for n, (about, mb, _s) in SHERPA_CATALOG.items()]},
        "piper": {"installed": piper_module() is not None or piper_binary(data_dir) is not None,
                  "voices": piper_voices(data_dir), "folder": str(voice_dir(data_dir) / "piper"),
                  "catalog": [{"name": n, "about": about, "mb": mb} for n, (_p, about, mb) in PIPER_CATALOG.items()],
                  "install": hint["piper"]},
    }


def resource_advice(s: VoiceSettings, gpu_list: list[hardware.Gpu], llm_vram: int = 0) -> dict:
    """Где запускать Whisper, чтобы не мешать своей модели: на видеокарте, только если хватает места
    вместе с загруженной LLM, иначе на процессоре (int8)."""
    vram_need, ram_need = (int(x * hardware.GiB) for x in WHISPER_MODELS[s.whisper_model])
    free = max((g.free for g in gpu_list), default=0)
    if s.whisper_device == "cpu" or not gpu_list:
        device, why = "cpu", "на процессоре (int8)" + ("" if gpu_list else ": видеокарты NVIDIA нет")
    elif free - vram_need >= int(0.5 * hardware.GiB):
        device, why = "cuda", f"на видеокарте: нужно ≈{hardware.gb(vram_need)} ГБ, свободно {hardware.gb(free)} ГБ"
    elif s.whisper_device == "cuda":
        device, why = "cuda", (f"на видеокарте, но свободно только {hardware.gb(free)} ГБ при нужных "
                               f"≈{hardware.gb(vram_need)} ГБ — может не хватить своей модели")
    else:
        device, why = "cpu", (f"на процессоре: в видеокарте свободно {hardware.gb(free)} ГБ, а нужно "
                              f"≈{hardware.gb(vram_need)} ГБ — место оставлено своей модели")
    warn = ""
    if device == "cuda" and llm_vram and free - vram_need < int(0.5 * hardware.GiB):
        warn = "Whisper и своя модель вместе могут не поместиться в видеокарту — выберите cpu или модель поменьше."
    if s.whisper_model in ("medium", "large-v3") and device == "cpu":
        warn = warn or f"{s.whisper_model} на процессоре распознаёт медленно — для i5 лучше small или base."
    return {"device": device, "compute_type": "float16" if device == "cuda" else "int8", "why": why,
            "need_vram": vram_need, "need_ram": ram_need, "warning": warn}


# ---------- звук ----------
def read_wav(data: bytes) -> tuple[list[float], int]:
    """WAV (PCM 16 бит) → отсчёты от -1 до 1 (моно) и частота."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if w.getsampwidth() != 2:
                raise ValueError("нужен WAV 16 бит")
            rate, channels = w.getframerate(), w.getnchannels()
            if w.getnframes() > rate * MAX_SECONDS:
                raise ValueError(f"запись длиннее {MAX_SECONDS} секунд")
            pcm = array.array("h", w.readframes(w.getnframes()))
    except (wave.Error, EOFError) as e:
        raise ValueError(f"не WAV: {e}") from None
    if sys.byteorder == "big":
        pcm.byteswap()
    samples = [x / 32768 for x in pcm]
    if channels > 1:
        samples = [sum(samples[i:i + channels]) / channels for i in range(0, len(samples), channels)]
    return samples, rate


def resample(samples: list[float], rate: int, target: int = SAMPLE_RATE) -> list[float]:
    if rate == target or not samples:
        return samples
    n = int(len(samples) * target / rate)
    step = rate / target
    out = []
    for i in range(n):
        pos = i * step
        j = int(pos)
        frac = pos - j
        nxt = samples[j + 1] if j + 1 < len(samples) else samples[j]
        out.append(samples[j] * (1 - frac) + nxt * frac)
    return out


def to_wav(samples: list[float], rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(array.array("h", (max(-32768, min(32767, int(x * 32767))) for x in samples)).tobytes())
    return buf.getvalue()


# ---------- движки ----------
class VoiceError(Exception):
    pass


class WhisperEngine:
    def __init__(self, model: str, device: str, compute_type: str, root: Path):
        try:
            from faster_whisper import WhisperModel  # noqa: PLC0415
        except ImportError:
            raise VoiceError("Не установлен faster-whisper: pip install faster-whisper") from None
        try:
            # local_files_only: модель не скачивается сама — только кнопкой «Скачать»
            self.model = WhisperModel(model, device=device, compute_type=compute_type, download_root=str(root),
                                      local_files_only=True)
        except Exception as e:  # noqa: BLE001
            text = str(e)
            if "local" in text.lower() or "snapshot" in text.lower() or "not found" in text.lower():
                raise VoiceError(f"Модель Whisper «{model}» не скачана. Скачайте её в ⚙️ «Голос».") from None
            raise VoiceError(f"Whisper не запустился ({device}): {type(e).__name__}: {e}") from None

    def transcribe(self, samples: list[float], lang: str, prompt: str = "") -> str:
        import numpy as np  # noqa: PLC0415 — приходит вместе с faster-whisper

        # initial_prompt подсказывает написание: «Claude Code», а не «клод код»; lang "" — язык определит Whisper
        segments, info = self.model.transcribe(np.asarray(samples, dtype=np.float32), language=lang[:2] or None,
                                               beam_size=1, vad_filter=False, condition_on_previous_text=False,
                                               initial_prompt=prompt or None)
        text = " ".join(seg.text.strip() for seg in segments).strip()
        self.last_lang = str(getattr(info, "language", "") or "") or guess_lang(text)
        return text


def _transducer_type(encoder: Path, decoder: Path) -> str:
    """Zipformer или NeMo (GigaAM, Parakeet) — по описанию внутри самих файлов.

    Угадывать нельзя: не тот тип или повреждённый файл — и библиотека завершает всю программу, а не бросает ошибку."""
    def tail(path: Path) -> bytes:      # описание модели лежит в конце файла .onnx
        with open(path, "rb") as f:
            f.seek(max(0, path.stat().st_size - (1 << 20)))
            return f.read()
    dec = tail(decoder)
    if b"vocab_size" in dec and b"context_size" in dec:
        return "transducer"
    enc = tail(encoder)
    if b"pred_hidden" in enc and b"vocab_size" in enc:
        return "nemo_transducer"
    raise VoiceError(f"Не понял, что за модель в {encoder.parent.name}: файлы повреждены или другого вида. "
                     f"Удалите папку {encoder.parent} и скачайте модель снова.")


# Подсказки (hotwords) помогают с этой версии sherpa-onnx: на 1.13.8 и 2.0.0 проверено — имя почти не узнаётся.
# На старых распознаём как раньше: с незнакомым режимом библиотека завершает весь процесс.
SHERPA_HOTWORDS_FROM = (2, 0, 4)
NAME_SCORE, WORD_SCORE = 3.0, 1.5       # сила подсказки для имени и для своих слов хозяина
MAX_HOTWORDS = 60


def _sherpa_version(module: Any) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", str(getattr(module, "__version__", "")))[:3])


def hotword_tokens(phrase: str, vocab: set[str]) -> str:
    """Слово или фраза → кусочки из словаря модели через пробел («▁Д жа р ви с»); "" — модель таких букв не знает.

    Модель с заглавными буквами (GigaAM) пишет имена с заглавной, без них (Zipformer) — всё строчными."""
    words = re.findall(r"\w+", phrase)
    if any(t.isupper() for t in vocab if len(t) == 1):
        words = [w if any(c.isupper() for c in w) else w.capitalize() for w in words]
    else:
        words = [w.lower() for w in words]
    out = []
    for word in words:
        rest = "▁" + word
        while rest:
            piece = next((rest[:n] for n in range(len(rest), 0, -1) if rest[:n] in vocab), "")
            if not piece:
                return ""
            out.append(piece)
            rest = rest[len(piece):]
    return " ".join(out)


def sherpa_hotwords(names: list[str], words: list[str], vocab: set[str]) -> list[str]:
    """Строки подсказок для sherpa-onnx: сначала имя помощника, потом свои слова хозяина (послабее)."""
    # Русская модель на подсказку «jarvis» начинает писать латиницей и чаще ошибается в остальных словах.
    names = [n for n in names if re.search("[а-яё]", n, re.I)] or list(names)
    lines: dict[str, float] = {}
    for group, score in ((names, NAME_SCORE), (words, WORD_SCORE)):
        for w in group:
            tokens = hotword_tokens(w, vocab)
            if tokens and len(tokens.split()) > 1:      # один кусочек — обычное слово, модель его и так знает
                lines.setdefault(tokens, score)
    return [f"{t} :{score}" for t, score in list(lines.items())[:MAX_HOTWORDS]]


class SherpaEngine:
    def __init__(self, folder: Path, threads: int = 2, names: list[str] = (), words: list[str] = (), paths: int = 4):
        try:
            import sherpa_onnx  # noqa: PLC0415
        except ImportError:
            raise VoiceError("Не установлен sherpa-onnx: pip install sherpa-onnx") from None
        if not (folder / "tokens.txt").exists():
            raise VoiceError(f"В папке {folder} нет модели sherpa-onnx (tokens.txt).")

        def pick(part: str) -> str | None:
            found = sorted(folder.glob(f"*{part}*.int8.onnx")) or sorted(folder.glob(f"*{part}*.onnx"))
            return str(found[0]) if found else None
        enc, dec, join = pick("encoder"), pick("decoder"), pick("joiner")
        tokens = str(folder / "tokens.txt")
        try:
            if enc and dec and join:
                # Имени «Джарвис» модель не знает и пишет «Джой» или «Чарльз». Подсказка с именем и своими
                # словами хозяина это исправляет; ей нужен поиск по нескольким вариантам, а не по одному.
                hints: dict[str, Any] = {}
                lines = []
                if _sherpa_version(sherpa_onnx) >= SHERPA_HOTWORDS_FROM:
                    vocab = {line.rsplit(" ", 1)[0] for line in
                             (folder / "tokens.txt").read_text(encoding="utf-8").splitlines() if line.strip()}
                    lines = sherpa_hotwords(list(names), list(words), vocab)
                if lines:
                    hint_file = folder / "hotwords.txt"
                    try:
                        hint_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
                        hints = {"decoding_method": "modified_beam_search", "max_active_paths": paths,
                                 "hotwords_file": str(hint_file), "hotwords_score": NAME_SCORE, "modeling_unit": "cjkchar"}
                    except OSError as e:        # папка только для чтения — распознаём без подсказок
                        log.warning("Подсказки распознаванию не записаны: %s", e)
                self.rec = sherpa_onnx.OfflineRecognizer.from_transducer(
                    encoder=enc, decoder=dec, joiner=join, tokens=tokens, num_threads=threads,
                    model_type=_transducer_type(Path(enc), Path(dec)), **hints)
            elif enc and dec and "whisper" in folder.name.lower():
                self.rec = sherpa_onnx.OfflineRecognizer.from_whisper(encoder=enc, decoder=dec, tokens=tokens,
                                                                      num_threads=threads)
            else:
                raise VoiceError(f"Не понял, что за модель в {folder.name}: нужны encoder, decoder, joiner и tokens.txt.")
        except (RuntimeError, ValueError, OSError) as e:
            raise VoiceError(f"Распознавание не запустилось ({folder.name}): {e}") from None

    def transcribe(self, samples: list[float], lang: str, prompt: str = "") -> str:
        stream = self.rec.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        self.rec.decode_stream(stream)
        return str(stream.result.text).strip()


def piper_synthesize(text: str, voice_path: Path, rate: float = 1.0, data_dir: Path | None = None,
                     run: Callable = subprocess.run, pitch: float = 1.0) -> bytes:
    """Озвучить текст голосом Piper → WAV. Пакет piper-tts, а если его нет — программа piper.
    pitch: фраза растягивается во столько раз, а окно проигрывает её во столько же раз быстрее
    без сохранения высоты — длительность прежняя, а голос ниже (pitch < 1) или выше."""
    if not voice_path.exists():
        raise VoiceError(f"Нет голоса Piper {voice_path.name}.")
    length = round(pitch / rate, 3)
    module = piper_module()
    if module is not None:
        voice = _piper_voice(module, voice_path)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            cfg = module.SynthesisConfig(length_scale=length) if hasattr(module, "SynthesisConfig") else None
            voice.synthesize_wav(text, w, syn_config=cfg)
        return buf.getvalue()
    exe = piper_binary(data_dir) if data_dir else shutil.which("piper")
    if not exe:
        raise VoiceError("Piper не установлен: pip install piper-tts (или положите piper.exe в data/voice/piper).")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "say.wav"
        # Без оболочки: текст идёт на вход программы, а не в командную строку.
        res = run([exe, "--model", str(voice_path), "--output_file", str(out), "--length_scale", str(length)],
                  input=text.encode("utf-8"), capture_output=True, timeout=60)
        if res.returncode != 0 or not out.exists():
            raise VoiceError("Piper не смог озвучить: " + (res.stderr or b"").decode("utf-8", "replace")[-300:])
        return out.read_bytes()


_piper_cache: dict[str, Any] = {}


def _piper_voice(module: Any, path: Path) -> Any:
    key = str(path)
    if key not in _piper_cache:
        _piper_cache.clear()  # держим в памяти один голос
        _piper_cache[key] = module.PiperVoice.load(str(path))
    return _piper_cache[key]


class Voice:
    """Движки голоса с ленивой загрузкой: модель грузится при первой фразе и остаётся в памяти."""

    def __init__(self, cfg: Any, store: Any, *, gpus: Callable[[], list] = lambda: hardware.gpus(),
                 engine_factory: Callable[..., Any] | None = None,
                 app_names: Callable[[], list[str]] = lambda: []):
        self.cfg, self.store = cfg, store
        self._gpus = gpus
        self._app_names = app_names
        self._factory = engine_factory
        self._lock = threading.Lock()
        self._engine: tuple[tuple, Any] | None = None
        self.download_lock = threading.Lock()
        self.progress = {"stage": "", "done": 0, "total": 0}   # что сейчас делает setup_sherpa: видно в окне
        self._speak_lock = threading.Lock()

    @property
    def data_dir(self) -> Path:
        return self.cfg.data_dir

    def settings(self) -> VoiceSettings:
        return load_settings(self.store, self.cfg)

    def _make(self, s: VoiceSettings) -> tuple[tuple, Any]:
        if s.stt_engine == "whisper":
            adv = resource_advice(s, self._gpus())
            key = ("whisper", s.whisper_model, adv["device"], adv["compute_type"])
            if self._factory:
                return key, self._factory(*key)
            return key, WhisperEngine(s.whisper_model, adv["device"], adv["compute_type"],
                                      voice_dir(self.data_dir) / "whisper")
        if s.stt_engine == "sherpa":
            if not s.sherpa_model:
                raise VoiceError("Не выбрана модель sherpa-onnx.")
            key = self._key(s)
            folder = voice_dir(self.data_dir) / "sherpa" / s.sherpa_model
            return key, (self._factory(*key[:2]) if self._factory
                         else SherpaEngine(folder, names=self.wake_names(), words=own_words(s)))
        raise VoiceError("Распознавание идёт в браузере: локальный движок не выбран.")

    def transcribe(self, wav: bytes) -> str:
        return self.recognize(wav)["text"]

    def recognize(self, wav: bytes) -> dict:
        """Фраза (WAV) → {"text", "lang"}: текст и язык фразы (ru, en, kk…), чтобы ответить и озвучить на нём."""
        s = self.settings()
        samples, rate = read_wav(wav)
        samples = resample(samples, rate)
        with self._lock:
            engine = self._load(s)
            prompt = whisper_prompt(s, self._app_names()) if s.stt_engine == "whisper" else ""
            auto = s.lang_mode == "auto" and s.stt_engine == "whisper"
            text = engine.transcribe(samples, "" if auto else s.lang, prompt)
            # язык фразы: от Whisper (сам определил) или по буквам
            lang = (getattr(engine, "last_lang", "") if auto else "") or guess_lang(text) or s.lang[:2]
        return {"text": text, "lang": lang}

    def _load(self, s: VoiceSettings) -> Any:
        """Движок для этих настроек (под self._lock): тот, что уже в памяти, или новый."""
        if self._engine is None or self._engine[0] != self._key(s):
            self._engine = None
            self._engine = self._make(s)
        return self._engine[1]

    def prepare(self) -> bool:
        """Загрузить модель заранее, когда включили микрофон: иначе первое «Джарвис» ждёт её загрузки."""
        s = self.settings()
        if s.stt_engine == "browser":
            return False
        with self._lock:
            self._load(s)
        return True

    def wake_names(self) -> list[str]:
        """Слова вызова из config.yaml — их же ждёт окно в начале фразы."""
        words = (self.cfg.get("voice", {}) or {}).get("wake_words") or []
        return [str(w).strip() for w in words if str(w).strip()] if isinstance(words, list) else []

    def _key(self, s: VoiceSettings) -> tuple:
        if s.stt_engine == "whisper":
            adv = resource_advice(s, self._gpus())
            return ("whisper", s.whisper_model, adv["device"], adv["compute_type"])
        return (s.stt_engine, s.sherpa_model, tuple(own_words(s)))      # поменялись свои слова — новые подсказки

    def release(self) -> None:
        with self._lock:
            self._engine = None

    def speak(self, text: str) -> bytes:
        s = self.settings()
        if s.tts_engine != "piper" or not s.piper_voice:
            raise VoiceError("Озвучка идёт в браузере: голос Piper не выбран.")
        root = voice_dir(self.data_dir) / "piper"
        path = next((p for p in _piper_files(root) if p.name == s.piper_voice), root / s.piper_voice)
        with self._speak_lock:  # один голос Piper в памяти — фразы озвучиваются по очереди
            return piper_synthesize(text, path, s.rate, self.data_dir, pitch=s.pitch)

    def setup_sherpa(self, name: str, opener: Callable = urllib.request.urlopen) -> None:
        """Одна кнопка «Включить голос»: скачать модель, если её ещё нет, проверить, что она загружается,
        и сделать её распознаванием. Настройки меняются, только когда всё получилось."""
        _check("sherpa_model", name)
        if name not in SHERPA_CATALOG and name not in sherpa_models(self.data_dir):
            raise ValueError("Такой модели нет в списке.")
        if not self._factory and not _importable("sherpa_onnx"):     # не качать сотни МБ зря
            raise VoiceError("Не установлен sherpa-onnx: " + availability(self.data_dir)["sherpa"]["install"])
        if not self.download_lock.acquire(blocking=False):
            raise VoiceError("Уже что-то скачивается.")
        try:
            if name not in sherpa_models(self.data_dir):
                self._download_sherpa(name, opener)
            self.progress = {"stage": "load", "done": 0, "total": 0}
            s = replace(self.settings(), stt_engine="sherpa", sherpa_model=name)
            with self._lock:
                self._engine = None
                self._engine = self._make(s)
            save_settings(self.store, {"stt_engine": "sherpa", "sherpa_model": name}, self.cfg)
        finally:
            self.progress = {"stage": "", "done": 0, "total": 0}
            self.download_lock.release()

    def _download_sherpa(self, name: str, opener: Callable) -> None:
        _about, mb, sha = SHERPA_CATALOG[name]
        root = voice_dir(self.data_dir) / "sherpa"
        archive, unpacked = root / f"{name}.part", root / f".{name}"
        try:
            root.mkdir(parents=True, exist_ok=True)
            digest, done = hashlib.sha256(), 0
            with opener(SHERPA_URL.format(name=name), timeout=60) as r, open(archive, "wb") as f:
                total = int((getattr(r, "headers", None) or {}).get("Content-Length") or mb * 1_000_000)
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    self.progress = {"stage": "download", "done": done, "total": total}
            if digest.hexdigest() != sha:       # оборвалось или подменили по дороге
                raise OSError("файл скачался не полностью или повреждён")
            self.progress = {"stage": "unpack", "done": 0, "total": 0}
            shutil.rmtree(unpacked, ignore_errors=True)
            unpacked.mkdir()
            with tarfile.open(archive, "r:bz2") as tar:
                for m in tar:                   # только сами файлы модели, без путей из архива
                    base = Path(m.name).name
                    if m.isfile() and (base.endswith(".onnx") or base in ("tokens.txt", "LICENSE")):
                        with tar.extractfile(m) as src, open(unpacked / base, "wb") as dst:
                            shutil.copyfileobj(src, dst, 1 << 20)
            (root / name).mkdir(exist_ok=True)
            for f in sorted(unpacked.iterdir(), key=lambda f: f.name == "tokens.txt"):
                f.replace(root / name / f.name)  # tokens.txt последним: без него папка — ещё не модель
        except (OSError, HTTPException, tarfile.TarError, EOFError) as e:
            raise VoiceError(f"Не удалось скачать модель: {e}") from None
        finally:
            archive.unlink(missing_ok=True)
            shutil.rmtree(unpacked, ignore_errors=True)

    def download_piper(self, name: str, opener: Callable = urllib.request.urlopen) -> None:
        """Скачать голос Piper из PIPER_CATALOG — только по нажатию кнопки, с согласия человека."""
        if name not in PIPER_CATALOG:
            raise ValueError("Такого голоса нет в списке.")
        if not self.download_lock.acquire(blocking=False):
            raise VoiceError("Уже что-то скачивается.")
        folder = voice_dir(self.data_dir) / "piper"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for ext in (".onnx.json", ".onnx"):        # .onnx последним: голос виден, только когда скачан целиком
                url = PIPER_URL.format(path=PIPER_CATALOG[name][0], name=name, ext=ext)
                part = folder / f"{name}{ext}.part"
                with opener(url, timeout=60) as r, open(part, "wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
                size = (getattr(r, "headers", None) or {}).get("Content-Length")
                if size and part.stat().st_size != int(size):  # связь оборвалась: половина голоса — не голос
                    raise OSError("файл скачался не полностью")
                part.replace(folder / f"{name}{ext}")
        except (OSError, HTTPException) as e:
            for leftover in folder.glob(f"{name}*"):  # и .onnx.json без самого голоса
                if leftover.suffix == ".part" or not (folder / f"{name}.onnx").exists():
                    leftover.unlink(missing_ok=True)
            raise VoiceError(f"Не удалось скачать голос {name}: {e}") from None
        finally:
            self.download_lock.release()

    def download_whisper(self, model: str) -> None:
        """Скачать модель Whisper — только по нажатию кнопки, с согласия человека."""
        _check("whisper_model", model)
        try:
            import faster_whisper  # noqa: PLC0415
        except ImportError:
            raise VoiceError("Не установлен faster-whisper: pip install faster-whisper") from None
        if not self.download_lock.acquire(blocking=False):
            raise VoiceError("Модель уже скачивается.")
        try:
            faster_whisper.download_model(model, cache_dir=str(voice_dir(self.data_dir) / "whisper"))
        except Exception as e:  # noqa: BLE001
            raise VoiceError(f"Не удалось скачать модель {model}: {type(e).__name__}: {e}") from None
        finally:
            self.download_lock.release()
