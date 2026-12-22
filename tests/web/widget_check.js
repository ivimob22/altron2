#!/usr/bin/env node
// Проверка виджета «Ядро поверх окон»: главное окно и виджет открыты рядом, состояние одного видно на другом.
//
//   python tests/web/widget_host.py --port 7795 &
//   node tests/web/widget_check.js http://127.0.0.1:7795 [папка для снимков]
//
// Окно и мышь Windows здесь подменены (widget_host.py); настоящее окно проверяет tests/test_live_widget.py.
"use strict";

let playwright;
try { playwright = require("playwright"); } catch { playwright = require("/opt/node-tools/node_modules/playwright"); }

const BASE = (process.argv[2] || "http://127.0.0.1:7795").replace(/\/$/, "");
const SHOTS = process.argv[3] || "";
let failed = 0;
function check(name, ok, detail = "") {
  if (!ok) failed++;
  console.log(`${ok ? "✅" : "❌"} ${name}${detail ? " — " + detail : ""}`);
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const post = (path, body) => fetch(BASE + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then((r) => r.json());
const host = () => fetch(BASE + "/test/state").then((r) => r.json());

// Распознавание речи — заглушка: фразу «говорит» проверка. Озвучка — по 60 мс на слово.
function stubs() {
  const active = new Set();
  window.SpeechRecognition = window.webkitSpeechRecognition = class {
    start() { this.on = true; active.add(this); setTimeout(() => this.onaudiostart && this.onaudiostart(), 5); }
    stop() { if (!this.on) return; this.on = false; active.delete(this); setTimeout(() => this.onend && this.onend(), 0); }
    abort() { this.stop(); }
  };
  window.__say = (text) => { for (const r of [...active]) {
    const alt = [{ transcript: text, confidence: 0.9 }]; alt.isFinal = true;
    r.onresult({ resultIndex: 0, results: [alt] });
    if (!r.continuous) r.stop();
  } };
  const synth = { speaking: false, pending: false, onvoiceschanged: null, getVoices: () => [], cur: null, q: [],
    speak(u) { this.q.push(u); if (!this.cur) this.next(); },
    cancel() { const c = this.cur; this.q = []; this.cur = null; this.speaking = false; if (c) { clearInterval(c.t); setTimeout(() => c.onerror && c.onerror({}), 0); } },
    next() { const u = this.q.shift(); this.cur = u || null; this.speaking = !!u; if (!u) return;
      setTimeout(() => { if (this.cur !== u) return; u.onstart && u.onstart();
        let n = u.text.split(" ").length;
        u.t = setInterval(() => { u.onboundary && u.onboundary({}); if (--n <= 0) { clearInterval(u.t); this.cur = null; this.speaking = this.q.length > 0; u.onend && u.onend(); this.next(); } }, 60); }, 10); } };
  Object.defineProperty(window, "speechSynthesis", { value: synth, configurable: true });
  window.SpeechSynthesisUtterance = class { constructor(t) { this.text = t; } };
}
// Мост к altron/widget.py: в Windows его даёт pywebview.
function bridge() {
  const call = (name) => (...a) => fetch("/test/api/" + name, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ args: a }) }).then((r) => r.json());
  window.pywebview = { api: Object.fromEntries(["drag", "release", "action", "resize"].map((n) => [n, call(n)])) };
}

// Журнал виджета: каждая смена состояния и отклик кольца на слова. Команда выполняется за десятую долю секунды:
// если смотреть на состояние время от времени, его легко пропустить и ждать того, что уже прошло.
function journal() {
  window.__seen = []; window.__rang = false;
  document.addEventListener("DOMContentLoaded", () => {
    const html = document.documentElement, stage = document.getElementById("stage");
    let ring = 0;
    new MutationObserver(() => { const s = html.dataset.state; if (window.__seen[window.__seen.length - 1] !== s) window.__seen.push(s); })
      .observe(html, { attributes: true, attributeFilter: ["data-state"] });
    new MutationObserver(() => {                 // само кольцо только гаснет: ярче оно становится от слова
      const e = parseFloat(stage.style.getPropertyValue("--e")) || 0;
      if (html.dataset.state === "speaking" && e > ring) window.__rang = true;
      ring = e;
    }).observe(stage, { attributes: true, attributeFilter: ["style"] });
  });
}

