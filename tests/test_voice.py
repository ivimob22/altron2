"""Голос на этом компьютере: настройки, WAV, совет по Whisper, движки подменены (моделей в тестах нет)."""
from __future__ import annotations

import math
import subprocess

import pytest
from fastapi.testclient import TestClient

from altron import hardware, voice
from altron.brain import Brain
from altron.events import EventBus
from altron.server import create_app

GiB = 2**30


def tone(seconds=0.5, rate=16_000, channels=1) -> bytes:
    samples = [0.3 * math.sin(2 * math.pi * 440 * i / rate) for i in range(int(seconds * rate))]
    if channels == 2:
        samples = [x for s in samples for x in (s, s)]
    import array, io, wave  # noqa: E401
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(array.array("h", (int(x * 32767) for x in samples)).tobytes())
    return buf.getvalue()


def test_settings_are_checked_and_kept(store, cfg):
    s = voice.save_settings(store, {"stt_engine": "whisper", "whisper_model": "base", "rate": "1,2",
                                    "stream_sentences": "false"}, cfg)
    assert (s.stt_engine, s.whisper_model, s.rate, s.stream_sentences) == ("whisper", "base", 1.2, False)
    for bad in ({"stt_engine": "cloud"}, {"rate": "5"}, {"piper_voice": "../../secret.onnx"},
                {"volume": "громко"}, {"vad_silence_ms": 10}, {"nope": 1}):
        with pytest.raises(ValueError):
            voice.save_settings(store, {"tts_engine": "piper", **bad}, cfg)
    assert voice.load_settings(store, cfg).tts_engine == "browser"     # при ошибке не сохранилось ничего
    store.set_setting(voice.SETTING, '{"rate": 99, "lang": "en-US"}')  # испорченное значение — по умолчанию
    s = voice.load_settings(store, cfg)
    assert s.rate == 1.0 and s.lang == "en-US"


def test_wav_is_read_mixed_and_resampled():
    samples, rate = voice.read_wav(tone(0.1, 48_000, channels=2))
    assert rate == 48_000 and len(samples) == 4800 and max(samples) > 0.29
    assert len(voice.resample(samples, rate)) == 1600
    back, r = voice.read_wav(voice.to_wav(samples[:100], 48_000))
    assert r == 48_000 and abs(back[50] - samples[50]) < 1e-3
    with pytest.raises(ValueError):
        voice.read_wav(b"not a wav")
    with pytest.raises(ValueError):
        voice.read_wav(tone(61, 8000))


@pytest.mark.parametrize("free,model,device,llm,warn", [
    (4.0, "small", "cuda", 3.6, ""),          # RTX 4060 с загруженной 4B: small помещается рядом
    (1.2, "small", "cpu", 6.5, ""),           # 9B заняла видеокарту — Whisper на процессор
    (4.0, "large-v3", "cpu", 3.6, "медленно"),
    (None, "base", "cpu", 0, ""),             # видеокарты нет
])
def test_whisper_placement_leaves_room_for_llm(free, model, device, llm, warn):
    gpus = [] if free is None else [hardware.Gpu("RTX 4060", 8 * GiB, int((8 - free) * GiB), int(free * GiB))]
    adv = voice.resource_advice(voice.VoiceSettings(whisper_model=model), gpus, int(llm * GiB))
    assert adv["device"] == device and adv["compute_type"] == ("float16" if device == "cuda" else "int8")
    assert (warn in adv["warning"]) if warn else adv["warning"] == ""


class FakeEngine:
    made: list = []

    def __init__(self, *key):
        self.key, self.heard = key, []
        FakeEngine.made.append(self)

    def transcribe(self, samples, lang, prompt=""):
        self.heard.append((len(samples), lang))
        self.prompts = getattr(self, "prompts", []) + [prompt]
        return "привет джарвис"


