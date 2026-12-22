"""JARVIS Training System: настоящее обучение на PyTorch — сохранение, переобучение, откат, командная строка.

Обучение здесь короткое (маленький датасет или несколько проходов), поэтому тесты проверяют работу системы, а не
рекорд точности. Без PyTorch эти тесты пропускаются: Джарвису он нужен только для обучения."""
from __future__ import annotations

import json

import numpy as np
import pytest

pytest.importorskip("torch")

from altron.brain import Brain  # noqa: E402
from altron.events import EventBus  # noqa: E402
from jarvis_brain.classifier import Classifier  # noqa: E402
from jarvis_brain.dataset import Dataset  # noqa: E402
from jarvis_brain.registry import BASE, Registry  # noqa: E402
from jarvis_brain.trainer import Options, TrainingError, train_base, train_version  # noqa: E402
from training import evaluate as evaluate_cli  # noqa: E402
from training import train as train_cli  # noqa: E402

KEEP = ("OPEN_BROWSER", "GET_TIME", "GET_WEATHER", "GENERAL_QUESTION", "UNKNOWN_INTENT")


@pytest.fixture(scope="module")
def small(tmp_path_factory):
    """Маленький датасет (5 намерений по 150 фраз) и обученная на нём «заводская» модель."""
    root = tmp_path_factory.mktemp("mini")
    full = json.loads((train_cli.ROOT / "training" / "dataset.json").read_text(encoding="utf-8"))
    examples = Dataset().examples()
    full["intents"] = {k: v for k, v in full["intents"].items() if k in KEEP}
    for name in KEEP:
        full["intents"][name]["examples"] = [e.text for e in examples if e.intent == name][:150]
    base = root / "dataset.json"
    base.write_text(json.dumps(full, ensure_ascii=False), encoding="utf-8")
    events: list[dict] = []
    reg = Registry(root / "home", builtin=root / "models")
    meta = train_base(Dataset(base), reg, Options(device="cpu", epochs=12), events.append)
    return base, reg, meta, events


def test_first_training_learns_and_saves(small):
    base, reg, meta, events = small
    epochs = [e for e in events if e["type"] == "epoch"]
    assert epochs[-1]["loss"] < epochs[0]["loss"] / 2                         # сеть действительно учится
    assert meta["metrics"]["test"]["accuracy"] > 0.6                          # случайный выбор дал бы 0.2
    clf = Classifier(reg.path(BASE))                                          # сохранено и читается заново
    assert set(clf.labels) == set(KEEP)
    assert clf.predict("открой браузер").intent == "OPEN_BROWSER"
    assert not list(reg.path(BASE).glob("*.pkl")) and not list(reg.path(BASE).glob("*.pt"))    # без pickle


def test_numpy_and_torch_give_the_same_answer(small):
    """Джарвис работает на numpy, учится и может работать на PyTorch (CUDA) — ответы должны совпадать."""
    from jarvis_brain.classifier import TorchNet  # noqa: PLC0415
    from jarvis_brain.textproc import featurize  # noqa: PLC0415

    _, reg, _, _ = small
    clf = Classifier(reg.path(BASE))
    with np.load(reg.path(BASE) / "weights.npz") as z:
        net = TorchNet(clf.meta["arch"], {k: z[k].astype(np.float32) for k in z.files}, len(clf.labels), "cpu")
    for text in ("открой браузер", "какая погода завтра в москве", "почему трава зелёная"):
        feats = featurize(text, clf.meta["arch"]["buckets"])
        assert np.allclose(net.logits(feats), clf.net.logits(feats), atol=1e-3)


