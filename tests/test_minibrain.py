"""JARVIS MiniBrain: узнавание русских команд, параметры, режимы, безопасность, API. PyTorch, сеть и ключи не нужны."""
from __future__ import annotations

import datetime as dt
import json
import time

import pytest
from fastapi.testclient import TestClient

from altron import apps, winctl
from altron.brain import Brain
from altron.events import EventBus
from altron.server import create_app
from altron.tools import BY_NAME, ToolContext
from jarvis_brain import intents, slots, when
from jarvis_brain.brain_manager import BrainManager, ManagerError
from jarvis_brain.classifier import Classifier, ModelError
from jarvis_brain.dataset import Dataset, DatasetError, load_control
from jarvis_brain.evaluator import NOT_COMMANDS, evaluate
from jarvis_brain.minibrain import MiniBrain
from jarvis_brain.registry import BASE, Registry
from jarvis_brain.textproc import key

from .conftest import FakeClaude, FakeHttp, FakeStream, message_stream

NOW = dt.datetime(2026, 12, 22, 14, 30)           # вторник


@pytest.fixture(scope="module")
def mini():
    return MiniBrain(Classifier(Registry.__init__.__defaults__[0] / BASE), Dataset().intents)


@pytest.fixture
def desk(monkeypatch, opened_urls):
    """Программы и сайты, открытые на этом «компьютере»: ничего настоящего не запускается."""
    done = opened_urls
    names = ("Telegram", "Discord", "Google Chrome", "Калькулятор", "Spotify")
    monkeypatch.setattr(apps, "installed_apps", lambda refresh=False: [apps.App(n, n, "shortcut") for n in names])
    monkeypatch.setattr(apps, "launch", lambda app, *a, **k: done.append(app.name))
    return done


def ollama(cfg, store, answers=()):
    """Brain с подключённой Ollama; stream.calls — сколько раз её спросили."""
    stream = FakeStream([[{"message": {"content": a}, "done": True, "done_reason": "stop"}] for a in answers])
    http = FakeHttp([], routes={"/api/version": {"version": "0.30.0"}, "/api/show": {"capabilities": ["completion", "tools"]},
                                "/api/tags": {"models": [{"name": "m:1b", "size": 1}]}, "/api/ps": {"models": []}})
    brain = Brain(cfg, store, EventBus(), http=http, stream=stream)
    brain.set_ollama("127.0.0.1:11434", "m:1b")
    return brain, stream


def ask(brain, text, channel="web", chat=None):
    evs = list(brain.run(chat, text, channel))
    return evs, "".join(e["text"] for e in evs if e["type"] == "text")


# ---------- узнавание ----------
def test_factory_model_on_phrases_outside_the_dataset(mini):
    """Контрольный набор не участвует ни в обучении, ни в подборе. Порог теста чуть ниже измеренного (201 из 208)."""
    known = {e.key for e in Dataset().examples()}
    control = load_control()
    assert len(control) >= 200 and not [e.text for e in control if e.key in known]
    r = evaluate(mini.classifier, control)
    assert r["accuracy"] >= 0.93 and r["wrong_actions"] <= 2 and r["commands_done"] / r["commands"] >= 0.85
    assert mini.classifier.meta["metrics"]["control"]["correct"] == r["correct"]      # в model.json — настоящие цифры


@pytest.mark.parametrize("intent, phrases", [
    ("OPEN_BROWSER", ["Джарвис, открой браузер", "запусти браузер", "открой мне браузер пожалуйста", "врубай интернетик"]),
    ("OPEN_APPLICATION", ["открой телеграм", "запусти дискорд", "Джарвис, включи калькулятор"]),
    ("GET_TIME", ["который час", "сколько времени", "скажи время", "Джарвис, сколько сейчас времени?"]),
    ("GET_WEATHER", ["какая погода завтра", "что там за окном", "погода в Казани"]),
    ("GET_SYSTEM_INFO", ["сколько свободной памяти", "сколько ядер у процессора"]),
    ("SEARCH_FILE", ["найди файл договор", "отыщи документ с отчётом"]),
    ("SEARCH_WEB", ["найди в интернете рецепт плова", "загугли курс доллара"]),
    ("PLAY_MUSIC", ["включи музыку", "поставь какую-нибудь песню"]),
    ("SET_REMINDER", ["напомни завтра в 9 позвонить врачу", "поставь таймер на 10 минут"]),
])
def test_different_phrasings_of_one_command(mini, intent, phrases):
    for text in phrases:
        d = mini.decide(text)
        assert d.intent == intent and d.plan is not None, (text, d.public())


