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

    def transcribe(self, samples, lang):
        self.heard.append((len(samples), lang))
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
    assert r.json() == {"text": "привет джарвис"}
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