@pytest.fixture
def client(cfg, store, monkeypatch):
    monkeypatch.setattr(hardware, "gpus", lambda *a, **k: [])
    FakeEngine.made = []
    bus = EventBus()
    app = create_app(cfg, store, Brain(cfg, store, bus), bus)
    app.state.voice._factory = FakeEngine
    return TestClient(app, base_url="http://127.0.0.1:7777"), app


def test_transcribe_with_local_engine(client, store, cfg):
    c, app = client
    r = c.post("/api/voice/transcribe", content=tone(0.5, 48_000))
    assert r.status_code == 409 and "браузере" in r.json()["detail"]   # движок не выбран — честно говорим
    assert c.post("/api/voice/settings", json={"stt_engine": "whisper", "whisper_model": "tiny"}).status_code == 200
    r = c.post("/api/voice/transcribe", content=tone(0.5, 48_000), headers={"Content-Type": "audio/wav"})
    assert r.json() == {"text": "привет джарвис", "lang": "ru"}
    c.post("/api/voice/transcribe", content=tone(0.2))
    assert len(FakeEngine.made) == 1                                      # модель грузится один раз
    assert FakeEngine.made[0].key == ("whisper", "tiny", "cpu", "int8")
    assert FakeEngine.made[0].heard[0] == (8000, "ru-RU")                # 48 кГц → 16 кГц
    c.post("/api/voice/settings", json={"whisper_model": "base"})
    c.post("/api/voice/transcribe", content=tone(0.2))
    assert len(FakeEngine.made) == 2                                      # другая модель — новый движок
    assert c.post("/api/voice/transcribe", content=b"RIFFxx").status_code == 400
    assert c.post("/api/voice/settings", json={"stt_engine": "cloud"}).status_code == 400


def test_voice_info_lists_engines_and_privacy(client, cfg):
    c, _ = client
    (cfg.data_dir / "voice" / "sherpa" / "ru-small").mkdir(parents=True)
    (cfg.data_dir / "voice" / "sherpa" / "ru-small" / "tokens.txt").write_text("a 0", encoding="utf-8")
    (cfg.data_dir / "voice" / "sherpa" / "empty").mkdir()
    info = c.get("/api/voice").json()
    assert info["available"]["sherpa"]["models"] == ["ru-small"]
    assert info["settings"]["stt_engine"] == "browser" and "никуда" in info["privacy"]
    assert info["whisper_advice"]["device"] == "cpu"
    assert c.get("/api/status").json()["voice_engines"]["tts_engine"] == "browser"


def test_piper_program_is_called_without_shell(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "piper_module", lambda: None)
    model = tmp_path / "voice" / "piper" / "ru_RU-irina-medium.onnx"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"onnx")
    (tmp_path / "voice" / "piper" / ("piper.exe" if voice.sys.platform == "win32" else "piper")).write_bytes(b"")
    calls = []

    def run(cmd, input, capture_output, timeout):
        calls.append((cmd, input))
        out = cmd[cmd.index("--output_file") + 1]
        open(out, "wb").write(tone(0.1))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    wav = voice.piper_synthesize("Привет; rm -rf /", model, rate=2.0, data_dir=tmp_path, run=run)
    assert wav.startswith(b"RIFF")
    cmd, text = calls[0]
    assert isinstance(cmd, list) and cmd[cmd.index("--length_scale") + 1] == "0.5"
    assert text == "Привет; rm -rf /".encode()                  # текст — на вход программы, не в команду


def test_speak_needs_piper_voice(client):
    c, _ = client
    assert c.post("/api/voice/speak", json={"text": "привет"}).status_code == 409
    c.post("/api/voice/settings", json={"tts_engine": "piper", "piper_voice": "nope.onnx"})
    r = c.post("/api/voice/speak", json={"text": "привет"})
    assert r.status_code == 409 and "Нет голоса" in r.json()["detail"]


def test_whisper_download_only_known_models(client):
    c, _ = client
    assert c.post("/api/voice/whisper/download", json={"model": "../evil"}).status_code == 400