@pytest.mark.parametrize("text", ["абырвалг кукушка семнадцать", "почему небо голубое", "удали все файлы на диске", "отформатируй диск", "rm -rf /",
                                  "выключи компьютер", "не открывай браузер", "Джарвис, открой браузер и включи музыку", "", "!!!", "напиши письмо начальнику"])
def test_unknown_and_unsafe_phrases_are_not_executed(mini, text):
    assert mini.decide(text).plan is None


def test_wake_word_and_polite_words_do_not_change_the_answer(mini):
    a, b = mini.decide("открой браузер"), mini.decide("Джарвис, открой браузер!")
    assert a.intent == b.intent and a.confidence == b.confidence and key("Джарвис, открой браузер!") == key("открой браузер")
    assert a.ms < 50                                     # обычно меньше миллисекунды


def test_broken_model_is_a_clear_error(tmp_path):
    with pytest.raises(ModelError):
        Classifier(tmp_path)
    (tmp_path / "model.json").write_text("{", encoding="utf-8")
    with pytest.raises(ModelError):
        Classifier(tmp_path)


# ---------- параметры из фразы ----------
@pytest.mark.parametrize("text, due, repeat, rest", [
    ("напомни через полчаса позвонить маме", "2026-12-22T15:00", "none", "позвонить маме"),
    ("напомни завтра в 9 утра позвонить врачу", "2026-12-23T09:00", "none", "позвонить врачу"),
    ("поставь будильник на 7", "2026-12-23T07:00", "none", ""),
    ("напомни в пятницу в 18:30 забрать заказ", "2026-12-25T18:30", "none", "забрать заказ"),
    ("напоминай каждый день в 10 пить воду", "2026-12-23T10:00", "daily", "пить воду"),
])
def test_russian_time(text, due, repeat, rest):
    w = when.parse(text, NOW)
    assert (w.due.isoformat(timespec="minutes"), w.repeat, slots.reminder(w.rest).lower()) == (due, repeat, rest)


@pytest.mark.parametrize("text", ["напомни позвонить маме", "напоминай каждый час размяться"])
def test_time_that_cannot_be_set_is_not_guessed(text):
    with pytest.raises(when.WhenError):
        when.parse(text, NOW)


def test_two_requests_in_one_phrase():
    assert not slots.compound("Джарвис, открой браузер") and slots.compound("открой ютуб и найди котов")
    assert slots.joined("открой ютуб и найди котов", "SEARCH_WEB") and not slots.joined("открой браузер и включи музыку", "PLAY_MUSIC")
    assert not slots.joined("открой ютуб и найди котов, потом закрой браузер", "SEARCH_WEB")


# ---------- безопасность ----------
def test_minibrain_can_only_use_listed_safe_tools(cfg, store, desk):
    assert intents.ALLOWED <= set(BY_NAME) and set(intents.CUSTOM) <= intents.ALLOWED
    assert not intents.ALLOWED & {"write_file", "click_control", "forget", "edit_document", "look_at_screen", "delete_document"}
    assert set(intents.HANDLERS) | NOT_COMMANDS == set(Dataset().intents)             # у каждого намерения есть действие

    def evil(env):
        yield intents.Call("write_file", {"path": "x.bat", "text": "format c:"})
        return "готово"
    mgr = BrainManager(cfg, store)
    d = mgr.decide("который час")
    bad = type(d)(**{**d.__dict__, "plan": evil})
    with pytest.raises(intents.Handoff):
        list(mgr.execute(bad, mgr.env("", voice=False, local=True, strict=False, web_answers=False, apps=list), ToolContext(cfg=cfg, store=store)))
    assert not list(cfg.workspace.glob("x.bat"))


