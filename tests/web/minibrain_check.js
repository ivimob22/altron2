#!/usr/bin/env node
// Проверка раздела «JARVIS MiniBrain» в настоящем браузере: команды без большой модели, передача Ollama,
// смена режима без перезапуска, датасет, обучение новой команде и возврат к прежней версии.
//
// Нужен Джарвис, подключённый к поддельной Ollama, с пустой папкой данных и PyTorch в окружении:
//   python tests/web/fake_ollama.py --port 11999 &
//   config.yaml: ollama_url: http://127.0.0.1:11999, ollama_model: "fake:1b"
//   python -m altron serve --home <папка> --port 7792 --no-browser &
//   node tests/web/minibrain_check.js http://127.0.0.1:7792 [--shots <папка>] [--no-train]
"use strict";

let playwright;
try { playwright = require("playwright"); } catch { playwright = require("/opt/node-tools/node_modules/playwright"); }
const args = process.argv.slice(2);
const BASE = (args.find((a) => /^https?:/.test(a)) || "http://127.0.0.1:7792").replace(/\/$/, "");
const SHOTS = args.includes("--shots") ? args[args.indexOf("--shots") + 1] : "";
const TRAIN = !args.includes("--no-train");

let failed = 0;
function check(name, ok, detail = "") {
  if (!ok) failed++;
  console.log(`${ok ? "✅" : "❌"} ${name}${detail ? " — " + detail : ""}`);
}

