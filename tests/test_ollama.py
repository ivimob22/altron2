"""Своя модель в Ollama: поток ответа, инструменты, модели без инструментов, сбои. Сети нет."""
from __future__ import annotations

import json
import urllib.error

import pytest
from fastapi.testclient import TestClient

from altron.brain import Brain, remember_request
from altron.events import EventBus
from altron import providers
from altron.prompts import SYSTEM_PROMPT
from altron.tools import BY_NAME
from altron.providers import HttpError, ProviderError, ThinkFilter, ollama_base
from altron.server import create_app

from .conftest import FakeHttp, FakeStream

GEMINI_KEY = "AIzaSy" + "g" * 33


def texts(evs):
    return "".join(e["text"] for e in evs if e["type"] == "text")


def say(*pieces, done=True):
    out = [{"model": "altron", "message": {"role": "assistant", "content": p}, "done": False} for p in pieces]
    if done:
        out.append({"model": "altron", "message": {"role": "assistant", "content": ""}, "done": True})
    return out


def call(name, args):
    # Так присылает настоящая Ollama 0.40: id вызова, аргументы объектом (или строкой — тоже поймём).
    return [{"model": "altron", "message": {"role": "assistant", "content": "", "thinking": "думаю",
                                           "tool_calls": [{"id": "call_7brlkwot", "function": {
                                               "index": 0, "name": name, "arguments": args}}]},
             "done": False},
            {"model": "altron", "message": {"role": "assistant", "content": ""}, "done": True}]


# Так отвечает настоящая Ollama на вопросы о версии и о том, что умеет модель.
OLLAMA_ROUTES = {"/api/version": {"version": "0.30.2"},
                 "/api/show": {"capabilities": ["completion", "tools", "thinking"]}}


@pytest.fixture
def ollama_brain(cfg, store):
    def make(responses, http=None, routes=None):
        stream = FakeStream(responses)
        http = http or FakeHttp([])
        http.routes = {**OLLAMA_ROUTES, **(routes or {}), **http.routes}
        brain = Brain(cfg, store, EventBus(), http=http, stream=stream)
        brain.set_ollama("localhost:11434", "altron")
        return brain, stream
    return make


def test_base_url_is_normalized():
    assert ollama_base("") == "http://127.0.0.1:11434"
    assert ollama_base("localhost:11434/") == "http://localhost:11434"
    assert ollama_base("http://192.168.1.5:11434/api") == "http://192.168.1.5:11434"
    assert ollama_base("https://ollama.com/v1/") == "https://ollama.com"
    with pytest.raises(ProviderError):
        ollama_base("ftp://example.com")


def test_think_blocks_are_hidden_even_when_split():
    f = ThinkFilter()
    out = "".join(f.feed(c) for c in ["<thi", "nk>считаю…", "</th", "ink>\n\nОтвет: ", "4 <", "b> и всё"]) + f.flush()
    assert out == "Ответ: 4 <b> и всё"
    f = ThinkFilter()
    assert f.feed("<think>без конца") + f.flush() == ""


def test_not_connected_until_model_chosen(cfg, store):
    brain = Brain(cfg, store, EventBus(), http=FakeHttp([]), stream=FakeStream([]))
    assert not brain.available("ollama")
    cfg.data["ollama_model"] = "qwen3"            # из config.yaml
    assert brain.available("ollama") and brain.ollama_model() == "qwen3"
    brain.set_ollama("", "")                       # отключили в окне — важнее config.yaml
    assert not brain.available("ollama")