(async () => {
  const browser = await playwright.chromium.launch({ args: ["--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"] });
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, permissions: ["microphone"] });
  const errors = [];
  const main = await ctx.newPage();
  const widget = await ctx.newPage();
  for (const p of [main, widget]) p.on("pageerror", (e) => errors.push(String(e)));
  await main.addInitScript(stubs);
  await main.goto(BASE + "/");
  await main.waitForFunction(() => document.body.dataset.ready === "1");
  await widget.addInitScript(bridge);
  await widget.addInitScript(journal);
  await widget.setViewportSize({ width: 200, height: 200 });
  await widget.goto(BASE + "/widget");
  await widget.waitForFunction(() => document.body.dataset.ready === "1");
  await post("/test/loaded", {});
  await sleep(600);

  const look = () => widget.evaluate(() => ({ state: document.documentElement.dataset.state, core: window.PlasmaCore.state,
    mic: document.documentElement.dataset.mic, notice: document.documentElement.dataset.notice,
    caption: document.getElementById("caption").hidden ? "" : document.getElementById("caption").textContent }));
  const wait = (s, ms = 9000) => widget.waitForFunction((x) => document.documentElement.dataset.state === x, s, { timeout: ms, polling: 20 }).then(() => true, () => false);
  const mark = () => widget.evaluate(() => window.__seen.length);
  const path = (from) => widget.evaluate((n) => window.__seen.slice(n).join(" → "), from);
  // Прошло ли ядро через эти состояния в таком порядке, начиная с отметки mark() (между ними могут быть и другие).
  const went = (from, states, ms = 9000) => widget.waitForFunction(([n, want]) => {
    let i = 0;
    for (const s of window.__seen.slice(n)) if (s === want[i]) i++;
    return i === want.length;
  }, [from, states], { timeout: ms, polling: 20 }).then(() => true, () => false);
  const shot = async (name) => { if (SHOTS) await widget.screenshot({ path: `${SHOTS}/${name}.png`, omitBackground: true }); };
  const press = async (dx = 0, dy = 0) => {        // мышь страницы и мышь «Windows» двигаются вместе
    const box = (await host()).box, x = box[0] + 100, y = box[1] + 90;
    await post("/test/mouse", { x, y, down: true });
    await widget.mouse.move(100, 90); await widget.mouse.down(); await sleep(120);
    if (dx || dy) { for (let i = 1; i <= 5; i++) { await post("/test/mouse", { x: x + dx * i / 5, y: y + dy * i / 5, down: true }); await sleep(30); } }
    await post("/test/mouse", { x: x + dx, y: y + dy, down: false });
    await widget.mouse.up(); await sleep(150); await widget.mouse.move(0, 0);
  };

  let h = await host();
  check("Виджет открылся в правом нижнем углу и виден", h.open && h.visible && h.box.join() === "1704,824,200", h.box.join());
  check("Виджет не считается открытым окном", h.listeners === 1, `окон: ${h.listeners}`);
  check("Спокойное ядро без подписи", (await look()).state === "idle" && !(await look()).caption);
  const corner = await widget.evaluate(() => getComputedStyle(document.body).backgroundColor);
  check("Фон страницы прозрачный", corner === "rgba(0, 0, 0, 0)", corner);
  await shot("idle");

  // ---------- щелчок: слушает → думает → говорит → спокоен ----------
  await press();
  check("Щелчок: ядро слушает", await wait("listening", 3000));
  let v = await look();
  check("Слушает: красная точка микрофона и подпись", v.mic === "1" && v.caption === "слушаю" && v.core === "listening", JSON.stringify(v));
  await sleep(500); await shot("listening");
  const said = await mark();
  await main.evaluate(() => window.__say("запомни, я люблю чай"));
  check("Просьба принята: выполняет команду", await went(said, ["executing"]), await path(said));
  await sleep(200); await shot("executing");
  check("Ответ: ядро говорит", await went(said, ["executing", "speaking"]), await path(said));
  v = await look();
  check("Микрофон выключился после фразы", v.mic === "0", JSON.stringify(v));
  check("Слова ответа отзываются в кольце", await widget.waitForFunction(() => window.__rang, null, { timeout: 4000 }).then(() => true, () => false));
  await shot("speaking");
  check("После ответа ядро успокоилось", (await went(said, ["executing", "speaking", "listening", "idle"], 18000)) && (await look()).state === "idle", await path(said));

  // ---------- щелчок, пока отвечает, — «замолчи» ----------
  await main.evaluate(() => { window.Jarvis.send("расскажи долго"); });
  check("Долгий ответ: ядро думает", await wait("thinking"));
  await sleep(300); await shot("thinking");
  await press();
  check("Щелчок во время ответа останавливает его", await wait("idle", 4000));
  await main.evaluate(() => { window.Jarvis.send("ошибка"); });
  check("Ошибка видна на ядре", await wait("error"));
  await sleep(300); await shot("error");
  await wait("idle");

  // ---------- перетаскивание и размер ----------
  await press(-600, -300);
  h = await host();
  check("Виджет переехал вслед за мышью и запомнил место", h.box.join() === "1104,524,200" && h.pos === "1104,524", h.pos);
  check("Перетаскивание — не щелчок: микрофон не включился", (await look()).state === "idle");
  await press(-3000, 0);
  h = await host();
  check("За край экрана ядро не уходит", h.box[0] === -32, h.box.join());
  await widget.mouse.move(100, 90); await widget.mouse.wheel(0, -120); await sleep(300);
  h = await host();
  check("Колёсико меняет размер", h.size === "large" && h.box[2] === 270, `${h.size}, ${h.box[2]}`);

  // ---------- кнопки ----------
  await widget.mouse.move(100, 90); await sleep(250); await shot("hover");
  await widget.click("#micBtn");
  await widget.waitForFunction(() => document.documentElement.dataset.mic === "1", null, { timeout: 3000 }).catch(() => {});
  v = await look();
  check("Кнопка микрофона: слушает постоянно, точка горит", v.mic === "1" && await main.evaluate(() => window.Jarvis.state.micOn), JSON.stringify(v));
  await widget.click("#micBtn"); await sleep(400);
  check("Ещё раз — микрофон выключен", (await look()).mic === "0" && !(await main.evaluate(() => window.Jarvis.state.micOn)));
  const shows = (await host()).main.filter((x) => x === "show").length;
  await widget.click("#openBtn"); await sleep(200);
  check("Кнопка окна открывает Джарвиса", (await host()).main.filter((x) => x === "show").length === shows + 1);

  // ---------- «Разрешить?» ----------
  await post("/test/ask", {}); await sleep(400);
  v = await look();
  check("Нужно разрешение: виджет зовёт", v.notice === "confirm" && v.caption === "нужен ваш ответ", JSON.stringify(v));
  await widget.mouse.move(0, 0); await sleep(250); await shot("confirm");
  await press();
  check("Щелчок открывает главное окно, а не разрешает сам", (await host()).main.filter((x) => x === "show").length === shows + 2 &&
    (await look()).notice === "confirm");
  await main.click(".confirm .btn.danger, .confirm .btn.primary, .confirm .btn"); await sleep(400);
  check("Ответили — виджет успокоился", (await look()).notice === "");

  // ---------- две страницы Джарвиса: отвечает одна ----------
  const tab = await ctx.newPage();
  await tab.addInitScript(stubs); await tab.goto(BASE + "/");
  await tab.waitForFunction(() => document.body.dataset.ready === "1"); await sleep(300);
  await press(); await wait("listening", 4000); await sleep(400);
  const busy = await Promise.all([main, tab].map((p) => p.evaluate(() => document.documentElement.dataset.state === "listening")));
  check("Открыты окно и вкладка — слушает только одна", busy.filter(Boolean).length === 1, busy.join());
  await press(); await sleep(400);
  await tab.close();

  // ---------- выключить и вернуть ----------
  await widget.mouse.move(100, 90); await sleep(200);
  await widget.click("#offBtn"); await sleep(300);
  h = await host();
  const off = await fetch(BASE + "/api/widget").then((r) => r.json());
  check("Крестик убирает виджет", !h.open && off.available && !off.on);
  await main.evaluate(() => window.Jarvis.openSection("app")); await sleep(400);
  const row = await main.evaluate(() => ({ shown: !!document.getElementById("widgetRow").offsetParent, on: document.getElementById("widgetBox").checked, size: document.getElementById("widgetSize").value }));
  check("Настройки: переключатель виден и выключен", row.shown && !row.on && row.size === "large", JSON.stringify(row));
  if (SHOTS) await main.screenshot({ path: `${SHOTS}/settings.png` });
  await main.click("#widgetBox"); await sleep(400);
  check("Переключатель возвращает виджет", (await host()).open);

  check("Без ошибок на страницах", !errors.length, errors.join(" | "));
  await browser.close();
  console.log(failed ? `\nНе прошло: ${failed}` : "\nВиджет в порядке");
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