# ---------- английские слова в русской речи ----------
def test_fixes_turn_spoken_english_into_spelling():
    fixes = voice.DEFAULT_FIXES + "\nдискорд = Discord\n# заметка\n"
    assert voice.apply_fixes("Открой клод код, пожалуйста", fixes) == "Открой Claude Code, пожалуйста"
    assert voice.apply_fixes("Спроси КЛОД про погоду", fixes) == "Спроси Claude про погоду"     # «клод» отдельно
    assert voice.apply_fixes("включи Дискорд и гитхаб", fixes) == "включи Discord и GitHub"
    assert voice.apply_fixes("клодик и наклодил", fixes) == "клодик и наклодил"                 # только целые слова
    assert voice.apply_fixes("клод код", "сломано") == "клод код"
    with pytest.raises(ValueError, match="строка 2"):
        voice._check("fixes", "клод = Claude\nбез знака")


def test_whisper_prompt_lists_how_words_are_spelled():
    s = voice.VoiceSettings(hotwords="Альфа-банк, Kubernetes", fixes="дискорд = Discord")
    p = voice.whisper_prompt(s, ["Steam", "Блокнот (Notepad)", "Discord"])
    assert p.startswith("Джарвис, открой Claude Code.")
    assert "Альфа-банк" in p and "Kubernetes" in p and "Steam" in p
    assert p.count("Discord") == 1 and "Блокнот" not in p
    assert len(voice.whisper_prompt(s, [f"App{i}" for i in range(500)])) <= voice.MAX_PROMPT


def test_whisper_gets_prompt_with_app_names(client, store):
    c, app = client
    app.state.voice._app_names = lambda: ["Claude Code", "Discord"]
    c.post("/api/voice/settings", json={"stt_engine": "whisper", "whisper_model": "tiny", "hotwords": "Ollama"})
    c.post("/api/voice/transcribe", content=tone(0.2))
    prompt = FakeEngine.made[0].prompts[0]
    assert "Discord" in prompt and "Ollama" in prompt


def test_voice_messages_use_the_dictionary(client, monkeypatch):
    c, app = client
    heard = []
    import altron.brain as brain_mod
    monkeypatch.setattr(brain_mod.Brain, "run", lambda self, chat_id, text, channel: heard.append((text, channel)) or iter(()))
    c.post("/api/chat", json={"text": "открой клод код", "voice": True})
    c.post("/api/chat", json={"text": "открой клод код"})
    assert heard == [("открой Claude Code", "voice"), ("открой клод код", "web")]   # напечатанное не меняется


# ---------- смена голоса ----------
def test_pitch_stretches_piper_phrase(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "piper_module", lambda: None)
    model = tmp_path / "voice" / "piper" / "ru_RU-dmitri-medium.onnx"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"onnx")
    (tmp_path / "voice" / "piper" / ("piper.exe" if voice.sys.platform == "win32" else "piper")).write_bytes(b"")
    calls = []

    def run(cmd, input, capture_output, timeout):
        calls.append(cmd)
        open(cmd[cmd.index("--output_file") + 1], "wb").write(tone(0.1))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    voice.piper_synthesize("Привет", model, rate=1.0, data_dir=tmp_path, run=run, pitch=0.8)
    assert calls[0][calls[0].index("--length_scale") + 1] == "0.8"     # окно проиграет в 0,8 раза медленнее — ниже
    with pytest.raises(ValueError):
        voice._check("pitch", 3)


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def read(self, n=-1):
        out, self.data = self.data[:n if n > 0 else None], self.data[n if n > 0 else len(self.data):]
        return out

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_piper_voice_downloads_only_from_catalog(client, cfg):
    c, app = client
    urls = []

    def opener(url, timeout):
        urls.append(url)
        return FakeResponse(b"{}" if url.split("?")[0].endswith(".json") else b"onnx")
    app.state.voice.download_piper("ru_RU-dmitri-medium", opener=opener)
    assert all(u.startswith("https://huggingface.co/rhasspy/piper-voices/") for u in urls) and len(urls) == 2
    assert voice.piper_voices(cfg.data_dir) == ["ru_RU-dmitri-medium.onnx"]
    assert not list((cfg.data_dir / "voice" / "piper").glob("*.part"))
    assert c.post("/api/voice/piper/download", json={"voice": "../../evil"}).status_code == 400
    catalog = c.get("/api/voice").json()["available"]["piper"]["catalog"]
    assert {x["name"] for x in catalog} == set(voice.PIPER_CATALOG)

    def broken(url, timeout):
        raise OSError("нет сети")
    with pytest.raises(voice.VoiceError, match="нет сети"):
        app.state.voice.download_piper("ru_RU-irina-medium", opener=broken)
    assert "ru_RU-irina-medium.onnx" not in voice.piper_voices(cfg.data_dir)