@pytest.mark.parametrize("action", [
    {"tool": "write_file", "args": {"path": "a.bat", "text": "x"}}, {"tool": "click_control", "args": {}}, {"tool": "os.system", "args": {}},
    {"tool": "open_url", "args": {"url": "file:///C:/Windows"}}, {"tool": "open_url", "args": {"url": "javascript:alert(1)"}},
    {"tool": "open_url", "args": {"url": "https://a.b", "cmd": "calc"}}, {"tool": "task", "args": {"action": "delete", "id": 1}}, {}, "calc"])
def test_own_command_cannot_run_anything_else(tmp_path, action):
    ds = Dataset(user=tmp_path / "dataset.json")
    with pytest.raises(DatasetError):
        ds.add_intent("MY_COMMAND", "Моя", action)
    assert "MY_COMMAND" not in ds.intents


def test_hand_edited_dataset_does_not_bypass_the_check(cfg, store):
    """Действие, вписанное в файл в обход проверки, не выполняется и при запуске."""
    plan = intents.custom_plan({"tool": "open_file", "args": {"path": "../../secret", "evil": 1}}, "Моя")
    with pytest.raises((intents.Handoff, DatasetError)):
        next(plan(intents.Env(text="", now=NOW)))


class Windows:
    def __init__(self):
        self.done = []

    def windows(self):
        return [winctl.Window(101, "Документ — Блокнот", "notepad.exe", active=True), winctl.Window(202, "Чат", "Telegram.exe")]

    def act(self, hwnd, action):
        self.done.append((hwnd, action))


@pytest.mark.parametrize("ok", [True, False])
def test_closing_a_window_asks_first(cfg, store, ok):
    mgr, win, asked = BrainManager(cfg, store), Windows(), []

    def confirm(text, *a, **k):
        asked.append(text)
        return ok, "" if ok else "хозяин не разрешил"
    ctx = ToolContext(cfg=cfg, store=store, windows=lambda: win, confirm=confirm)
    d = mgr.decide("закрой блокнот")
    steps = mgr.execute(d, mgr.env(d.text, voice=False, local=True, strict=False, web_answers=False, apps=list), ctx)
    while True:
        try:
            next(steps)
        except StopIteration as e:
            answer = e.value
            break
    assert len(asked) == 1 and win.done == ([(101, "close")] if ok else [])
    assert answer == ("Закрываю «Документ — Блокнот»." if ok else "Не закрываю «Документ — Блокнот».")


# ---------- режимы внутри Джарвиса ----------
def test_known_command_works_without_any_big_model(cfg, store, desk):
    brain = Brain(cfg, store, EventBus())                # ни ключей, ни Ollama
    assert brain.minibrain.mode() == "hybrid" and brain.candidates()[0] == []
    evs, text = ask(brain, "Джарвис, открой браузер", "voice")
    assert text == "Открываю браузер." and desk == ["https://www.google.com"]
    assert [e["type"] for e in evs] == ["chat", "tool", "text", "done"] and evs[-1]["brain"] == "minibrain" and evs[-1]["intent"] == "OPEN_BROWSER"
    _, text = ask(brain, "открой дискорд")
    assert text == "Открываю Discord." and desk[-1] == "Discord"
    evs, _ = ask(brain, "почему небо голубое")           # вопрос без большой модели — прежняя понятная ошибка
    assert [e for e in evs if e["type"] == "error"]


def test_hybrid_passes_the_rest_to_ollama(cfg, store, desk):
    brain, stream = ollama(cfg, store, ["Из-за рассеяния света.", "Уточни, что сделать."])
    _, text = ask(brain, "который час")
    assert text.startswith("Сейчас ") and not stream.calls                              # известная команда — без Ollama
    evs, text = ask(brain, "почему небо голубое")
    assert text == "Из-за рассеяния света." and evs[-1]["brain"] == "ollama" and len(stream.calls) == 1
    evs, text = ask(brain, "абырвалг кукушка семнадцать")                               # непонятное — тоже ей
    assert evs[-1]["brain"] == "ollama" and len(stream.calls) == 2
    assert [j["outcome"] for j in brain.minibrain.journal] == ["handoff", "handoff", "done"]