@pytest.mark.usefixtures("without_minibrain")
def test_ollama_streams_answer_and_uses_tools(ollama_brain, store):
    brain, stream = ollama_brain([
        call("remember", {"fact": "Хозяин любит чай"}),
        say("<think>надо ответить коротко</think>", "Запомнил: ", "ты любишь чай."),
    ])
    evs = list(brain.run(None, "Я люблю чай, сохрани это себе", "web"))  # без «запомни»: сохраняет модель
    assert [e["text"] for e in evs if e["type"] == "text"] == ["Запомнил: ", "ты любишь чай."]  # по кусочкам
    assert [e["label"] for e in evs if e["type"] == "tool"] == ["Запоминаю"]
    assert evs[-1] == {"type": "done", "text": "Запомнил: ты любишь чай.", "brain": "ollama", "model": "altron"}
    assert store.list_facts()[0]["text"] == "Хозяин любит чай"

    first, second = stream.calls
    assert first["url"] == "http://localhost:11434/api/chat" and first["headers"] == {}
    body = first["body"]
    assert body["model"] == "altron" and body["stream"] is True
    # FAST по умолчанию: настройки под RTX 4060, размышления выключены (модель и Ollama их понимают)
    assert body["options"] == {"num_ctx": 8192, "num_predict": 400, "temperature": 0.3}
    assert body["keep_alive"] == "10m" and body["think"] is False
    assert body["messages"][0]["role"] == "system" and "поиска в интернете" in body["messages"][0]["content"]
    assert body["messages"][1]["content"].startswith("<context>")
    assert {t["function"]["name"] for t in body["tools"]} >= {"remember", "open_url", "add_reminder"}
    assistant, tool = second["body"]["messages"][-2:]
    assert assistant["tool_calls"][0]["function"]["name"] == "remember"
    assert tool["role"] == "tool" and tool["tool_name"] == "remember" and "Запомнил" in tool["content"]
    assert tool["tool_call_id"] == "call_7brlkwot"

    # разговор продолжается: модель видит прошлые сообщения, а Claude потом увидит ответ Ollama
    chat = store.get_chat(evs[0]["id"])
    assert chat["api_messages"][-1]["content"] == [{"type": "text", "text": "Запомнил: ты любишь чай."}]
    stream.responses.append(say("Чай."))
    list(brain.run(evs[0]["id"], "Что я люблю?", "web"))
    roles = [m["role"] for m in stream.calls[-1]["body"]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


@pytest.mark.usefixtures("without_minibrain")
def test_tool_arguments_as_text_are_understood(ollama_brain, store):
    brain, _ = ollama_brain([
        call("add_reminder", json.dumps({"text": "Позвонить маме", "in_minutes": 30})),
        say("Напомню через полчаса."),
    ])
    assert texts(brain.run(None, "Напомни через полчаса позвонить маме", "web")) == "Напомню через полчаса."
    assert store.list_reminders()[0]["text"] == "Позвонить маме"


def test_model_without_tools_still_answers(ollama_brain):
    brain, stream = ollama_brain([
        HttpError(400, '{"error":"registry.ollama.ai/library/gemma2:2b does not support tools"}'),
        say("Привет! Я на своей модели."),
    ])
    evs = list(brain.run(None, "Привет", "web"))
    assert texts(evs) == "Привет! Я на своей модели." and not [e for e in evs if e["type"] == "error"]
    assert [e["label"] for e in evs if e["type"] == "tool"] == ["«altron» не умеет инструменты — отвечаю без них"]
    assert "tools" in stream.calls[0]["body"] and "tools" not in stream.calls[1]["body"]
    assert "инструменты недоступны" in stream.calls[1]["body"]["messages"][0]["content"]


def test_missing_model_is_explained(ollama_brain):
    brain, _ = ollama_brain([HttpError(404, '{"error":"model \\"altron\\" not found, try pulling it first"}')])
    errors = [e["message"] for e in brain.run(None, "Привет", "web") if e["type"] == "error"]
    assert errors == ["Модели «altron» нет в Ollama. Скачай её командой: ollama pull altron"]


def test_ollama_not_running_hands_over_to_next_brain(ollama_brain, cfg, store):
    (cfg.config_dir / "gemini.key").write_text(GEMINI_KEY, encoding="utf-8")
    http = FakeHttp([{"candidates": [{"content": {"role": "model", "parts": [{"text": "Отвечает Gemini."}]}}]}])
    brain, _ = ollama_brain([urllib.error.URLError(ConnectionRefusedError(111, "refused"))], http=http)
    store.set_setting("brain", "ollama")
    assert brain.candidates() == (["ollama", "gemini"], "")
    evs = list(brain.run(None, "Привет", "web"))
    assert [e["label"] for e in evs if e["type"] == "tool"] == ["Ollama не ответил — спрашиваю Gemini"]
    assert texts(evs) == "Отвечает Gemini." and evs[-1]["brain"] == "gemini"

    # без запасного мозга — понятная подсказка, что делать
    (cfg.config_dir / "gemini.key").unlink()
    brain._stream = FakeStream([urllib.error.URLError(ConnectionRefusedError(111, "refused"))])
    errors = [e["message"] for e in brain.run(None, "Привет", "web") if e["type"] == "error"]
    assert "Ollama не отвечает по адресу http://localhost:11434" in errors[0] and "ollama serve" in errors[0]


def test_window_connects_ollama(cfg, store):
    http = FakeHttp([{"models": [{"name": "qwen3:8b"}, {"name": "altron:latest"}]}])
    bus = EventBus()
    brain = Brain(cfg, store, bus, client=object(), http=http, stream=FakeStream([]))
    client = TestClient(create_app(cfg, store, brain, bus), base_url="http://127.0.0.1:7777")

    def ollama():
        return next(p for p in client.get("/api/status").json()["providers"] if p["id"] == "ollama")

    assert ollama()["key"] is False and ollama()["url"] == "http://127.0.0.1:11434"
    r = client.post("/api/ollama/models", json={"url": "127.0.0.1:11434"})
    assert r.json() == {"ok": True, "url": "http://127.0.0.1:11434", "models": ["altron:latest", "qwen3:8b"]}
    assert http.calls[0]["url"] == "http://127.0.0.1:11434/api/tags"

    r = client.post("/api/ollama", json={"url": "127.0.0.1:11434", "model": "altron:latest"})
    assert r.status_code == 200 and r.json()["brain"] == "ollama"
    assert ollama()["key"] is True and ollama()["model"] == "altron:latest"
    assert brain.candidates()[0][0] == "ollama"

    r = client.post("/api/ollama", json={"model": ""})          # отключить
    assert r.json()["brain"] == "auto" and ollama()["key"] is False

    http.responses.append(urllib.error.URLError(ConnectionRefusedError(111, "refused")))
    r = client.post("/api/ollama/models", json={"url": "http://127.0.0.1:11999"})
    assert r.status_code == 400 and "Ollama не отвечает" in r.json()["detail"]
    r = client.post("/api/ollama/models", json={"url": "file:///etc"})
    assert r.status_code == 400


# ---------- Jarvis 2.0: FAST/SMART, think, keep_alive, модель побольше, прогрев ----------
from altron import hardware  # noqa: E402
from altron.providers import OllamaSettings, keep_alive_value, parse_ollama_param, think_param  # noqa: E402

GiB = 2**30


def thinks(*pieces):
    """Модель сначала размышляет (message.thinking), потом отвечает."""
    out = [{"message": {"role": "assistant", "content": "", "thinking": p}, "done": False} for p in pieces]
    return out


def test_settings_have_defaults_for_rtx_4060_and_window_wins(cfg, store):
    brain = Brain(cfg, store, EventBus(), http=FakeHttp([]), stream=FakeStream([]))
    s = brain.ollama_settings()
    assert (s.mode, s.num_ctx, s.num_predict, s.temperature, s.keep_alive, s.top_p) == ("fast", 8192, 400, 0.3, "10m", None)
    assert s.options() == {"num_ctx": 8192, "num_predict": 400, "temperature": 0.3}
    cfg.data["ollama_temperature"] = 0           # ноль из config.yaml — тоже значение, а не «пусто»
    cfg.data["ollama_num_ctx"] = "много"         # ошибка в config.yaml не ломает Джарвиса
    assert brain.ollama_settings().temperature == 0 and brain.ollama_settings().num_ctx == 8192
    s = brain.set_ollama_params(mode="smart", num_ctx="8192", temperature="0,5", top_p="0.9", keep_alive="1h")
    assert (s.mode, s.num_ctx, s.temperature, s.top_p, s.keep_alive) == ("smart", 8192, 0.5, 0.9, "1h")
    assert s.options() == {"num_ctx": 8192, "num_predict": 2048, "temperature": 0.5, "top_p": 0.9}
    assert brain.set_ollama_params(top_p="").top_p is None
    with pytest.raises(ValueError):
        brain.set_ollama_params(num_ctx="100", mode="fast")    # всё или ничего
    assert brain.ollama_settings().num_ctx == 8192 and brain.ollama_settings().mode == "smart"


@pytest.mark.parametrize("name,value", [("num_ctx", "4096.5"), ("num_predict", 0), ("temperature", 3), ("mode", "turbo"),
                                        ("keep_alive", "10 минут"), ("smart_model", "rm -rf /"), ("num_ctx", True)])
def test_bad_params_are_rejected(name, value):
    with pytest.raises(ValueError):
        parse_ollama_param(name, value)


def test_keep_alive_and_think_rules():
    assert keep_alive_value("10m") == "10m" and keep_alive_value(" 1H30M ") == "1h30m"
    assert keep_alive_value("-1") == -1 and keep_alive_value(0) == 0
    caps = {"completion", "tools", "thinking"}
    assert think_param("0.30.2", caps, want=True) is True
    assert think_param("0.30.2", caps, want=False) is False
    assert think_param("0.8.0", caps, want=True) is None              # старая Ollama не знает think
    assert think_param("0.30.2", {"completion", "tools"}, True) is None  # модель не умеет размышлять
    assert think_param("0.30.2", None, True) is None                  # Ollama не сказала, что умеет модель
    assert think_param(None, caps, True) is None
    # чем больше контекст и короче ответ, тем больше прошлого разговора видит модель
    assert OllamaSettings(num_ctx=16384).history_chars() > OllamaSettings().history_chars() > OllamaSettings(num_ctx=4096).history_chars() >= 1200


def test_smart_mode_thinks_and_shows_it(ollama_brain, store):
    brain, stream = ollama_brain([thinks("Сначала", " посчитаю") + say("Ответ: 42.")])
    store.set_setting("ollama_mode", "smart")
    evs = list(brain.run(None, "Сколько будет 6×7?", "web"))
    assert texts(evs) == "Ответ: 42."
    assert [e["label"] for e in evs if e["type"] == "tool"] == ["Размышляю"]
    body = stream.calls[0]["body"]
    assert body["think"] is True and body["options"]["num_predict"] == 2048
    assert evs[-1]["brain"] == "ollama"          # пометка «Размышляю» — не повод звать другой мозг


def test_think_is_not_sent_to_old_ollama_or_models_without_it(ollama_brain):
    brain, stream = ollama_brain([say("Привет.")], routes={"/api/version": {"version": "0.6.2"}})
    assert texts(brain.run(None, "Привет", "web")) == "Привет."
    assert "think" not in stream.calls[0]["body"]
    brain, stream = ollama_brain([say("Привет.")], routes={"/api/show": {"capabilities": ["completion", "tools"]}})
    list(brain.run(None, "Привет", "web"))
    assert "think" not in stream.calls[0]["body"]
    brain, stream = ollama_brain([say("Привет.")], routes={"/api/version": urllib.error.URLError("нет")})
    list(brain.run(None, "Привет", "web"))
    assert "think" not in stream.calls[0]["body"]


def test_model_refusing_think_is_asked_again_without_it(ollama_brain):
    brain, stream = ollama_brain([HttpError(400, '{"error":"\\"altron\\" does not support thinking"}'), say("Ок.")])
    evs = list(brain.run(None, "Привет", "web"))
    assert texts(evs) == "Ок." and not [e for e in evs if e["type"] in ("error", "tool")]
    assert stream.calls[0]["body"]["think"] is False and "think" not in stream.calls[1]["body"]


def test_answer_cut_by_num_predict_is_explained(ollama_brain):
    brain, _ = ollama_brain([[{"message": {"content": "Длинный ответ"}, "done": False},
                              {"message": {"content": ""}, "done": True, "done_reason": "length"}]])
    evs = list(brain.run(None, "Расскажи всё", "web"))
    assert texts(evs) == "Длинный ответ"
    assert any("num_predict" in e["label"] for e in evs if e["type"] == "tool")


TAGS = {"models": [{"name": "altron:latest", "size": int(3.1 * GiB)},
                   {"name": "qwen3.5:9b-q4_K_M", "size": int(6.1 * GiB)}]}
RTX_4060 = [hardware.Gpu("NVIDIA GeForce RTX 4060", 8188 * 2**20, 900 * 2**20, 7288 * 2**20)]


def smart_setup(store, monkeypatch, gpus):
    store.set_setting("ollama_mode", "smart")
    store.set_setting("ollama_smart_model", "qwen3.5:9b-q4_K_M")
    monkeypatch.setattr(hardware, "gpus", lambda: gpus)
    monkeypatch.setattr(hardware, "memory", lambda: hardware.Memory(16 * GiB, 9 * GiB))


def test_smart_model_on_rtx_4060_runs_partly_on_cpu(ollama_brain, store, monkeypatch):
    smart_setup(store, monkeypatch, RTX_4060)
    brain, stream = ollama_brain([say("Подробный ответ.")], routes={"/api/tags": TAGS, "/api/ps": {"models": []}})
    evs = list(brain.run(None, "Объясни теорию относительности", "web"))
    assert stream.calls[0]["body"]["model"] == "qwen3.5:9b-q4_K_M"
    labels = [e["label"] for e in evs if e["type"] == "tool"]
    assert labels == ["qwen3.5:9b-q4_K_M: часть модели на процессоре — ответ будет медленнее"]


def test_smart_model_that_does_not_fit_is_skipped(ollama_brain, store, monkeypatch):
    smart_setup(store, monkeypatch, [])
    monkeypatch.setattr(hardware, "memory", lambda: hardware.Memory(16 * GiB, 5 * GiB))
    brain, stream = ollama_brain([say("Отвечаю 4B.")], routes={"/api/tags": TAGS, "/api/ps": {"models": []}})
    evs = list(brain.run(None, "Сложный вопрос", "web"))
    assert stream.calls[0]["body"]["model"] == "altron" and texts(evs) == "Отвечаю 4B."
    assert "не хватает памяти" in [e["label"] for e in evs if e["type"] == "tool"][0]


def test_smart_model_out_of_memory_falls_back_to_main_model(ollama_brain, store, monkeypatch):
    smart_setup(store, monkeypatch, RTX_4060)
    oom = HttpError(500, '{"error":"model requires more system memory (9.1 GiB) than is available (6.2 GiB)"}')
    brain, stream = ollama_brain([oom, say("Отвечает основная.")], routes={"/api/tags": TAGS, "/api/ps": {"models": []}})
    evs = list(brain.run(None, "Сложный вопрос", "web"))
    assert [c["body"]["model"] for c in stream.calls] == ["qwen3.5:9b-q4_K_M", "altron"]
    assert texts(evs) == "Отвечает основная." and not [e for e in evs if e["type"] == "error"]
    assert "qwen3.5:9b-q4_K_M: не хватило памяти — отвечает altron" in [e["label"] for e in evs if e["type"] == "tool"]


def test_out_of_memory_and_old_ollama_are_explained(ollama_brain):
    brain, _ = ollama_brain([HttpError(500, '{"error":"cudaMalloc failed: out of memory"}')])
    err = [e["message"] for e in brain.run(None, "Привет", "web") if e["type"] == "error"][0]
    assert "не хватило памяти" in err and "num_ctx" in err
    brain, _ = ollama_brain([HttpError(412, '{"error":"this model requires a newer version of Ollama"}')])
    err = [e["message"] for e in brain.run(None, "Привет", "web") if e["type"] == "error"][0]
    assert "новая Ollama" in err and "ollama.com/download" in err


@pytest.mark.usefixtures("without_minibrain")
def test_prepare_checks_model_and_loads_it_without_downloading(cfg, store):
    bus = EventBus()
    q = bus.subscribe()
    http = FakeHttp([{"models": [{"name": "altron:latest", "size": 1}]}, {"done": True, "done_reason": "load"},
                     {"models": [{"name": "altron:latest", "size": 100, "size_vram": 100}]}])
    brain = Brain(cfg, store, bus, http=http, stream=FakeStream([]))
    brain.set_ollama("127.0.0.1:11434", "altron")
    store.set_setting("brain", "ollama")
    brain.ollama_prepare()
    assert [c["url"].rsplit("/", 1)[1] for c in http.calls] == ["tags", "generate", "ps"]
    # num_ctx тот же, что в разговоре: иначе Ollama перезагрузит модель на первом вопросе
    assert http.calls[1]["body"] == {"model": "altron", "keep_alive": "10m", "stream": False,
                                     "options": {"num_ctx": 8192}}
    assert brain.ollama_state == {"state": "ready", "message": "altron загружена в память (100% в видеокарте)"}
    assert [q.get_nowait()["state"] for _ in range(3)] == ["checking", "loading", "ready"]

    http.responses.append({"models": [{"name": "qwen3:4b", "size": 1}]})   # модели нет — не качаем сами
    brain.ollama_prepare()
    assert brain.ollama_state["state"] == "missing" and "ollama pull altron" in brain.ollama_state["message"]
    assert http.calls[-1]["url"].endswith("/api/tags")

    store.set_setting("brain", "auto")
    (cfg.config_dir / "gemini.key").write_text(GEMINI_KEY, encoding="utf-8")
    calls = len(http.calls)
    brain.ollama_prepare()                       # отвечает другой мозг — видеопамять не занимаем
    assert len(http.calls) == calls


def test_release_unloads_only_own_models(cfg, store):
    http = FakeHttp([{"models": [{"name": "altron:latest", "size": 5}, {"name": "llava:7b", "size": 5}]},
                     {"done": True, "done_reason": "unload"}])
    brain = Brain(cfg, store, EventBus(), http=http, stream=FakeStream([]))
    brain.set_ollama("127.0.0.1:11434", "altron")
    brain.ollama_release()
    assert [c["body"] for c in http.calls[1:]] == [{"model": "altron:latest", "keep_alive": 0, "stream": False}]


def test_pull_streams_progress_and_checks_name(cfg, store):
    from altron.providers import ollama_pull
    stream = FakeStream([[{"status": "pulling manifest"}, {"status": "downloading", "total": 10, "completed": 5},
                          {"status": "success"}]])
    out = list(ollama_pull(url="127.0.0.1:11434", model="qwen3.5:4b-q4_K_M", stream=stream))
    assert out[-1] == {"status": "success"} and stream.calls[0]["body"] == {"model": "qwen3.5:4b-q4_K_M", "stream": True}
    with pytest.raises(ProviderError):
        list(ollama_pull(url="127.0.0.1:11434", model="qwen; rm -rf /", stream=stream))
    stream = FakeStream([[{"status": "pulling manifest"}, {"error": "pull model manifest: file does not exist"}]])
    with pytest.raises(ProviderError) as e:
        list(ollama_pull(url="127.0.0.1:11434", model="nosuch:1b", stream=stream))
    assert "ollama.com/search" in e.value.message


def test_important_facts_are_always_in_context(ollama_brain, store):
    brain, stream = ollama_brain([say("Хорошо.")])
    fid, _ = store.add_fact("У хозяина аллергия на орехи")
    store.update_fact(fid, important=True)
    store.add_fact("Хозяин любит футбол")
    list(brain.run(None, "Что приготовить на ужин?", "web"))
    sent = stream.calls[0]["body"]["messages"][-1]["content"]
    assert "аллергия на орехи" in sent and "футбол" not in sent


def test_stop_cuts_ollama_answer_and_keeps_partial_text(ollama_brain, store):
    brain, stream = ollama_brain([say("Раз. ", "Два. ", "Три. ", "Четыре.")])
    gen = brain.run(None, "Посчитай", "web")
    evs = []
    for ev in gen:
        evs.append(ev)
        if ev["type"] == "text" and ev["text"] == "Два. ":
            brain.stop(evs[0]["id"])
    assert texts(evs) == "Раз. Два. "
    assert evs[-1] == {"type": "done", "text": "Раз. Два.", "brain": "ollama", "model": "altron"}
    chat = store.get_chat(evs[0]["id"])
    assert chat["display"][-1]["text"] == "Раз. Два." and "Остановлено" in chat["display"][-1]["tools"]
    assert "остановил" in chat["api_messages"][-1]["content"][0]["text"]
    assert not brain._stops                                       # отметка «Стоп» не переходит на следующий ход


# ---------- память своей модели ----------
@pytest.mark.parametrize("text,fact", [
    ("Запомни, что я люблю кофе без сахара", "Хозяин просил запомнить: я люблю кофе без сахара"),
    ("Джарвис, запомни: мою собаку зовут Рекс", "Хозяин просил запомнить: мою собаку зовут Рекс"),
    ("запомни, пожалуйста, что у мамы день рождения 5 мая.", "Хозяин просил запомнить: у мамы день рождения 5 мая"),
    ("запомни это", None),                               # что именно — решает модель по разговору
    ("Запомнил?", None),
    ("Запомни, как меня зовут?", None),
    ("не запоминай это", None),
    ("Запомни мой пароль qwerty123", None),              # секреты не сохраняются никогда
    ("запомни номер 4276 1234 5678 9012", None),
    ("Как меня зовут?", None),
])
def test_remember_request(text, fact):
    assert remember_request(text) == fact


@pytest.mark.usefixtures("without_minibrain")
def test_remember_is_saved_even_if_the_model_does_not_call_the_tool(ollama_brain, store):
    brain, stream = ollama_brain([say("Запомнил!")])     # маленькая модель ответила, но remember не вызвала
    evs = list(brain.run(None, "Запомни, что мою собаку зовут Рекс", "web"))
    assert texts(evs) == "Запомнил!"
    assert [e["label"] for e in evs if e["type"] == "tool"] == ["Запоминаю"]
    assert [f["text"] for f in store.list_facts()] == ["Хозяин просил запомнить: мою собаку зовут Рекс"]
    sent = stream.calls[0]["body"]["messages"][-1]["content"]
    assert "уже сохранено в долгую память: #1" in sent and "Повторно через remember не сохраняй" in sent

    brain2, stream2 = ollama_brain([say("Рекс.")])        # новый разговор: факт находится по словам вопроса
    list(brain2.run(None, "Как зовут мою собаку?", "web"))
    assert "#1: Хозяин просил запомнить: мою собаку зовут Рекс" in stream2.calls[0]["body"]["messages"][-1]["content"]


def test_history_budget_counts_the_real_prompt_and_warns_about_small_window(ollama_brain, store):
    cid = store.create_chat("t")
    store.save_chat(cid, display=[m for i in range(30) for m in (
        {"role": "user", "text": f"вопрос {i} " + "слово " * 40}, {"role": "assistant", "text": f"ответ {i} " + "текст " * 80})])

    def history_sent(num_ctx):
        brain, stream = ollama_brain([say("ок")])
        brain.set_ollama_params(num_ctx=num_ctx)
        store.save_chat(cid, display=store.get_chat(cid)["display"][:60])  # каждый раз та же история
        evs = list(brain.run(cid, "ещё", "web"))
        notices = [e["label"] for e in evs if e["type"] == "tool" and e["name"] == "notice"]
        msgs = stream.calls[0]["body"]["messages"]
        history_sent.tools = [t["function"]["name"] for t in stream.calls[0]["body"]["tools"]]
        return sum(len(m["content"]) for m in msgs[1:-1]), notices, brain

    small, notices, brain = history_sent(4096)
    assert len(notices) == 1 and "num_ctx 4096" in notices[0] and "8192" in notices[0]
    big, notices_big, _ = history_sent(8192)
    assert not notices_big and big > 3 * small
    # подсказка, инструменты (те, что ушли модели) и сообщение вместе с местом под ответ не выходят за окно
    s = brain.ollama_settings()
    sent = [BY_NAME[n] for n in history_sent.tools]
    fixed = providers.fixed_prompt_tokens(SYSTEM_PROMPT + providers.web_note(brain.cfg), "ещё", sent)
    assert fixed > 3000                                   # прежняя оценка 2800 была занижена
    assert providers.estimate_tokens("x" * big) + fixed + s.num_predict <= s.num_ctx
    # о малом окне говорим один раз, а не в каждом ответе
    brain.store.save_chat(cid, display=store.get_chat(cid)["display"][:60])
    stream = FakeStream([say("ок")])
    brain._stream = stream
    evs = list(brain.run(cid, "и ещё", "web"))
    assert not [e for e in evs if e["type"] == "tool" and e["name"] == "notice"]
