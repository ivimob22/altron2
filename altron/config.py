"""Настройки Джарвиса: config/config.yaml поверх значений по умолчанию, ключи — отдельными файлами."""
from __future__ import annotations

import copy
import ipaddress
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

# В собранном Jarvis.exe настройки и данные лежат рядом с exe, а не во временной папке распаковки
# (sys._MEIPASS у onefile стирается после выхода). Где именно — решает default_home().
PROJECT_ROOT = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
                else Path(__file__).resolve().parent.parent)


def _writable(folder: Path) -> bool:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / f".altron-write-test-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def user_home() -> Path:
    """Папка Джарвиса в профиле пользователя: %LOCALAPPDATA%\\Jarvis в Windows, ~/.altron в остальных."""
    base = os.environ.get("LOCALAPPDATA") if sys.platform == "win32" else ""
    return Path(base) / "Jarvis" if base else Path.home() / ".altron"


def legacy_homes() -> list[Path]:
    """Где лежали настройки и память прежнего Альтрона (до переименования в Джарвиса): установка
    %LOCALAPPDATA%\\Programs\\Altron и папка %LOCALAPPDATA%\\Altron. Только Windows."""
    base = os.environ.get("LOCALAPPDATA") if sys.platform == "win32" else ""
    return [Path(base) / "Programs" / "Altron", Path(base) / "Altron"] if base else []


def _adopt_legacy(dst: Path) -> None:
    """Первый запуск Jarvis.exe: забрать копию настроек, ключей и памяти Альтрона, если они есть
    (оригиналы остаются на месте). Своё у Джарвиса уже есть — ничего не трогается."""
    for old in legacy_homes():
        if (old / "data").is_dir() and old.resolve() != dst.resolve():
            _copy_old_home(old, dst)
            return


def default_home(frozen: bool | None = None, exe_dir: Path | None = None) -> Path:
    """Где хранить config и data, если папка не задана (--home или ALTRON_HOME).

    Из исходников — папка проекта. Jarvis.exe — рядом с exe (переносная папка, установка в
    %LOCALAPPDATA%\\Programs\\Jarvis); если туда нельзя писать (например, Program Files) — в профиле
    пользователя (туда же копируются прежние настройки и память, если они лежали рядом с exe)."""
    env = os.environ.get("ALTRON_HOME")
    if env:
        return Path(env).expanduser().resolve()
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if not frozen:
        return PROJECT_ROOT
    exe_dir = exe_dir or PROJECT_ROOT
    if _writable(exe_dir / "data"):
        _adopt_legacy(exe_dir)
        return exe_dir
    home = user_home()
    _copy_old_home(exe_dir, home)
    _adopt_legacy(home)
    return home


def _copy_old_home(src: Path, dst: Path) -> None:
    """Папку с Jarvis.exe перенесли туда, где писать нельзя: настройки, ключи и память копируются
    в профиль пользователя (оригиналы остаются на месте). Уже существующее там не трогается:
    копируется только в отсутствующую или пустую папку."""
    import shutil  # noqa: PLC0415

    for sub in ("config", "data"):
        old, new = src / sub, dst / sub
        if not old.is_dir() or (new.is_dir() and any(new.iterdir())) or (new.exists() and not new.is_dir()):
            continue
        try:
            shutil.copytree(old, new, dirs_exist_ok=True)
        except OSError:
            pass

