#!/usr/bin/env node
// Сквозная проверка окна Джарвиса с плазменным ядром: текстовые и голосовые сценарии.
//
// Нужен Джарвис, подключённый к поддельной Ollama (tests/web/fake_ollama.py), например:
//   python tests/web/fake_ollama.py --port 11999 &
//   config.yaml: brain: ollama, ollama_url: http://127.0.0.1:11999, ollama_model: "fake:1b"
//                minibrain: {mode: ollama}   # здесь проверяется большая модель, а не JARVIS MiniBrain
//   python -m altron serve --home <папка> --port 7791 --no-browser &
//   node tests/web/window_scenarios_check.js http://127.0.0.1:7791
//
// Распознавание речи и озвучка браузера здесь подменяются заглушками (только в этой проверке):
// микрофон не включается, а «сказанная» фраза передаётся в окно так же, как её отдал бы браузер.
// Проверяется, что состояние окна (data-state) и ядра (PlasmaCore.state) совпадают на каждом шаге
// и что последовательность состояний та, что задумана в app.js.
"use strict";

let playwright;
try { playwright = require("playwright"); } catch { playwright = require("/opt/node-tools/node_modules/playwright"); }

const BASE = (process.argv[2] || "http://127.0.0.1:7791").replace(/\/$/, "");
const HEADED = process.argv.includes("--headed");

const results = [];
function check(name, ok, detail = "") {
  results.push({ name, ok: !!ok, detail });
  console.log(`${ok ? "✅" : "❌"} ${name}${detail ? " — " + detail : ""}`);
}