(async () => {
  const browser = await playwright.chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1360, height: 860 }, deviceScaleFactor: SHOTS ? 2 : 1, reducedMotion: "reduce" });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  const shot = (name) => SHOTS && page.screenshot({ path: `${SHOTS}/${name}.png` });
  const pane = (tab) => page.click(`#miniTabs [data-tab=${tab}]`);

  // Ответ в разговоре: текст последнего сообщения и подпись, кто ответил.
  async function say(text) {
    const before = await page.locator(".msg.assistant").count();
    await page.evaluate((t) => { window.Jarvis.showView("chat"); window.Jarvis.send(t); }, text);
    await page.waitForFunction((n) => document.querySelectorAll(".msg.assistant").length > n && !window.Jarvis.state.busy, before, { timeout: 20000 });
    return page.locator(".msg.assistant").last().innerText();
  }
  const mode = (m) => page.evaluate((x) => window.Jarvis.postJSON("/api/minibrain/mode", { mode: x }), m);

  await page.goto(BASE);
  await page.waitForFunction(() => document.body.dataset.ready === "1");
  await mode("hybrid");

  let a = await say("Джарвис, который час?");
  check("Hybrid: время говорит MiniBrain", /Сейчас \d/.test(a) && a.includes("JARVIS MiniBrain"), a.replace(/\s+/g, " "));
  a = await say("Расскажи, почему трава зелёная");
  check("Hybrid: вопрос передан Ollama", a.includes("Ollama"), a.replace(/\s+/g, " ").slice(0, 90));
  await shot("chat");

  await page.click("#miniChip");
  await page.waitForSelector("#miniDialog[open] .mini-mode");
  check("Метка режима в шапке открывает раздел", (await page.locator(".mini-mode[aria-checked=true] b").innerText()) === "Hybrid Mode");
  await page.fill("#miniPhrase", "открой-ка ютуб");
  await page.press("#miniPhrase", "Enter");
  await page.waitForSelector(".mini-res");
  check("Проверка фразы показывает намерение и действие", /youtube/i.test(await page.locator(".mini-res").innerText()), (await page.locator(".mini-res > b").innerText()));
  check("В журнале — обе фразы", (await page.locator("#miniJournal li").count()) === 2);
  await page.waitForTimeout(400);
  await shot("mode");

  await page.click(".mini-mode:has-text('MiniBrain Only')");
  await page.waitForFunction(() => document.getElementById("miniChip").textContent === "MiniBrain Only");
  check("Режим сменился без перезапуска", (await page.locator("#brainChip").innerText()).includes("JARVIS MiniBrain"));
  a = await say("Расскажи, почему трава зелёная");
  check("MiniBrain Only: Ollama не вызывается", a.includes("большой модели") && a.includes("JARVIS MiniBrain"), a.replace(/\s+/g, " ").slice(0, 90));
  await mode("ollama");
  a = await say("Который час?");
  check("Ollama Mode: отвечает Ollama", a.includes("· Ollama"), a.replace(/\s+/g, " ").slice(0, 90));
  await mode("hybrid");

  await page.keyboard.press("Alt+KeyB");
  await page.waitForSelector("#miniDialog[open]");
  await pane("data");
  await page.selectOption("#miniIntent", "OPEN_BROWSER");
  await page.waitForFunction(() => /обучение \d+/.test(document.getElementById("miniExamplesInfo").textContent));
  await page.fill("#miniAddBox textarea", "распахни окошко в сеть\nвыпусти меня в сеть");
  await page.fill("#miniSearch", "браузер");                       // поиск не стирает набранное
  await page.waitForFunction(() => [...document.querySelectorAll("#miniExamples .fact-text")].every((x) => /браузер/i.test(x.textContent)));
  check("Набранные фразы не пропадают при поиске", (await page.inputValue("#miniAddBox textarea")).includes("распахни"));
  await page.fill("#miniSearch", "");
  await page.click("#miniAddBox .btn");
  await page.waitForFunction(() => document.getElementById("miniExamples").textContent.includes("распахни окошко в сеть"));
  check("После добавления поле пустое", (await page.inputValue("#miniAddBox textarea")) === "");
  check("Фразы добавлены в датасет", (await page.locator("#miniExamples li:has-text('своя')").count()) === 2);
  await page.waitForTimeout(400);
  await shot("data");

  await page.click("#miniNew");
  const box = page.locator("#miniNewBox");
  await box.locator("input").nth(0).fill("OPEN_TEAM_BOARD");
  await box.locator("input").nth(1).fill("Открыть доску команды");
  await box.locator("select").first().selectOption("open_url");
  await box.locator("label:has-text('Адрес') input").fill("https://example.com/board");
  await box.locator("textarea").fill(["открой доску команды", "покажи нашу доску задач", "зайди на доску команды", "командная доска", "доска команды нужна",
    "открой командную доску", "выведи доску нашей команды", "хочу посмотреть доску команды", "глянем командную доску", "перейди к доске команды"].join("\n"));
  await shot("new-command");
  await box.locator("button:has-text('Создать команду')").click();
  await page.waitForFunction(() => document.getElementById("miniIntent").value === "OPEN_TEAM_BOARD" && document.getElementById("miniExamplesInfo").textContent.includes("OPEN_TEAM_BOARD"));
  check("Своя команда создана", (await page.locator("#miniExamples li").count()) === 10);

  await pane("train");
  await page.waitForSelector("#miniQuality .mini-table");
  check("Видны результаты на трёх выборках", (await page.locator("#miniQuality .mini-table").first().locator("tr").count()) === 4,
    (await page.locator("#miniQuality .mini-table").first().innerText()).replace(/\s+/g, " ").slice(60, 330));
  if (TRAIN) {
    await page.click("#miniTrain .btn.primary");
    await page.waitForFunction(() => /Проход \d+/.test(document.getElementById("miniTrain").textContent), null, { timeout: 60000 });
    await shot("training");
    a = await say("который час");
    check("Джарвис отвечает во время обучения", /Сейчас \d/.test(a));
    await page.keyboard.press("Alt+KeyB");
    await page.waitForFunction(() => /готова за/.test(document.getElementById("miniTrain").textContent), null, { timeout: 300000 });
    check("Обучение закончено", true, await page.locator("#miniTrain span").first().innerText());
    await page.waitForFunction(() => document.querySelector("#miniQuality .mini-table"));
    await page.waitForTimeout(500);
    await shot("quality");
    const r = await page.evaluate(() => window.Jarvis.postJSON("/api/minibrain/check", { text: "Джарвис, открой-ка доску команды" }));
    check("Новая команда узнаётся", r.intent === "OPEN_TEAM_BOARD" && r.run, `${r.intent} ${r.confidence}`);
    await pane("versions");
    await page.waitForFunction(() => document.querySelectorAll("#miniVersions li").length === 2);
    await shot("versions");
    await page.click("#miniRollback");
    await page.waitForFunction(() => /Заводская[^]*работает/.test(document.querySelector("#miniVersions li:last-child").textContent), null, { timeout: 8000 });
    check("Возврат к прежней версии", true);
  }

  await page.setViewportSize({ width: 420, height: 800 });
  await pane("mode");
  await page.waitForTimeout(300);
  const over = await page.evaluate(() => { const d = document.getElementById("miniDialog"); return d.scrollWidth - d.clientWidth; });
  check("На узком экране нет горизонтальной прокрутки", over <= 0, `лишних пикселей: ${over}`);
  await shot("narrow");
  check("Ошибок в консоли нет", !errors.length, errors.join(" | "));
  await browser.close();
  console.log(failed ? `\nНе прошло: ${failed}` : "\nВсё прошло.");
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