def test_modes_switch_without_restart(cfg, store, desk):
    brain, stream = ollama(cfg, store, ["Отвечает Ollama."])
    brain.minibrain.set_mode("minibrain")
    evs, text = ask(brain, "почему небо голубое")
    assert "MiniBrain Only" in text and evs[-1]["brain"] == "minibrain" and not stream.calls and brain.active_brain() == "minibrain"
    assert ask(brain, "не открывай браузер")[1] == "Хорошо, ничего не делаю." and not desk
    brain.minibrain.set_mode("ollama")
    assert ask(brain, "который час")[1] == "Отвечает Ollama." and len(stream.calls) == 1
    brain.minibrain.set_mode("hybrid")
    assert ask(brain, "который час")[1].startswith("Сейчас ") and len(stream.calls) == 1
    with pytest.raises(ManagerError):
        brain.minibrain.set_mode("выполни всё")


def test_hybrid_prefers_ollama_only_when_the_brain_is_not_chosen(cfg, store):
    brain, _ = ollama(cfg, store)
    (cfg.config_dir / "gemini.key").write_text("AIzaSy" + "g" * 33, encoding="utf-8")
    store.set_setting("brain", "auto")
    assert brain.candidates()[0][0] == "ollama"
    store.set_setting("brain", "gemini")
    assert brain.candidates()[0][0] == "gemini"
    brain.minibrain.set_mode("ollama")
    assert brain.candidates()[0][0] == "ollama"
    brain.minibrain.set_mode("minibrain")
    assert brain.candidates()[0] == []


def test_big_model_sees_what_minibrain_did(cfg, store, desk):
    """Команда попадает в общую историю в обычном виде: Claude продолжает тот же разговор."""
    store.set_setting("brain", "claude")
    fake = FakeClaude([message_stream([{"type": "text", "text": "Ты просил открыть браузер."}], "end_turn")])
    brain = Brain(cfg, store, EventBus(), client=fake.client)
    evs, _ = ask(brain, "открой браузер")
    _, text = ask(brain, "О чём я тебя только что просил, расскажи подробно", chat=evs[0]["id"])
    assert text == "Ты просил открыть браузер."
    roles = [m["role"] for m in fake.requests[0]["messages"]]
    assert roles == ["user", "assistant", "user"] and "Открываю браузер." in json.dumps(fake.requests[0]["messages"], ensure_ascii=False)
    shown = store.get_chat(evs[0]["id"])["display"]
    assert [m.get("brain") for m in shown] == [None, "minibrain", None, "claude"]


def test_short_answer_to_a_question_is_not_a_command(cfg, store, desk):
    brain, stream = ollama(cfg, store, ["Открыть браузер или музыку?", "Понял."])
    evs, _ = ask(brain, "Объясни подробно, что ты предлагаешь сделать дальше")
    threshold = brain.minibrain.decide("включи музыку").threshold
    assert brain.minibrain.decide("включи музыку", answering=True).threshold > threshold
    assert stream.calls


def test_reminder_task_and_memory_use_the_usual_storage(cfg, store, desk):
    brain = Brain(cfg, store, EventBus())
    assert "позвонить врачу" in ask(brain, "напомни завтра в 9 позвонить врачу")[1]
    assert [r["text"] for r in store.list_reminders()] == ["Позвонить врачу"]
    ask(brain, "запомни что я люблю зелёный чай")
    assert any("зелёный чай" in f["text"] for f in store.all_facts())
    text = ask(brain, "запомни мой пароль qwerty123")[1]             # секреты не сохраняются и здесь
    assert "qwerty123" not in json.dumps(store.all_facts(), ensure_ascii=False) and "Запомнил" not in text


def test_stop_before_the_answer(cfg, store, desk, monkeypatch):
    brain = Brain(cfg, store, EventBus())
    gen = brain.run(None, "сколько свободной памяти", "web")
    cid = next(gen)["id"]
    assert next(gen)["type"] == "tool"
    brain.stop(cid)
    rest = list(gen)
    assert rest[-1]["text"] == "" and not [e for e in rest if e["type"] == "text"]