// Заглушки ставятся до загрузки страницы.
function stubs() {
  const log = (window.__log = []);
  const t0 = performance.now();
  const stamp = () => Math.round(performance.now() - t0);
  window.__mark = (label) => log.push({ t: stamp(), mark: label });
  window.__kicks = 0;

  // Каждая смена состояния окна: что показал data-state и в каком состоянии ядро.
  // (на этом шаге <html> ещё может не быть — следим за всем документом)
  new MutationObserver((list) => {
    if (!list.some((m) => m.target === document.documentElement)) return;
    const s = document.documentElement.dataset.state;
    const core = window.PlasmaCore ? window.PlasmaCore.state : null;
    const last = log.filter((e) => e.state).pop();
    if (!last || last.state !== s) log.push({ t: stamp(), state: s, core });
  }).observe(document, { subtree: true, attributes: true, attributeFilter: ["data-state"] });

  // Распознавание речи: фразу «говорит» проверка через __say().
  const active = new Set();
  class FakeRecognition {
    constructor() { this.lang = ""; this.continuous = false; this.interimResults = false; this.started = false; }
    start() {
      if (this.started) throw new Error("already started");
      this.started = true; active.add(this);
      setTimeout(() => this.onaudiostart && this.onaudiostart(), 10);
    }
    stop() { this._end(); }
    abort() { this._end(); }
    _end() {
      if (!this.started) return;
      this.started = false; active.delete(this);
      setTimeout(() => this.onend && this.onend(), 0);
    }
  }
  window.SpeechRecognition = window.webkitSpeechRecognition = FakeRecognition;
  window.__listening = () => active.size;
  window.__say = (text, final = true) => {
    for (const r of [...active]) {
      const alt = [{ transcript: text, confidence: 0.9 }];
      alt.isFinal = final;
      r.onresult && r.onresult({ resultIndex: 0, results: [alt] });
      if (final && !r.continuous) r._end();   // фраза в «нажми и скажи» заканчивает распознавание
    }
    return active.size;
  };

  // Озвучка: «говорит» по 120 мс на слово, с событиями начала, слов и конца, как браузер.
  window.__spoken = [];
  const synth = {
    speaking: false, pending: false, queue: [], current: null, onvoiceschanged: null,
    getVoices() { return [{ name: "Проверочный голос", lang: "ru-RU" }]; },
    speak(u) { this.queue.push(u); this.pending = true; if (!this.current) this._next(); },
    cancel() {
      const cur = this.current;
      this.queue = []; this.current = null; this.speaking = false; this.pending = false;
      if (cur) { clearInterval(cur.__timer); setTimeout(() => cur.onerror && cur.onerror({ error: "interrupted" }), 0); }
    },
    _next() {
      const u = this.queue.shift();
      this.pending = this.queue.length > 0;
      if (!u) { this.current = null; this.speaking = false; return; }
      this.current = u; this.speaking = true;
      window.__spoken.push(u.text);
      setTimeout(() => {
        if (this.current !== u) return;
        u.onstart && u.onstart({});
        const words = u.text.split(/\s+/).filter(Boolean);
        let i = 0;
        u.__timer = setInterval(() => {
          if (this.current !== u) { clearInterval(u.__timer); return; }
          u.onboundary && u.onboundary({ charIndex: 0 });
          if (++i >= words.length) {
            clearInterval(u.__timer);
            this.current = null;
            this.speaking = this.queue.length > 0;
            this.pending = this.queue.length > 0;
            u.onend && u.onend({});
            if (this.queue.length) this._next();
          }
        }, 120);
      }, 20);
    },
  };
  Object.defineProperty(window, "speechSynthesis", { value: synth, configurable: true });
  window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };

  // Сколько вспышек получило ядро (слова озвучки, текст, инструменты, голос).
  const hook = () => {
    if (!window.PlasmaCore || window.PlasmaCore.__counted) return;
    const kick = window.PlasmaCore.kick.bind(window.PlasmaCore);
    window.PlasmaCore.kick = (a) => { window.__kicks += 1; return kick(a); };
    window.PlasmaCore.__counted = true;
  };
  document.addEventListener("DOMContentLoaded", hook);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const browser = await playwright.chromium.launch({
    headless: !HEADED,
    args: ["--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--autoplay-policy=no-user-gesture-required"],
  });
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await context.addInitScript(stubs);
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

  await page.goto(BASE + "/", { waitUntil: "load" });
  await page.evaluate(() => localStorage.removeItem("altron.chat"));
  await page.reload({ waitUntil: "load" });
  await page.waitForFunction(() => window.PlasmaCore && document.documentElement.dataset.state, null, { timeout: 15000 });
  await page.waitForFunction(() => !document.querySelector("#stateText") ||
    !/загружаю/.test(document.querySelector("#stateText").textContent), null, { timeout: 20000 });
  await sleep(500);

  const statesSince = async (mark) => page.evaluate((m) => {
    const i = window.__log.findIndex((e) => e.mark === m);
    return window.__log.slice(i + 1).filter((e) => e.state);
  }, mark);
  const seq = (list) => list.map((e) => e.state).join(" → ");
  const coreMatches = (list) => list.every((e) => e.core === e.state);
  const mark = (label) => page.evaluate((l) => window.__mark(l), label);
  const waitState = (s, timeout = 15000) =>
    page.waitForFunction((x) => document.documentElement.dataset.state === x, s, { timeout }).then(() => true, () => false);
  const idleAndReady = () => page.waitForFunction(() => document.documentElement.dataset.state === "idle" &&
    !document.querySelector("#send").disabled, null, { timeout: 20000 }).then(() => true, () => false);

  // ---------- 0. Главная панель — домашняя страница ----------
  {
    await page.waitForFunction(() => document.querySelectorAll("#widgets .widget .widget-body").length >= 5 &&
      !document.querySelector("#widgets .widget .w-err")?.textContent.includes("Загружаю"), null, { timeout: 15000 }).catch(() => {});
    const home = await page.evaluate(() => ({
      view: document.documentElement.dataset.view,
      homeVisible: !!document.querySelector("#home").offsetParent,
      chatHidden: !document.querySelector("#chatView").offsetParent,
      widgets: [...document.querySelectorAll("#widgets .widget")].map((w) => w.dataset.id),
      clock: document.querySelector("#homeClock").textContent,
      model: document.querySelector("#homeModel").textContent,
    }));
    check("Старт: главная панель, разговор скрыт", home.view === "home" && home.homeVisible && home.chatHidden, home.view);
    check("Главная: виджеты на месте", ["weather", "reminders", "tasks", "chats", "documents", "pc", "model"].every((w) => home.widgets.includes(w)),
      home.widgets.join(", "));
    check("Главная: часы и модель", /^\d\d:\d\d$/.test(home.clock) && /fake/.test(home.model), `${home.clock} · ${home.model}`);
    await page.click('[data-section="chat"]');
    await sleep(300);
  }

  // ---------- 1. Подключение ядра ----------
  {
    const info = await page.evaluate(() => ({
      api: window.AltronCore === window.PlasmaCore,
      oldScript: !!document.querySelector('script[src*="/core.js"]'),
      cores: window.PlasmaCore.inspect(),
      renderer: window.PlasmaCore.stats().renderer,
      state: window.PlasmaCore.state, dom: document.documentElement.dataset.state,
    }));
    check("Окно грузит plasma-core.js, AltronCore — то же ядро", info.api && !info.oldScript);
    check("Каждое .orb окна получило ядро", info.cores.length === 5, `ядер ${info.cores.length}`);
    check("Ядро рисует", info.renderer === "webgl" || info.renderer === "2d", info.renderer);
    check("Старт: окно и ядро idle", info.state === "idle" && info.dom === "idle");
  }

  // ---------- 2. Текст: обычный ответ ----------
  await mark("text");
  const kicks0 = await page.evaluate(() => window.__kicks);
  await page.fill("#input", "Привет, как дела?");
  await page.click("#send");
  const stageShown = await page.waitForFunction(() => !document.querySelector("#stageOrb").hidden, null, { timeout: 5000 })
    .then(() => true, () => false);
  await idleAndReady();
  {
    const s = await statesSince("text");
    const answer = await page.evaluate(() => [...document.querySelectorAll(".msg.assistant, .message.assistant, [data-role=assistant]")]
      .map((n) => n.textContent).pop() || document.querySelector("#messages").textContent);
    const kicks = (await page.evaluate(() => window.__kicks)) - kicks0;
    check("Текст: processing → thinking → idle", seq(s) === "processing → thinking → idle", seq(s));
    check("Текст: ядро в том же состоянии на каждом шаге", coreMatches(s));
    check("Текст: ответ напечатан", /слышу тебя хорошо/.test(answer));
    check("Текст: ядро вспыхивает на словах ответа", kicks >= 5, `вспышек ${kicks}`);
    check("Текст: большое ядро на сцене разговора", stageShown);
  }

  // ---------- 3. Инструмент ----------
  await mark("tool");
  await page.fill("#input", "Запомни, что я люблю чай");
  await page.click("#send");
  await idleAndReady();
  {
    const s = await statesSince("tool");
    // «Запомни …» сохраняется сразу: чип приходит через миллисекунды после начала, и короткое thinking
    // перед executing браузер может не успеть показать — оба порядка верны.
    check("Инструмент: processing → (thinking →) executing → thinking → idle",
      ["processing → thinking → executing → thinking → idle", "processing → executing → thinking → idle"].includes(seq(s)), seq(s));
    check("Инструмент: ядро совпадает", coreMatches(s));
    const chip = await page.evaluate(() => document.querySelector("#messages").textContent.includes("Запоминаю"));
    check("Инструмент: чип «Запоминаю» показан", chip);
  }

  // ---------- 4. Ошибка ----------
  await mark("error");
  await page.fill("#input", "Покажи ошибку");
  await page.click("#send");
  const gotError = await waitState("error");
  const t1 = Date.now();
  await idleAndReady();
  const errorMs = Date.now() - t1;
  {
    const s = await statesSince("error");
    check("Ошибка: processing → thinking → error → idle", gotError && seq(s) === "processing → thinking → error → idle", seq(s));
    check("Ошибка: ядро совпадает", coreMatches(s));
    check("Ошибка: держится ≈4 с", errorMs > 3000 && errorMs < 6000, `${errorMs} мс`);
    const box = await page.evaluate(() => !!document.querySelector("#messages .error"));
    check("Ошибка: показана в разговоре", box);
  }

  // ---------- 5. «Стоп» посреди ответа ----------
  await mark("stop");
  await page.fill("#input", "Расскажи долго");
  await page.click("#send");
  await page.waitForFunction(() => /длинный ответ/.test(document.querySelector("#messages").textContent), null, { timeout: 10000 });
  const stopVisible = await page.isVisible("#stopBtn");
  await page.click("#stopBtn");
  const stoppedFast = await idleAndReady();
  {
    const s = await statesSince("stop");
    check("Стоп: кнопка видна, ответ прерван, ядро вернулось в idle", stopVisible && stoppedFast && s.at(-1).state === "idle", seq(s));
    check("Стоп: ядро совпадает", coreMatches(s));
  }

  // ---------- 6. Голос: «нажми и скажи» ----------
  await sleep(600);
  await mark("ptt");
  await page.click("#pushToTalk");
  const pttListening = await waitState("listening", 3000);
  await page.evaluate(() => window.__say("как", false));
  await sleep(150);
  await page.evaluate(() => window.__say("как слышно меня"));
  await page.waitForFunction(() => window.__spoken.length > 0, null, { timeout: 15000 }).catch(() => {});
  const gotSpeaking = await waitState("speaking", 10000);
  const kicksSpeak0 = await page.evaluate(() => window.__kicks);
  await waitState("listening", 15000);                          // договорил — можно продолжить без имени
  const kicksSpeak = (await page.evaluate(() => window.__kicks)) - kicksSpeak0;
  const followIdle = await waitState("idle", 12000);
  {
    const s = await statesSince("ptt");
    const order = seq(s);
    const want = ["listening", "processing", "thinking", "speaking", "listening", "idle"];
    let k = 0;
    for (const e of s) if (e.state === want[k]) k += 1;
    check("Голос (кнопка): listening → processing → thinking → speaking → listening → idle",
      pttListening && gotSpeaking && followIdle && k === want.length, order);
    check("Голос (кнопка): ядро совпадает", coreMatches(s));
    check("Голос (кнопка): ответ озвучен", await page.evaluate(() => window.__spoken.join(" ").includes("слышу тебя")));
    check("Голос (кнопка): ядро вспыхивает на словах озвучки", kicksSpeak >= 5, `вспышек ${kicksSpeak}`);
  }

  // ---------- 7. Голос: микрофон и имя ----------
  await mark("mic");
  await page.click("#micToggle");
  await sleep(300);
  const micOn = await page.evaluate(() => document.querySelector("#micToggle").getAttribute("aria-pressed") === "true" &&
    window.__listening() > 0);
  const idleText = await page.textContent("#stateText");
  check("Микрофон включён, ядро ждёт имени (idle)", micOn && /Джарвис/.test(idleText),
    `${await page.evaluate(() => document.documentElement.dataset.state)}, «${idleText.trim()}»`);
  await page.evaluate(() => window.__say("какая-то посторонняя фраза"));
  await sleep(500);
  const ignored = (await statesSince("mic")).length === 0;
  check("Без имени ядро не реагирует", ignored);

  await page.evaluate(() => window.__say("Джарвис"));
  const answered = await page.waitForFunction(() => window.__spoken.at(-1) === "Слушаю.", null, { timeout: 5000 })
    .then(() => true, () => false);
  // пока Джарвис говорит «Слушаю.», микрофон на паузе — просьба звучит после
  await page.waitForFunction(() => !speechSynthesis.speaking && window.__listening() > 0 &&
    document.documentElement.dataset.state === "listening", null, { timeout: 8000 }).catch(() => {});
  await page.evaluate(() => window.__say("привет"));
  await waitState("processing", 5000);
  await waitState("speaking", 15000);
  await waitState("listening", 15000);
  {
    const s = await statesSince("mic");
    const want = ["listening", "speaking", "listening", "processing", "thinking", "speaking", "listening"];
    let k = 0;
    for (const e of s) if (e.state === want[k]) k += 1;
    check("Имя: «Слушаю.» и listening → speaking → listening → processing → thinking → speaking → listening",
      answered && k === want.length, seq(s) + (answered ? "" : " (не сказал «Слушаю.»: " +
      JSON.stringify(await page.evaluate(() => window.__spoken.slice(-3))) + ")"));
    check("Имя: ядро совпадает", coreMatches(s));
  }

  // «Стоп» голосом во время продолжения разговора; щелчок по ядру во время речи.
  await page.waitForFunction(() => window.__listening() > 0, null, { timeout: 5000 }).catch(() => {});
  await mark("stopword");
  await page.evaluate(() => window.__say("стоп"));
  const stopWord = await waitState("idle", 3000);
  check("Слово «стоп» закрывает продолжение разговора", stopWord, seq(await statesSince("stopword")));

  await page.evaluate(() => window.__say("Джарвис, расскажи долго"));
  await waitState("speaking", 20000);
  await mark("orbclick");
  await page.click("#orb");
  await sleep(300);
  {
    const s = await statesSince("orbclick");
    const synthQuiet = await page.evaluate(() => !speechSynthesis.speaking);
    check("Щелчок по ядру в шапке обрывает речь", synthQuiet && s.length && s[0].state !== "speaking", seq(s));
  }
  // ответ ещё печатается — останавливаем, чтобы не мешал дальше
  if (await page.isVisible("#stopBtn")) await page.click("#stopBtn");
  await idleAndReady();

  // Перебивание: Джарвис говорит, человек говорит своё — речь и ответ обрываются, новая просьба уходит.
  await sleep(500);
  await page.evaluate(() => window.__say("Джарвис, расскажи долго"));
  await waitState("speaking", 20000);
  await mark("barge");
  const users0 = await page.evaluate(() => document.querySelectorAll(".msg.user").length);
  await page.evaluate(() => window.__say("нет лучше скажи как дела", false));
  await sleep(250);
  const bargeQuiet = await page.evaluate(() => !speechSynthesis.speaking);
  await page.evaluate(() => window.__say("нет лучше скажи как дела"));
  const bargeSent = await page.waitForFunction((n) => document.querySelectorAll(".msg.user").length > n &&
    [...document.querySelectorAll(".msg.user")].pop().textContent.includes("скажи как дела"), users0, { timeout: 15000 })
    .then(() => true, () => false);
  check("Перебивание: речь оборвалась на полуслове, новая просьба отправлена", bargeQuiet && bargeSent,
    seq(await statesSince("barge")));
  await waitState("speaking", 15000);
  await page.evaluate(() => window.__say("стоп"));
  await idleAndReady();
  await sleep(9000);                                            // окно продолжения разговора закрывается само

  await mark("micoff");
  await page.click("#micToggle");
  await sleep(300);
  {
    const off = await page.evaluate(() => document.querySelector("#micToggle").getAttribute("aria-pressed") === "false" &&
      window.__listening() === 0 && document.documentElement.dataset.state === "idle");
    check("Микрофон выключен: распознавание остановлено, ядро idle", off, (await page.textContent("#stateText")).trim());
  }

  // ---------- 8. Новый разговор, «О программе», масштаб ----------
  await page.click("#newChat");
  await sleep(500);
  {
    const v = await page.evaluate(() => ({
      empty: !document.querySelector("#empty") || !document.querySelector("#empty").hidden,
      stageHidden: document.querySelector("#stageOrb").hidden,
      visible: window.PlasmaCore.inspect().filter((c) => c.visible).map((c) => c.w),
    }));
    check("Новый разговор: большое ядро снова на месте, ядро сцены скрыто", v.empty && v.stageHidden, `видимых ядер ${v.visible.length}`);
  }
  const aboutOpened = await page.evaluate(() => {
    const d = document.querySelector("#aboutDialog");
    if (!d) return false;
    if (typeof d.showModal === "function") d.showModal();
    return d.open;
  });
  await sleep(600);
  {
    const v = await page.evaluate(() => window.PlasmaCore.inspect().filter((c) => c.visible).length);
    check("«О программе»: ядро в окне рисуется", aboutOpened && v >= 3, `видимых ядер ${v}`);
  }
  await page.evaluate(() => document.querySelector("#aboutDialog").close());

  // ---------- 9. Раскладка главной переживает перезагрузку ----------
  {
    await page.click('[data-section="home"]');
    await page.click("#homeEdit");
    await page.click('#widgets .widget[data-id="tasks"] .w-tools button[title="Во всю ширину"]');
    await sleep(600);
    await page.reload({ waitUntil: "load" });
    await page.waitForFunction(() => document.querySelector('#widgets .widget[data-id="tasks"]'), null, { timeout: 15000 }).catch(() => {});
    const size = await page.evaluate(() => document.querySelector('#widgets .widget[data-id="tasks"]')?.dataset.size);
    check("Главная: размер виджета сохранился после перезагрузки", size === "l", size);
    await page.evaluate(() => fetch("/api/dashboard/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }));
  }

  // ---------- 10. Пока Джарвис отвечает: набранное не пропадает, «Стоп» работает и из другого разговора ----------
  {
    await page.click('[data-section="chat"]');
    await page.click("#newChat");
    await page.fill("#input", "Расскажи долго");
    await page.click("#send");
    await page.waitForFunction(() => /длинный ответ/.test(document.querySelector("#messages").textContent), null, { timeout: 10000 });
    await page.fill("#input", "следующий вопрос");
    await page.press("#input", "Enter");
    check("Пока идёт ответ, набранный текст остаётся в поле", (await page.inputValue("#input")) === "следующий вопрос");
    const first = await page.evaluate(() => localStorage.getItem("altron.chat"));
    await page.click("#newChat");
    const stopped = page.waitForRequest((r) => r.url().endsWith("/api/chat/stop"), { timeout: 3000 }).then((r) => r.postDataJSON().chat_id, () => "");
    await page.evaluate(() => window.Jarvis.stopAnswer());
    check("«Стоп» из нового разговора останавливает тот, где идёт ответ", !!first && (await stopped) === first);
    await page.waitForFunction(() => !document.querySelector("#send").disabled, null, { timeout: 20000 }).catch(() => {});
    await page.fill("#input", "");
  }

  // ---------- 11. Раздел «Голос» открывается целиком в каждом режиме ----------
  for (const mode of ["dialog", "wake"]) {
    const v = await page.evaluate(async (m) => {
      await window.Jarvis.postJSON("/api/voice/settings", { mode: m });
      document.querySelector('[data-section="voice"]').click();
      await new Promise((r) => setTimeout(r, 700));
      const has = (n) => !!document.querySelector(`#voiceBox [data-name="${n}"]`);
      const out = { fixes: has("fixes"), volume: has("volume"), idle: has("dialog_idle_s") };
      document.querySelectorAll("dialog[open]").forEach((d) => d.close());
      return out;
    }, mode);
    check(`Раздел «Голос», режим ${mode}: все настройки на месте`, v.fixes && v.volume && v.idle === (mode === "dialog"), JSON.stringify(v));
  }

  // ---------- 12. Без лишнего ----------
  {
    const cnt = await page.evaluate(() => ({ s: window.PlasmaCore.stats(), canvases: document.querySelectorAll("canvas").length }));
    check("Нет ошибок в консоли", errors.length === 0, errors.slice(0, 3).join(" | "));
    check("Контекстов WebGL не больше, чем видимых ядер", cnt.s.glContexts <= cnt.s.cores,
      `контекстов ${cnt.s.glContexts}, ядер ${cnt.s.cores}, холстов ${cnt.canvases}`);
  }

  await browser.close();
  const failed = results.filter((r) => !r.ok);
  console.log(`\nИтого: ${results.length - failed.length}/${results.length} пройдено`);
  process.exit(failed.length ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(2); });
