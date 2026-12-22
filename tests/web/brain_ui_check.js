#!/usr/bin/env node
// Проверка окна: авторежим, переключатель AUTO → FAST → SMART, подпись модели под ответом, мониторинг.
// Нужен Джарвис с поддельной Ollama — как для window_scenarios_check.js (ollama_mode не задан: проверяется
// значение по умолчанию). Запуск: node tests/web/brain_ui_check.js http://127.0.0.1:7791 [папка для снимков]
"use strict";

let playwright;
try { playwright = require("playwright"); } catch { playwright = require("/opt/node-tools/node_modules/playwright"); }

const BASE = (process.argv[2] || "http://127.0.0.1:7791").replace(/\/$/, "");
const SHOTS = process.argv[3] || "";
let failed = 0;
function check(name, ok, detail = "") {
  if (!ok) failed++;
  console.log(`${ok ? "✅" : "❌"} ${name}${detail ? " — " + detail : ""}`);
}

(async () => {
  const browser = await playwright.chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  const problems = [];
  page.on("pageerror", (e) => problems.push(String(e)));
  await page.goto(BASE, { waitUntil: "load" });
  const pill = page.locator("#modeToggle");
  await pill.waitFor({ state: "visible", timeout: 10_000 });
  check("режим по умолчанию — AUTO", (await pill.innerText()).trim() === "AUTO");
  const seen = [];
  for (let i = 0; i < 3; i++) {
    const was = (await pill.innerText()).trim();
    await pill.click();
    await page.waitForFunction((w) => document.getElementById("modeToggle").innerText.trim() !== w, was);
    seen.push((await pill.innerText()).trim());
  }
  check("переключатель идёт по кругу", seen.join(">") === "FAST>SMART>AUTO", seen.join(">"));

  await page.evaluate(() => window.Jarvis.send("Запомни, что я люблю чай"));
  await page.waitForFunction(() => /fake:1b/.test((document.querySelector(".msg.assistant:last-of-type .meta") || {}).textContent || ""), null, { timeout: 15_000 });
  const last = page.locator(".msg.assistant").last();
  check("под ответом — кто ответил", /Ollama \(fake:1b\)/.test(await last.locator(".meta").innerText()));
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/chat.png` });

  await page.reload();
  await page.evaluate(() => window.Jarvis.showView("chat"));
  await page.waitForSelector(".msg.assistant .meta");
  check("подпись модели сохраняется в истории", /fake:1b/.test(await page.locator(".msg.assistant .meta").last().innerText()));

  await page.evaluate(() => document.getElementById("openSettings") && document.getElementById("openSettings").click());
  const speed = page.locator("#speedSelect");
  if (!(await speed.isVisible())) await page.evaluate(() => window.Jarvis.showDialog(document.getElementById("settingsDialog")));
  const options = await speed.locator("option").evaluateAll((o) => o.map((x) => x.value));
  check("в «Скорости Claude» есть «Авто»", options.join() === "auto,fast,normal,smart");
  const st = await page.evaluate(() => fetch("/api/status").then((r) => r.json()));
  check("скорость по умолчанию — auto", st.speed === "auto", st.speed);
  if (SHOTS) {
    await page.locator("#ollamaBox .mode-row").scrollIntoViewIfNeeded().catch(() => {});
    await page.screenshot({ path: `${SHOTS}/settings.png` });
    await page.setViewportSize({ width: 390, height: 800 });
    await page.waitForTimeout(300);
    await page.screenshot({ path: `${SHOTS}/settings-narrow.png` });
  }
  check("ошибок на странице нет", !problems.length, problems.join("; "));
  await browser.close();
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error("❌ проверка упала:", e); process.exit(2); });