DEFAULTS: dict[str, Any] = {
    "assistant_name": "Джарвис",
    "model": "claude-opus-5-5",
    # Глубина размышлений: low | medium | high | xhigh | max. medium — быстрые ответы для голоса и чата.
    "effort": "medium",
    # Скорость ответа Claude: auto — по просьбе (простое — fast, трудное — smart, остальное — normal),
    # fast — лёгкая модель fast_model почти без раздумий, normal — model и effort отсюда,
    # smart — model с глубокими раздумьями. Выбор в окне настроек важнее.
    "speed": "auto",
    "fast_model": "claude-haiku-5-5",
    "max_tokens": 64000,
    # Резервная модель на стороне Anthropic, если основная откажется отвечать.
    "fallbacks": True,
    # Длинный разговор: его начало пересказывается в фоне тем же мозгом, который отвечал, чтобы не забываться.
    "auto_summary": True,
    # Поиск и чтение страниц в интернете (инструменты Anthropic, оплачиваются отдельно).
    "web_search": True,
    # Какой «мозг» отвечает: auto (первый, у которого есть ключ, по порядку brain_order) | claude | gemini | grok
    # | ollama. Выбор из окна настроек хранится в базе и важнее этого значения.
    "brain": "auto",
    "brain_order": ["claude", "gemini", "grok", "ollama"],
    "gemini_model": "gemini-flash-latest",
    "grok_model": "grok-4.7",  # если такой модели нет, Джарвис сам возьмёт самую новую доступную
    # Своя нейросеть в Ollama: адрес сервера и модель (пусто — не подключена; проще подключить в окне
    # «Мозг и ключи»). Всё ниже меняется и в окне настроек — выбор там важнее этих строк.
    # Значения подобраны под RTX 4060 (8 ГБ видеопамяти) и 16 ГБ оперативной.
    "ollama_url": "http://127.0.0.1:11434",
    "ollama_model": "",
    "ollama_smart_model": "",         # необязательная модель побольше для SMART, например qwen3.5:9b-q4_K_M
    "ollama_mode": "auto",            # auto — думает над трудным; fast — без размышлений; smart — думает всегда
    "ollama_num_ctx": 8192,           # сколько токенов модель держит в голове: больше — помнит дольше, но ест память
    "ollama_num_predict": 400,        # предел длины ответа в FAST (в токенах; -1 — без предела)
    "ollama_num_predict_smart": 2048,  # в SMART размышления тоже считаются в этот предел
    "ollama_temperature": 0.3,
    "ollama_top_p": None,             # пусто — значение самой модели
    "ollama_keep_alive": "10m",       # сколько держать модель в памяти после ответа (-1 — всегда)
    "ollama_warmup": True,            # загрузить модель в память при запуске, чтобы первый ответ был быстрым
    "ollama_unload_on_exit": True,    # при выходе освободить видеопамять
    # JARVIS MiniBrain — своя маленькая нейросеть для известных команд (папка jarvis_brain).
    # Режим меняется в окне (раздел «JARVIS MiniBrain»), выбор там важнее этих строк.
    "minibrain": {
        "mode": "hybrid",             # minibrain — только она; hybrid — остальное большой модели; ollama — без неё; off
        "threshold": None,            # порог уверенности 0.4–0.99; пусто — подобранный при обучении
        "device": "auto",             # auto и cpu — процессор (доли миллисекунды); cuda — видеокарта (нужен PyTorch)
        "home_page": "https://www.google.com",   # что открыть по команде «открой браузер»
        "search_url": "https://www.google.com/search?q=",
        "music": "",                  # программа («Spotify») или адрес для «включи музыку»; пусто — подобрать
    },
    # Как открывать Джарвиса: auto — своё окно (на Windows), а если его нет — браузер; window; browser.
    "ui": "auto",
    # Открывать ссылки в браузере на этом компьютере по просьбе.
    "allow_open_url": True,
    # Запускать программы, установленные на этом компьютере (только из списка программ системы).
    "allow_open_apps": True,
    "allow_window_control": True,
    # Папка, с которой Джарвису разрешено работать (читать и писать файлы).
    "workspace": "~/Jarvis-files",
    "server": {"host": "127.0.0.1", "port": 7777, "token": ""},
    "voice": {
        "wake_words": ["джарвис", "джервис", "жарвис", "jarvis"],
        "follow_up_seconds": 8,
        "lang": "ru-RU",
    },
    "telegram": {"enabled": False, "allowed_user_ids": []},
}


def anthropic_config_dir() -> Path:
    """Где SDK Anthropic хранит вход `ant auth login`: ~/.config/anthropic, в Windows — %APPDATA%\\Anthropic."""
    if os.environ.get("ANTHROPIC_CONFIG_DIR"):
        return Path(os.environ["ANTHROPIC_CONFIG_DIR"])
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        return (Path(appdata) if appdata else Path.home() / "AppData" / "Roaming") / "Anthropic"
    return Path.home() / ".config" / "anthropic"