def test_interrupted_command_is_marked_in_claude_history(cfg, store, desk, monkeypatch):
    """После «Стоп» и после сбоя Claude должен видеть, чем кончилась команда, а роли в истории — чередоваться."""
    brain, _ = ollama(cfg, store)
    brain.minibrain.set_mode("minibrain")
    monkeypatch.setattr(brain, "_stopped", lambda cid: True)
    evs, answer = ask(brain, "открой браузер")
    cid = evs[0]["id"]
    assert answer == "" and any(e.get("name") == "stopped" for e in evs)
    monkeypatch.undo()

    def broken(*a, **k):
        raise RuntimeError("поломка")
        yield
    monkeypatch.setattr(brain.minibrain, "execute", broken)
    evs, _ = ask(brain, "открой браузер", chat=cid)
    assert any(e["type"] == "error" for e in evs)
    history = store.get_chat(cid)["api_messages"]
    assert [m["role"] for m in history] == ["user", "assistant"] * 2
    assert "остановил" in history[1]["content"][0]["text"] and "оборвался" in history[3]["content"][0]["text"]


def test_command_does_not_make_claude_forget_the_talk(cfg, store, desk):
    """Истории Claude ещё нет (её сбросили или разговор старый), а первой выполнилась команда: начало разговора остаётся."""
    cid = store.create_chat()
    store.save_chat(cid, summary="Хозяин собирается в Казань.", summary_upto=2, display=[
        {"role": "user", "text": "давняя реплика"}, {"role": "assistant", "text": "давний ответ"},
        {"role": "user", "text": "Моего кота зовут Барсик"}, {"role": "assistant", "text": "Красивое имя."}])
    brain, _ = ollama(cfg, store)
    ask(brain, "который час", chat=cid)
    history = store.get_chat(cid)["api_messages"]
    seen = json.dumps(history, ensure_ascii=False)
    assert "Казань" in seen and "Барсик" in seen and "давняя реплика" not in seen
    assert [m["role"] for m in history] == ["user", "assistant"] * 2


def test_done_command_is_saved_even_if_the_window_closes(cfg, store, desk):
    brain, _ = ollama(cfg, store)
    steps = brain.run(None, "напомни завтра в 9 позвонить врачу", "web")
    cid = next(steps)["id"]
    for ev in steps:
        if ev["type"] == "text":
            break
    steps.close()
    assert store.list_reminders()
    assert "врачу" in store.get_chat(cid)["display"][-1]["text"]


def test_tired_ollama_gives_way_in_hybrid(cfg, store, desk):
    """В Hybrid первой отвечает Ollama, но после сбоя она, как и любой мозг, пока спрашивается последней."""
    (cfg.home / "config").mkdir(exist_ok=True)
    (cfg.home / "config" / "gemini.key").write_text("AIza" + "x" * 35, encoding="utf-8")
    brain, _ = ollama(cfg, store)
    assert brain._order()[0][0] == "ollama"
    brain._resting["ollama"] = (time.monotonic() + 60, "нет связи")
    order, note = brain._order()
    assert order[0] == "gemini" and order[-1] == "ollama" and "Ollama" in note
    brain.wake("ollama")
    assert brain._order()[0][0] == "ollama"


def test_missing_model_or_numpy_does_not_break_jarvis(cfg, store, tmp_path):
    brain, stream = ollama(cfg, store, ["Обычный ответ."])
    brain.minibrain.registry = Registry(tmp_path / "none", builtin=tmp_path / "empty")
    assert ask(brain, "который час")[1] == "Обычный ответ."
    brain.minibrain.set_mode("minibrain")
    evs, _ = ask(brain, "который час")
    assert "JARVIS MiniBrain не работает" in [e for e in evs if e["type"] == "error"][0]["message"]
    assert brain.minibrain.status()["ready"] is False