def test_retraining_after_new_examples_versions_and_rollback(small, tmp_path):
    base, reg0, _, _ = small
    ds, reg = Dataset(base, user=tmp_path / "dataset.json"), Registry(tmp_path, builtin=reg0.builtin)
    old = Classifier(reg.path(reg.active()))
    ds.add_intent("OPEN_TEAM_BOARD", "Открыть доску", {"tool": "open_url", "args": {"url": "https://example.com"}})
    r = ds.add("OPEN_TEAM_BOARD", ["открой доску команды", "покажи доску задач", "зайди на доску команды", "командная доска", "нужна доска задач",
                                   "открой нашу доску", "выведи доску команды", "глянем доску задач", "перейди к доске", "давай доску команды"])
    assert len(r["added"]) == 10 and "OPEN_TEAM_BOARD" not in old.labels
    out = train_version(ds, reg, Options(device="cpu", epochs=30))
    assert out["version"] == "v0001" and out["previous"] == BASE
    assert Classifier(reg.path("v0001")).predict("джарвис, покажи нашу доску команды").intent == "OPEN_TEAM_BOARD"

    weak = train_version(ds, reg, Options(device="cpu", epochs=1))           # почти не обученная версия хуже
    assert weak["worse"] and not weak["activated"] and reg.active() == ("v0001" if out["activated"] else BASE)
    reg.activate("v0001")
    reg.activate("v0002")
    assert reg.rollback() == "v0001" and reg.active() == "v0001"
    assert [v["id"] for v in reg.versions()] == ["v0002", "v0001", BASE]


def test_impossible_training_is_explained(small, tmp_path):
    import torch  # noqa: PLC0415

    base, reg0, _, _ = small
    if not torch.cuda.is_available():
        with pytest.raises(TrainingError, match="CUDA"):
            train_version(Dataset(base), Registry(tmp_path, builtin=reg0.builtin), Options(device="cuda"))
    assert not list(tmp_path.glob(".training-*"))                             # недоделанного не остаётся


def test_background_training_teaches_jarvis_a_new_command(cfg, store, opened_urls):
    """Полный путь: своя команда в окне → обучение отдельным процессом → Джарвис выполняет её без перезапуска → откат."""
    bus = EventBus()
    q = bus.subscribe()
    brain = Brain(cfg, store, bus)
    mini = brain.minibrain
    mini.set_mode("minibrain")
    text = "джарвис, глянь доску команды"
    assert "доск" not in "".join(e["text"] for e in brain.run(None, text, "web") if e["type"] == "text").lower() and not opened_urls

    mini.dataset.add_intent("OPEN_TEAM_BOARD", "Открыть доску команды", {"tool": "open_url", "args": {"url": "https://example.com/board"}})
    mini.dataset.add("OPEN_TEAM_BOARD", ["открой доску команды", "покажи доску команды", "зайди на доску команды", "командная доска", "нужна доска команды",
                                         "открой командную доску", "выведи доску нашей команды", "глянем доску команды", "перейди к доске команды",
                                         "давай доску команды", "глянь командную доску", "доску команды открой"])
    mini.train(epochs=8, device="cpu")
    with pytest.raises(Exception, match="уже идёт"):
        mini.train()
    job = mini.wait(180)
    assert job["state"] == "done", job
    assert any(e.get("what") == "training" for e in [q.get_nowait() for _ in range(q.qsize())])
    mini.activate(job["result"]["version"])
    answer = "".join(e["text"] for e in brain.run(None, text, "web") if e["type"] == "text")
    assert opened_urls == ["https://example.com/board"], (answer, mini.decide(text).public())
    assert mini.decide("открой браузер").intent == "OPEN_BROWSER"             # прежние команды не забыты
    mini.rollback()
    assert mini.registry.active() == BASE and mini.decide(text).intent != "OPEN_TEAM_BOARD"


def test_command_line(tmp_path, capsys):
    data = str(tmp_path)
    assert train_cli.main(["--data", data, "--add", "OPEN_BROWSER", "распахни окошко в сеть", "--no-train"]) == 0
    assert "добавлено 1" in capsys.readouterr().out
    assert train_cli.main(["--data", data, "--add", "NO_SUCH", "x", "--no-train"]) == 1
    assert evaluate_cli.main(["--data", data, "--phrase", "Джарвис, открой браузер"]) == 0
    assert "OPEN_BROWSER" in capsys.readouterr().out
    assert evaluate_cli.main(["--data", data, "--errors", "3"]) == 0
    assert "Контрольный набор" in capsys.readouterr().out
    assert evaluate_cli.main(["--data", data, "--rollback"]) == 1             # откатываться некуда