def anthropic_login_exists() -> bool:
    """Выполнен ли вход в Anthropic без ключа (`ant auth login`): есть настройки активного профиля SDK."""
    base = anthropic_config_dir()
    profile = os.environ.get("ANTHROPIC_PROFILE", "").strip()
    if not profile:
        try:
            profile = (base / "active_config").read_text(encoding="utf-8").strip()
        except OSError:
            profile = ""
    profile = profile or "default"
    if any(c in profile for c in "/\\") or profile.startswith("."):
        return False
    return (base / "configs" / f"{profile}.json").is_file()


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _read_secret(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@dataclass
class Config:
    home: Path
    data: dict[str, Any] = field(default_factory=dict)

    # ---------- пути ----------
    @property
    def config_dir(self) -> Path:
        return self.home / "config"

    @property
    def data_dir(self) -> Path:
        d = self.home / "data"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def db_path(self) -> Path:
        return self.data_dir / "altron.db"

    @property
    def workspace(self) -> Path:
        ws = Path(os.path.expandvars(str(self.data.get("workspace") or "~/Jarvis-files"))).expanduser()
        if not ws.is_absolute():
            ws = self.home / ws
        ws.mkdir(parents=True, exist_ok=True)
        return ws.resolve()

    # ---------- значения ----------
    def get(self, key: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    @property
    def model(self) -> str:
        return str(self.get("model") or DEFAULTS["model"])

    @property
    def host(self) -> str:
        return str(os.environ.get("ALTRON_HOST") or self.get("server.host") or "127.0.0.1")

    @property
    def port(self) -> int:
        return int(os.environ.get("ALTRON_PORT") or self.get("server.port") or 7777)

    @property
    def token(self) -> str:
        return str(os.environ.get("ALTRON_TOKEN") or self.get("server.token") or "")

    @property
    def is_local_only(self) -> bool:
        if self.host == "localhost":
            return True
        try:
            return ipaddress.ip_address(self.host).is_loopback
        except ValueError:
            return False

    # ---------- ключи (никогда не попадают в git и журналы) ----------
    @property
    def anthropic_key(self) -> str:
        return os.environ.get("ANTHROPIC_API_KEY") or _read_secret(self.config_dir / "anthropic.key")

    def provider_key(self, provider: str) -> str:
        """Ключ «мозга»: claude, gemini, grok или ollama (нужен только Ollama на чужом сервере). Пусто — ключа нет."""
        if provider == "claude":
            return self.anthropic_key
        spec = PROVIDER_KEYS.get(provider)
        if not spec:
            return ""
        for env in spec["env"]:
            if os.environ.get(env):
                return os.environ[env]
        return _read_secret(self.config_dir / spec["file"])

    @property
    def telegram_token(self) -> str:
        return os.environ.get("TELEGRAM_BOT_TOKEN") or _read_secret(self.config_dir / "telegram.key")


PROVIDER_KEYS: dict[str, dict] = {
    "claude": {"file": "anthropic.key", "env": ["ANTHROPIC_API_KEY"], "prefix": "sk-ant-",
               "hint": "ключ Anthropic начинается с sk-ant-"},
    "gemini": {"file": "gemini.key", "env": ["GEMINI_API_KEY", "GOOGLE_API_KEY"], "prefix": "",
               "hint": "ключ Gemini берётся на aistudio.google.com"},
    "grok": {"file": "xai.key", "env": ["XAI_API_KEY"], "prefix": "xai-",
             "hint": "ключ xAI (Grok) начинается с xai-"},
    # Своей Ollama на этом компьютере ключ не нужен; он нужен, только если сервер Ollama его просит.
    "ollama": {"file": "ollama.key", "env": ["OLLAMA_API_KEY"], "prefix": "",
               "hint": "ключ Ollama — длинная строка без пробелов"},
    # Поиск в интернете для Gemini, Grok и Ollama (у Claude он свой) — по желанию.
    "brave": {"file": "brave.key", "env": ["BRAVE_API_KEY"], "prefix": "",
              "hint": "ключ Brave Search — длинная строка без пробелов"},
    "tavily": {"file": "tavily.key", "env": ["TAVILY_API_KEY"], "prefix": "tvly-",
               "hint": "ключ Tavily начинается с tvly-"},
}


def save_provider_key(cfg: "Config", provider: str, key: str) -> None:
    spec = PROVIDER_KEYS.get(provider)
    if spec is None:
        raise ValueError(f"неизвестный мозг: {provider}")
    key = key.strip()
    if len(key) < 20 or any(c.isspace() for c in key) or not key.startswith(spec["prefix"]):
        raise ValueError(f"это не похоже на ключ: {spec['hint']}")
    cfg.config_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.config_dir / spec["file"]
    path.write_text(key, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def delete_provider_key(cfg: "Config", provider: str) -> bool:
    spec = PROVIDER_KEYS.get(provider)
    if spec is None:
        raise ValueError(f"неизвестный мозг: {provider}")
    path = cfg.config_dir / spec["file"]
    if path.exists():
        path.unlink()
        return True
    return False


def save_anthropic_key(cfg: "Config", key: str) -> None:
    save_provider_key(cfg, "claude", key)


def load(home: str | Path | None = None) -> Config:
    root = Path(home or default_home()).expanduser().resolve()
    user: dict = {}
    cfg_file = root / "config" / "config.yaml"
    if cfg_file.exists():
        user = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
        if not isinstance(user, dict):
            raise ValueError(f"{cfg_file}: ожидался словарь настроек")
    _rename_legacy(user)
    return Config(home=root, data=_merge(DEFAULTS, user))


def _rename_legacy(user: dict) -> None:
    """Настройки от Альтрона: прежнее имя и слова вызова меняются на Джарвиса (файл не переписывается).
    Своё имя, заданное человеком, остаётся."""
    if str(user.get("assistant_name") or "").strip() in ("Альтрон", "Altron"):
        user["assistant_name"] = DEFAULTS["assistant_name"]
    voice = user.get("voice")
    if isinstance(voice, dict) and isinstance(voice.get("wake_words"), list) and \
            any(str(w).strip().lower() in ("альтрон", "altron") for w in voice["wake_words"]):
        voice["wake_words"] = list(DEFAULTS["voice"]["wake_words"])
