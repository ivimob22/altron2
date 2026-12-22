#!/usr/bin/env node
// Сквозная проверка голоса на этом компьютере: кнопка «Включить голос» → модель → микрофон → команда выполнена.
//
// Ничего не подменяется, кроме мозга и самого микрофона: Chromium вместо него проигрывает WAV с фразой
// «Джарвис, запомни, что я люблю чай». Нужны sherpa-onnx и Джарвис с поддельной Ollama:
//   python tests/web/fake_ollama.py --port 11999 &
//   config.yaml: brain: ollama, ollama_url: http://127.0.0.1:11999, ollama_model: "fake:1b"
//   python -m altron serve --home <папка> --port 7791 --no-browser &
//   node tests/web/local_voice_check.js http://127.0.0.1:7791 фраза.wav [папка для снимков]
// Если модели в <папка>/data/voice/sherpa нет, она скачается с GitHub (170 МБ).
"use strict";

const path = require("path");
let playwright;
try { playwright = require("playwright"); } catch { playwright = require("/opt/node-tools/node_modules/playwright"); }

const BASE = (process.argv[2] || "http://127.0.0.1:7791").replace(/\/$/, "");
const WAV = path.resolve(process.argv[3] || "phrase.wav");
const SHOTS = process.argv[4] || "";

const results = [];
function check(name, ok, detail = "") {
  results.push(!!ok);
  console.log(`${ok ? "✅" : "❌"} ${name}${detail ? " — " + detail : ""}`);
}

async function main() {
  const browser = await playwright.chromium.launch({ args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
    `--use-file-for-fake-audio-capture=${WAV}%noloop`, "--autoplay-policy=no-user-gesture-required"] });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: SHOTS ? 2 : 1 });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  // Страница считает себя окном Джарвиса (WebView2), где распознавания браузера нет.
  await page.addInitScript(() => { window.pywebview = { api: { open_in_browser() {} } }; });
  await page.goto(BASE, { waitUntil: "load" });
  // Как в первый раз: голос не настроен, про чай не известно (папка данных — проверочная).
  await page.evaluate(async () => {
    const send = (url, method, body) => fetch(url, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
    await send("/api/voice/settings", "POST", { stt_engine: "browser", sherpa_model: "" });
    for (const f of await (await fetch("/api/memory")).json()) if (/чай/.test(f.text)) await send("/api/memory/" + f.id, "DELETE");
  });
  await page.reload({ waitUntil: "load" });
  await page.waitForFunction(() => document.body.dataset.ready === "1", null, { timeout: 15000 });
  const shot = async (name) => { if (SHOTS) await page.screenshot({ path: path.join(SHOTS, name + ".png") }); };
  const banner = (re, timeout) => page.waitForFunction((src) => {
    const b = document.querySelector("#voiceBanner");
    return !b.hidden && new RegExp(src).test(b.textContent) && b.textContent;
  }, re.source, { timeout }).then((h) => h.jsonValue(), () => "");
  const json = (url) => page.evaluate((u) => fetch(u).then((r) => r.json()), url);

  await page.click("#micToggle");
  const offer = await banner(/Включить голос на этом компьютере/, 5000);
  check("Микрофон в окне без распознавания: сразу предложено включить свой голос", offer, offer);
  await page.waitForTimeout(500);
  await shot("1-offer");
  await page.click("#voiceBanner .btn.primary");
  check("Пока слушать нечем, микрофон выключен", (await page.getAttribute("#micToggle", "aria-pressed")) === "false");
  if (/скачать/.test(offer)) {
    const p = await banner(/из \d+ МБ/, 60000);
    check("Видно, сколько скачано", p, p);
    await shot("2-progress");
  }
  const ready = await banner(/Готово/, 240000);
  check("Модель включена", ready, ready || (await page.textContent("#voiceBanner")));
  const st = await json("/api/status");
  check("Распознавание переключено на этот компьютер", st.voice_engines.stt_engine === "sherpa" && !!st.voice_engines.sherpa_model, st.voice_engines.sherpa_model);
  check("Микрофон сам не включился", (await page.getAttribute("#micToggle", "aria-pressed")) === "false");
  await shot("3-ready");

  await page.click("#voiceBanner .btn.primary");
  const heard = await page.waitForFunction(() => {
    const m = [...document.querySelectorAll("#messages .msg.user, #messages [data-role='user']")].pop();
    return m && m.textContent;
  }, null, { timeout: 30000 }).then((h) => h.jsonValue(), () => "");
  check("Фраза с микрофона дошла до разговора без имени «Джарвис»", /запомни/i.test(heard) && !/джарвис/i.test(heard), heard);
  let facts = "";
  const tea = /люб(ит|лю) чай/;     // «любит» запишет большая модель, «люблю» — JARVIS MiniBrain
  for (let i = 0; i < 40 && !tea.test(facts); i++) { await page.waitForTimeout(250); facts = JSON.stringify(await json("/api/memory")); }
  check("Команда выполнена: инструмент запомнил факт", tea.test(facts));
  await shot("4-done");
  check("Нет ошибок на странице", !errors.length, errors.slice(0, 3).join(" | "));
  await browser.close();
  process.exit(results.every(Boolean) ? 0 : 1);
}

main().catch((e) => { console.error(e); process.exit(2); });
