"""Управление JARVIS MiniBrain: режим работы, действующая версия модели, обучение в фоне, журнал решений.

Режим меняется сразу, без перезапуска. Версию модели менеджер сверяет при каждой фразе, поэтому новая модель
(обученная в окне или командой training/train.py) тоже начинает работать без перезапуска.

Обучение идёт отдельным процессом: PyTorch не занимает память Джарвиса, а окно не подтормаживает.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import subprocess
import sys
import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Any, Generator

from altron.storage import now_local

from . import intents, slots
from .dataset import CONTROL_SET, ROOT, Dataset, load_control
from .registry import ModelError, Registry

if TYPE_CHECKING:                          # minibrain тянет numpy: без него Джарвис запускается и работает как раньше
    from .minibrain import Decision, MiniBrain

log = logging.getLogger("altron")
MODES = {"minibrain": "MiniBrain Only", "hybrid": "Hybrid Mode", "ollama": "Ollama Mode"}
OFF = "off"                               # только для config.yaml: Джарвис работает, как до MiniBrain
READ_ONLY = {"list_windows", "documents", "get_weather", "system_info", "list_reminders"}   # ничего не меняют
ANSWER_THRESHOLD = 0.95                  # большая модель о чём-то спросила: короткий ответ ей — не команда
MIN_THRESHOLD, MAX_THRESHOLD = 0.4, 0.99
TRAIN = ROOT / "training" / "train.py"
INSTALL_HINT = "pip install -r requirements-training.txt"


class ManagerError(RuntimeError):
    """Понятная человеку причина, почему не получилось."""


class BrainManager:
    def __init__(self, cfg: Any, store: Any, bus: Any = None):
        self.cfg, self.store, self.bus = cfg, store, bus
        self.home = cfg.data_dir / "minibrain"
        self.registry = Registry(self.home)
        self._lock = threading.RLock()
        self._dataset: Dataset | None = None
        self._loaded: tuple[tuple, MiniBrain] | None = None
        self._error = ""
        self.journal: deque[dict] = deque(maxlen=50)      # последние фразы; только в памяти, на диск не пишутся
        self.job: dict[str, Any] = {"state": "idle"}
        self._process: subprocess.Popen | None = None
        self._reports: dict[tuple, dict] = {}

    # ---------- настройки ----------
    def option(self, name: str, default: Any = "") -> Any:
        """Значение из окна (база), а если его там не меняли — из раздела minibrain в config.yaml."""
        saved = self.store.get_setting(f"minibrain_{name}", "")
        return saved if saved != "" else self.cfg.get(f"minibrain.{name}", default)

    def mode(self) -> str:
        m = self.option("mode", "hybrid")
        if m is False:                       # в YAML слово off — это «ложь»
            return OFF
        return str(m).lower() if str(m).lower() in (*MODES, OFF) else "hybrid"

    def set_mode(self, mode: str) -> str:
        if mode not in MODES:
            raise ManagerError("режим: " + ", ".join(MODES))
        self.store.set_setting("minibrain_mode", mode)
        self.publish("mode", mode=mode, title=MODES[mode])
        return mode

    def active(self) -> bool:
        """Смотрит ли MiniBrain на фразы в этом режиме."""
        return self.mode() in ("minibrain", "hybrid")

    def threshold(self) -> float | None:
        """Порог, выбранный человеком. None — порог модели, найденный при обучении."""
        raw = self.option("threshold", None)
        try:
            t = float(raw)
        except (TypeError, ValueError):
            return None
        return t if MIN_THRESHOLD <= t <= MAX_THRESHOLD else None

    def set_threshold(self, value: float | None) -> None:
        if value is not None and not MIN_THRESHOLD <= value <= MAX_THRESHOLD:
            raise ManagerError(f"порог уверенности — от {MIN_THRESHOLD:.0%} до {MAX_THRESHOLD:.0%}")
        self.store.set_setting("minibrain_threshold", "" if value is None else str(value))

    def publish(self, what: str, **data: Any) -> None:
        if self.bus is not None:
            self.bus.publish({"type": "minibrain", "what": what, **data})

    # ---------- модель ----------
    @property
    def dataset(self) -> Dataset:
        with self._lock:
            if self._dataset is None:
                self._dataset = Dataset(user=self.home / "dataset.json")
            return self._dataset

    def brain(self) -> MiniBrain:
        """Действующая модель; читается с диска, только когда версия сменилась. ManagerError — модели нет."""
        with self._lock:
            vid = self.registry.active()
            path = self.registry.path(vid)
            try:
                key = (vid, (path / "model.json").stat().st_mtime_ns, str(self.cfg.get("minibrain.device", "auto")))
            except OSError:
                self._error = "файлы модели не найдены (models/base)"
                raise ManagerError(self._error) from None
            if self._loaded and self._loaded[0] == key:
                mini = self._loaded[1]
                mini.catalog = self.dataset.intents
                return mini
            try:
                from .classifier import Classifier  # noqa: PLC0415 — numpy нужен только здесь
                from .minibrain import MiniBrain  # noqa: PLC0415
            except ImportError as e:
                self._error = f"не установлен пакет numpy: pip install -r requirements.txt ({e})"
                raise ManagerError(self._error) from None
            try:
                clf = Classifier(path, device=self._device(key[2]))
            except (ModelError, RuntimeError) as e:
                self._error = str(e)
                raise ManagerError(self._error) from None
            mini = MiniBrain(clf, self.dataset.intents)
            self._loaded, self._error = (key, mini), ""
            return mini

    def _device(self, want: str) -> str:
        """auto и cpu — процессор: ответ и так занимает доли миллисекунды, а видеопамять остаётся Ollama."""
        if want != "cuda":
            return "cpu"
        try:
            import torch  # noqa: PLC0415
            if torch.cuda.is_available():
                return "cuda"
        except ImportError:
            pass
        log.warning("MiniBrain: CUDA недоступна (нет PyTorch с CUDA) — работаю на процессоре")
        return "cpu"

    def warmup(self) -> None:
        """При запуске: прочитать модель и список программ заранее, чтобы первая команда выполнилась сразу."""
        if not self.active():
            return
        try:
            self.brain().decide("открой браузер")
        except ManagerError as e:
            log.warning("MiniBrain: %s", e)
            return
        if self.cfg.get("allow_open_apps", True):
            from altron import apps  # noqa: PLC0415
            apps.installed_apps()

    def decide(self, text: str, answering: bool = False) -> Decision:
        limit = self.threshold()
        mini = self.brain()
        if answering:
            limit = max(limit or mini.classifier.threshold, ANSWER_THRESHOLD)
        return mini.decide(text, limit)

    # ---------- выполнение ----------
    def env(self, text: str, *, voice: bool, local: bool, strict: bool, web_answers: bool, apps: Any) -> intents.Env:
        return intents.Env(text=text, now=now_local(), voice=voice, strict=strict, local=local, web_answers=web_answers, apps=apps,
                           config={k: self.option(k) for k in ("home_page", "search_url", "music")})

    def execute(self, decision: Decision, env: intents.Env, tctx: Any) -> Generator[dict, None, str]:
        """Выполнить решение инструментами Джарвиса. Отдаёт события для окна, возвращает ответ.
        intents.Handoff — сам не справился и ничего ещё не сделал."""
        from altron.tools import BY_NAME, run_tool  # noqa: PLC0415 — tools большой, при обучении не нужен

        assert decision.plan is not None
        plan = decision.plan(env)
        result: tuple[str, bool] | None = None
        acted = False
        for _ in range(intents.MAX_CALLS + 1):
            try:
                call = next(plan) if result is None else plan.send(result)
            except StopIteration as e:
                return e.value or ""
            except intents.Handoff as h:
                if acted:                                # уже что-то сделал — вторая модель повторила бы то же самое
                    return h.say
                raise
            if call.tool not in intents.ALLOWED or call.tool not in BY_NAME:
                raise intents.Handoff(f"инструмент {call.tool} недоступен MiniBrain", "Эту команду я выполнить не могу.")
            yield {"type": "tool", "name": call.tool, "label": BY_NAME[call.tool].label}
            result = run_tool(tctx, call.tool, dict(call.args))
            acted = acted or (not result[1] and call.tool not in READ_ONLY)
        raise RuntimeError(f"{decision.intent}: слишком много шагов")

    def preview(self, text: str, apps: Any = list) -> dict[str, Any]:
        """Проверка фразы без выполнения: намерение и первый шаг, который был бы сделан."""
        d = self.decide(text)
        out = d.public()
        if d.plan is None:
            return out
        env = self.env(text, voice=False, local=True, strict=False, web_answers=False, apps=apps)
        try:
            call = next(d.plan(env))
            out["step"] = {"tool": call.tool, "args": call.args}
        except StopIteration as e:
            out["step"] = {"say": e.value}
        except intents.Handoff as h:
            out["step"] = {"handoff": h.reason, "say": h.say}
        return out

    def note(self, d: Decision, outcome: str, detail: str = "") -> None:
        """Запись в журнал решений: done — выполнил сам, handoff — передал большой модели, unknown — не понял."""
        self.journal.appendleft({"at": now_local().isoformat(timespec="seconds"), "text": d.text, "intent": d.intent,
                                 "title": d.title, "confidence": round(d.confidence, 4), "outcome": outcome,
                                 "detail": detail or d.reason, "ms": round(d.ms, 2)})
        self.publish("journal")

    def fallback(self, d: Decision) -> str:
        """Ответ в MiniBrain Only, когда команда не выполнена."""
        if d.reason == "в просьбе отрицание" or slots.negated(d.text):
            return "Хорошо, ничего не делаю."
        if d.reason == "в фразе несколько просьб":
            return "Здесь несколько просьб сразу. В режиме MiniBrain Only я выполняю их по одной."
        if d.intent == "GENERAL_QUESTION" and d.confidence >= 0.5:
            return ("Это вопрос для большой модели, а сейчас включён режим MiniBrain Only: я выполняю только известные "
                    "команды. Режим меняется в разделе «JARVIS MiniBrain».")
        return "Не уверен, что понял команду, поэтому ничего не делаю. Новой команде меня можно научить в разделе «JARVIS MiniBrain»."

    # ---------- обучение ----------
    def training_available(self) -> tuple[bool, str]:
        if getattr(sys, "frozen", False):
            return False, ("В Jarvis.exe нет PyTorch (он весит гигабайты), поэтому обучение работает в версии из исходников. "
                           "Обученную там модель exe подхватит: скопируйте папку data/minibrain.")
        if importlib.util.find_spec("torch") is None:
            return False, f"Для обучения нужен PyTorch. Установка в окружение Джарвиса: {INSTALL_HINT}"
        return True, ""

    def train(self, epochs: int | None = None, device: str = "auto") -> dict[str, Any]:
        """Начать обучение в фоне. Ход — событиями minibrain/training и в self.job."""
        ok, why = self.training_available()
        if not ok:
            raise ManagerError(why)
        if device not in ("auto", "cpu", "cuda"):
            raise ManagerError("устройство: auto, cpu или cuda")
        with self._lock:
            if self.job["state"] == "running":
                raise ManagerError("обучение уже идёт")
            self.home.mkdir(parents=True, exist_ok=True)
            cmd = [sys.executable, str(TRAIN), "--data", str(self.home), "--device", device, "--progress"]
            if epochs:
                cmd += ["--epochs", str(int(epochs))]
            # Windows: без окна консоли и с пониженным приоритетом — игры и сам Джарвис не тормозят.
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
            try:
                self._process = subprocess.Popen(  # noqa: S603 — свой сценарий, параметры проверены
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                    errors="replace", creationflags=flags, cwd=str(ROOT))
            except OSError as e:
                raise ManagerError(f"обучение не запустилось: {e}") from None
            self.job = {"state": "running", "started": now_local().isoformat(timespec="seconds"), "epoch": 0, "epochs": epochs or 0,
                        "stage": "prepare"}
            threading.Thread(target=self._watch, args=(self._process,), name="jarvis-minibrain-training", daemon=True).start()
        self.publish("training", job=self.job)
        return self.job

    def _watch(self, proc: subprocess.Popen) -> None:
        errors: deque[str] = deque(maxlen=20)
        reader = threading.Thread(target=lambda: errors.extend(proc.stderr or []), daemon=True)
        reader.start()
        result: dict | None = None
        failed = ""
        for line in proc.stdout or []:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            kind = ev.pop("type", "")
            if kind == "epoch":
                self.job = {**self.job, "stage": "train", "epoch": ev["epoch"], "epochs": ev["epochs"],
                            "val_accuracy": ev.get("val_accuracy", self.job.get("val_accuracy"))}
            elif kind == "stage":
                self.job = {**self.job, "stage": ev.get("stage")}
            elif kind == "done":
                result = ev
            elif kind == "error":
                failed = ev.get("message") or ""
            self.publish("training", job=self.job)
        code = proc.wait()
        reader.join(2)
        if self.job.get("state") == "cancelled":
            return
        if result and code == 0:
            self.job = {**self.job, "state": "done", "result": result}
        else:
            tail = next((x.strip() for x in reversed(errors) if x.strip()), "")
            self.job = {**self.job, "state": "error", "error": failed or tail or f"процесс обучения завершился с кодом {code}"}
            log.warning("обучение MiniBrain: %s", self.job["error"])
        self.publish("training", job=self.job)

    def cancel(self) -> bool:
        """Прервать обучение. Действующая модель не меняется: новая версия появляется только в самом конце."""
        with self._lock:
            if self._process is None or self.job["state"] != "running":
                return False
            self.job = {**self.job, "state": "cancelled"}
            self._process.terminate()
        self.publish("training", job=self.job)
        return True

    def close(self) -> None:
        self.cancel()

    def wait(self, timeout: float = 600) -> dict[str, Any]:
        """Дождаться конца обучения (для тестов и командной строки)."""
        end = time.monotonic() + timeout
        while self.job["state"] == "running" and time.monotonic() < end:
            time.sleep(0.05)
        return self.job

    # ---------- версии и качество ----------
    def activate(self, vid: str) -> str:
        self.registry.activate(vid)
        self.publish("version", version=vid)
        return vid

    def rollback(self) -> str:
        vid = self.registry.rollback()
        self.publish("version", version=vid)
        return vid

    def evaluation(self, vid: str | None = None) -> dict[str, Any]:
        """Настоящая проверка версии на тестовой и контрольной выборках прямо сейчас (сотни фраз — доли секунды)."""
        from .classifier import Classifier  # noqa: PLC0415
        from .evaluator import evaluate  # noqa: PLC0415

        vid = vid or self.registry.active()
        key = (vid, (self.registry.path(vid) / "model.json").stat().st_mtime_ns if self.registry.exists(vid) else 0,
               self.dataset.digest(), self.threshold())
        if key not in self._reports:
            clf = Classifier(self.registry.path(vid))
            sets = {"test": self.dataset.examples("test"), "validation": self.dataset.examples("validation"),
                    "control": load_control() if CONTROL_SET.exists() else []}
            if len(self._reports) > 8:
                self._reports.clear()
            self._reports[key] = {"version": vid, **{k: evaluate(clf, v, self.threshold()) for k, v in sets.items()}}
        return self._reports[key]

    def status(self) -> dict[str, Any]:
        """Главное для окна: режим, модель, датасет, обучение."""
        info: dict[str, Any] = {"mode": self.mode(), "modes": [{"id": k, "title": v} for k, v in MODES.items()],
                                "version": self.registry.active(), "previous": self.registry.previous(), "error": "",
                                "threshold": self.threshold(), "ready": False}
        try:
            mini = self.brain()
            meta = mini.classifier.meta
            info |= {"ready": True, "device": mini.classifier.device, "labels": len(mini.classifier.labels),
                     "model_threshold": mini.classifier.threshold, "metrics": meta.get("metrics"), "created": meta.get("created"),
                     "parameters": (meta.get("trained_on") or {}).get("parameters"),
                     "stale": meta.get("dataset") != self.dataset.digest()}
        except ManagerError as e:
            info["error"] = str(e)
        ok, why = self.training_available()
        info["training"] = {"available": ok, "reason": why, "job": self.job}
        return info