def test_auto_language_and_voice_modes(client, store):
    c, app = client
    c.post("/api/voice/settings", json={"stt_engine": "whisper", "whisper_model": "tiny", "lang_mode": "auto"})

    class English(FakeEngine):
        def transcribe(self, samples, lang, prompt=""):
            self.heard.append((len(samples), lang))
            self.last_lang = "en"
            return "open the browser"
    app.state.voice._factory = English
    r = c.post("/api/voice/transcribe", content=tone(0.3)).json()
    assert r == {"text": "open the browser", "lang": "en"}
    assert FakeEngine.made[-1].heard[0][1] == ""            # язык не задан — Whisper определяет сам
    s = c.post("/api/voice/settings", json={"mode": "dialog", "barge_in": False, "barge_ratio": 3,
                                            "dialog_idle_s": 30, "adaptive_vad": True}).json()["settings"]
    assert s["mode"] == "dialog" and s["barge_in"] is False and s["barge_ratio"] == 3.0
    for bad in ({"mode": "always"}, {"barge_ratio": 100}, {"dialog_idle_s": 1}, {"lang_mode": "x"}):
        assert c.post("/api/voice/settings", json=bad).status_code == 400
    assert voice.load_settings(store).mode == "dialog"          # сохранено в базе


@pytest.mark.parametrize("text,lang", [("Привет, как дела?", "ru"), ("Open the door please", "en"),
                                       ("Сәлем, қалайсың?", "kk"), ("Їжак і ґанок", "uk"), ("123 !!", "")])
def test_guess_lang(text, lang):
    assert voice.guess_lang(text) == lang


def test_voice_logic_in_window():
    """Логика голоса окна (voice-logic.js): конец фразы, шум, перебивание, эхо, язык — проверка на Node."""
    import shutil
    from pathlib import Path
    node = shutil.which("node") or next((p for p in ("/opt/node22/bin/node",) if Path(p).exists()), None)
    if not node:
        pytest.skip("нет Node.js")
    script = Path(__file__).parent / "web" / "voice_logic_check.js"
    r = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_fixes_work_for_words_with_e_and_yo():
    assert voice.apply_fixes("открой джемини", voice.DEFAULT_FIXES) == "открой Gemini"
    for heard in ("телеграм", "Телеграм"):
        assert voice.apply_fixes(f"открой {heard}", "телеграм = Telegram") == "открой Telegram"
    assert voice.apply_fixes("елка и ёлка", "ёлка = Tree") == "Tree и Tree"


def test_truncated_piper_download_is_not_kept(cfg, store):
    import io

    class Short(io.BytesIO):
        headers = {"Content-Length": "1000"}

    v = voice.Voice(cfg, store)
    with pytest.raises(voice.VoiceError):
        v.download_piper("ru_RU-irina-medium", opener=lambda url, timeout: Short(b"x" * 10))
    assert not voice.piper_voices(cfg.data_dir)
    assert not [p for p in (cfg.data_dir / "voice" / "piper").iterdir()]