# ---------- датасет ----------
def test_dataset_splits_and_editing(tmp_path):
    base = Dataset()
    parts = {s: {e.key for e in base.examples(s)} for s in ("train", "validation", "test")}
    assert len(base.intents) == 18 and all(len(p) > 500 for p in parts.values())
    assert not (parts["train"] & parts["test"] or parts["train"] & parts["validation"] or parts["test"] & parts["validation"])
    assert all(i[s] for i in base.stats() for s in parts)                              # каждое намерение есть в каждой выборке

    path = tmp_path / "dataset.json"
    ds = Dataset(user=path)
    before = ds.digest()
    r = ds.add("OPEN_BROWSER", ["распахни окошко в сеть", "Джарвис, распахни окошко в сеть!", "открой браузер"])
    assert len(r["added"]) == 1 and r["skipped"] == ["открой браузер"] and ds.digest() != before
    ds.edit("распахни окошко в сеть", "распахни окно в сеть")
    assert ds.remove(["открой браузер"]) == 1
    again = Dataset(user=path)                                                         # файл — обычный JSON, базовый не тронут
    texts = {e.text for e in again.examples() if e.intent == "OPEN_BROWSER"}
    assert "распахни окно в сеть" in texts and "открой браузер" not in texts and "распахни" in path.read_text(encoding="utf-8")
    assert "открой браузер" in {e.text for e in Dataset().examples()}


# ---------- API ----------
@pytest.fixture
def client(cfg, store):
    bus = EventBus()
    return TestClient(create_app(cfg, store, Brain(cfg, store, bus), bus), base_url="http://127.0.0.1:7777")


def test_api_mode_check_and_dataset(client, desk):
    st = client.get("/api/minibrain").json()
    assert st["ready"] and st["mode"] == "hybrid" and st["version"] == "base" and st["labels"] == 18 and not st["stale"]
    assert client.post("/api/minibrain/mode", json={"mode": "minibrain"}).json()["mode"] == "minibrain"
    assert client.get("/api/status").json()["active"] == "minibrain"
    assert client.post("/api/minibrain/mode", json={"mode": "shell"}).status_code == 400

    r = client.post("/api/minibrain/check", json={"text": "зайди на ютуб"}).json()
    assert r["intent"] == "OPEN_WEBSITE" and r["step"] == {"tool": "open_url", "args": {"url": "https://www.youtube.com"}} and not desk

    action = {"tool": "open_url", "args": {"url": "https://example.com/chat"}}
    body = {"name": "open_team_chat", "title": "Открыть чат команды", "action": action, "texts": ["чат команды", "открой чат команды"]}
    assert client.post("/api/minibrain/intents", json=body).status_code == 400           # мало вариантов
    body["texts"].append("зайди в чат команды")
    r = client.post("/api/minibrain/intents", json=body).json()
    assert r["intent"] == "OPEN_TEAM_CHAT" and len(r["added"]) == 3
    assert client.post("/api/minibrain/intents", json={**body, "name": "BAD", "action": {"tool": "write_file", "args": {}}}).status_code == 400
    ds = client.get("/api/minibrain/dataset").json()
    assert ds["intents"][-1]["intent"] == "OPEN_TEAM_CHAT" and {a["tool"] for a in ds["actions"]} == set(intents.CUSTOM)
    assert client.get("/api/minibrain/examples", params={"q": "чат команды"}).json()["total"] == 3
    assert client.get("/api/minibrain").json()["stale"]                                  # пора обучать
    assert client.delete("/api/minibrain/intents/OPEN_TEAM_CHAT").json()["removed"] == 3
    assert client.delete("/api/minibrain/intents/OPEN_BROWSER").status_code == 400


def test_api_evaluation_shows_real_errors(client):
    r = client.get("/api/minibrain/evaluation").json()
    assert r["test"]["n"] > 800 and r["test"]["correct"] + len(r["test"]["errors"]) == r["test"]["n"]
    assert client.get("/api/minibrain/evaluation", params={"version": "../../etc"}).status_code == 400
    assert client.post("/api/minibrain/versions/rollback").status_code == 400            # откатываться некуда
    assert client.delete("/api/minibrain/versions/base").status_code == 400


def test_api_chat_runs_a_voice_command(client, desk):
    r = client.post("/api/chat", json={"text": "Джарвис, открой браузер", "voice": True})
    evs = [json.loads(x[6:]) for x in r.text.splitlines() if x.startswith("data: ")]
    assert evs[-1]["brain"] == "minibrain" and desk == ["https://www.google.com"]
    assert client.get("/api/minibrain/journal").json()[0]["outcome"] == "done"
