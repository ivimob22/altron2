#!/usr/bin/env node
/* Проверка Plasma Core в настоящем браузере (Chromium через Playwright).
 *
 *   python -m altron serve --no-browser          # Джарвис в другом окне (или Jarvis.exe)
 *   npm install playwright && npx playwright install chromium   # один раз, если Playwright ещё нет
 *   node tests/web/plasma_core_check.js http://127.0.0.1:7777 [--headed] [--json out.json]
 *
 * Что проверяется:
 *   • плавность — интервалы между кадрами, переходы между состояниями без скачков;
 *   • артефакты — пиксели снимков: нет обрезанных краёв, чужих цветов, пересвета, середина темнее кольца;
 *   • разные разрешения — от телефона до 4K, без искажения пропорций и горизонтальной прокрутки;
 *   • нагрузка — время главного потока (CDP Performance) с WebGL и без него;
 *   • утечки — куча JS, узлы DOM, контексты WebGL после сотен переключений и подключений ядер;
 *   • без WebGL — запуск с --disable-webgl и потеря контекста посреди работы;
 *   • «меньше движения» — без анимации, один кадр на изменение.
 * Без --headed Chromium рисует WebGL программно (SwiftShader): кадров меньше, чем на видеокарте,
 * поэтому пороги по скорости здесь мягкие, а точные цифры видны в лаборатории (/lab) на своём компьютере.
 */
"use strict";

const { chromium } = require("playwright");

const args = process.argv.slice(2);
const BASE = (args.find((a) => /^https?:/.test(a)) || "http://127.0.0.1:7777").replace(/\/$/, "");
const HEADED = args.includes("--headed");
const JSON_OUT = args.includes("--json") ? args[args.indexOf("--json") + 1] : "";
const LAUNCH = ["--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"];
const STATES = ["idle", "listening", "thinking", "speaking", "error", "processing", "executing"];

const results = [];
function check(name, ok, detail) {
  results.push({ name, ok: !!ok, detail });
  console.log(`${ok ? "✔" : "✘"} ${name}${detail ? " — " + detail : ""}`);
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function open(browser, path, opts = {}) {
  const page = await browser.newPage({ viewport: opts.viewport || { width: 1280, height: 800 }, deviceScaleFactor: opts.dpr || 1 });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  if (opts.reducedMotion) await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(BASE + path);
  await page.waitForFunction(() => window.PlasmaCore);
  return { page, errors };
}

// Пиксели снимка считаются в самой странице: PNG → <img> → canvas → getImageData.
async function pixels(page, selector) {
  const png = await page.locator(selector).screenshot();
  return page.evaluate(async ({ b64, selector }) => {
    const img = new Image();
    img.src = "data:image/png;base64," + b64;
    await img.decode();
    const W = img.naturalWidth, H = img.naturalHeight;
    const c = document.createElement("canvas");
    c.width = W; c.height = H;
    const x = c.getContext("2d");
    x.drawImage(img, 0, 0);
    const d = x.getImageData(0, 0, W, H).data;
    const host = document.querySelector(selector);
    const small = Math.min(host.clientWidth, host.clientHeight) < 90;
    const frac = Math.min(0.9, 0.38 + 0.42 * window.PlasmaCore.params.size + (small ? 0.14 : 0));
    const R = 0.5 * Math.min(W, H) * frac, cx = W / 2, cy = H / 2;
    let center = 0, nc = 0, ring = 0, nr = 0, border = 0, white = 0, off = 0, lit = 0, sumR = 0, sumB = 0;
    const bw = Math.max(2, Math.round(Math.min(W, H) * 0.015));
    for (let y = 0; y < H; y++) {
      for (let X = 0; X < W; X++) {
        const i = (y * W + X) * 4, r = d[i], g = d[i + 1], b = d[i + 2], v = Math.max(r, g, b);  // яркость
        const rr = Math.hypot(X + 0.5 - cx, y + 0.5 - cy) / R;
        if (rr < 0.35) { center += v; nc++; } else if (rr > 0.6 && rr < 0.98) { ring += v; nr++; }
        if (X < bw || y < bw || X >= W - bw || y >= H - bw) border = Math.max(border, v);
        if (r > 245 && g > 245 && b > 245) white++;
        // чужие цвета — красные и пурпурные пиксели: у Джарвиса только голубой и золото (r ≈ g)
        if (v > 24) { lit++; if (r > g + 40 && r > b + 12) off++; }
        sumR += r; sumB += b;
      }
    }
    return { W, H, center: center / Math.max(nc, 1), ring: ring / Math.max(nr, 1), border, white: white / (W * H),
      off: off / Math.max(lit, 1), lit: lit / (W * H), blueRatio: sumB / Math.max(sumR, 1), data: Array.from(d.filter((_, i) => i % 16 === 0)) };
  }, { b64: png.toString("base64"), selector });
}
const diff = (a, b) => a.data.reduce((s, v, i) => s + Math.abs(v - b.data[i]), 0) / a.data.length;

// ---------- 1. артефакты: все состояния, WebGL и canvas 2D ----------
async function artifacts(browser) {
  for (const renderer of ["webgl", "2d"]) {
    const { page, errors } = await open(browser, `/lab?renderer=${renderer}&gallery=0&adaptive=0`, { viewport: { width: 1200, height: 860 } });
    const stats = await page.evaluate(() => window.PlasmaCore.stats());
    check(`${renderer}: рисует ${renderer}`, stats.renderer === renderer, stats.reason || stats.precision);
    for (const s of STATES) {
      await page.evaluate((s) => window.PlasmaCore.setState(s), s);
      await sleep(2200);
      const a = await pixels(page, "#stage");
      await sleep(350);
      const b = await pixels(page, "#stage");
      const d = diff(a, b);
      const problems = [];
      if (a.border > 14) problems.push(`край холста ${a.border}`);
      // У Джарвиса только голубой и золото; в «ошибке» — небольшие красные акценты (трещины), но ядро остаётся голубым.
      if (s === "error") {
        if (a.off < 0.002) problems.push(`нет красных акцентов ошибки ${(a.off * 100).toFixed(2)}%`);
        if (a.off > 0.3) problems.push(`красного слишком много ${(a.off * 100).toFixed(1)}%`);
        if (a.blueRatio < 1.2) problems.push(`мало голубого ${a.blueRatio.toFixed(1)}`);
      } else {
        if (a.off > 0.002) problems.push(`чужие цвета ${(a.off * 100).toFixed(2)}%`);
        if (a.blueRatio < 2.5) problems.push(`мало голубого ${a.blueRatio.toFixed(1)}`);
      }
      if (a.white > 0.01) problems.push(`пересвет ${(a.white * 100).toFixed(2)}%`);
      if (a.lit < 0.02) problems.push("пусто");
      if (d < 0.05) problems.push("кадр не меняется");
      if (s === "idle" && !(a.ring > a.center * 1.3)) problems.push(`середина не темнее кольца ${a.center.toFixed(0)}/${a.ring.toFixed(0)}`);
      check(`${renderer}: ${s} без артефактов`, !problems.length,
        problems.join(", ") || `кольцо ${a.ring.toFixed(0)}, середина ${a.center.toFixed(0)}, край ${a.border}, разница кадров ${d.toFixed(1)}`);
    }
    check(`${renderer}: без ошибок в консоли`, !errors.length, errors.slice(0, 3).join(" | "));
    await page.close();
  }
}

// ---------- 2. плавность: интервалы кадров и переходы ----------
async function smoothness(browser) {
  const { page } = await open(browser, "/lab?renderer=webgl&adaptive=0", { viewport: { width: 1280, height: 800 } });
  await sleep(1500);
  const pacing = await page.evaluate(() => new Promise((done) => {
    const times = [];
    let last = window.PlasmaCore.inspect()[0].phase.flow;
    const t0 = performance.now();
    const tick = () => {
      const f = window.PlasmaCore.inspect()[0].phase.flow;
      if (f !== last) { times.push(performance.now()); last = f; }
      if (performance.now() - t0 < 4000) requestAnimationFrame(tick); else done(times);
    };
    requestAnimationFrame(tick);
  }));
  const iv = pacing.slice(1).map((t, i) => t - pacing[i]).sort((a, b) => a - b);
  const fps = (iv.length * 1000) / (pacing[pacing.length - 1] - pacing[0]);
  const p95 = iv[Math.floor(iv.length * 0.95)], max = iv[iv.length - 1];
  check("плавность: кадры идут ровно", max < 250 && fps > 10,
    `${fps.toFixed(1)} кадров/с, 95% интервалов ≤ ${p95.toFixed(0)} мс, самый длинный ${max.toFixed(0)} мс (6 ядер на странице)`);

  // переходы: за один кадр параметр проходит не больше трети пути, фазы не прыгают
  const order = ["idle", "listening", "thinking", "speaking", "error", "idle", "executing", "processing", "idle"];
  let worst = { rel: 0 }, worstPhase = 0, worstEnergy = 0;
  for (let k = 1; k < order.length; k++) {
    const r = await page.evaluate(({ to }) => new Promise((done) => {
      const PC = window.PlasmaCore;
      const target = PC.looks[to];
      const start = PC.inspect()[0];
      PC.setState(to);
      const samples = [start];
      const t0 = performance.now();
      const tick = () => {
        const s = PC.inspect()[0];
        if (s.phase.flow !== samples[samples.length - 1].phase.flow) samples.push(s);
        if (performance.now() - t0 < 2000) requestAnimationFrame(tick); else done({ samples, target });
      };
      requestAnimationFrame(tick);
    }), { to: order[k] });
    for (let i = 1; i < r.samples.length; i++) {
      const a = r.samples[i - 1], b = r.samples[i];
      for (const key of Object.keys(r.target)) {
        const total = Math.abs(r.target[key] - r.samples[0].look[key]);
        if (total < 1e-3) continue;
        const rel = Math.abs(b.look[key] - a.look[key]) / total;
        if (rel > worst.rel) worst = { rel, key, from: order[k - 1], to: order[k] };
      }
      for (const key of ["flow", "warp", "spin", "ribbon"]) {
        let dp = Math.abs(b.phase[key] - a.phase[key]);
        dp = Math.min(dp, Math.PI * 2 - dp);
        worstPhase = Math.max(worstPhase, dp);
      }
      worstEnergy = Math.max(worstEnergy, Math.abs(b.energy - a.energy));
    }
    const end = r.samples[r.samples.length - 1].look;
    const left = Math.max(...Object.keys(r.target).map((key) => {
      const total = Math.abs(r.target[key] - r.samples[0].look[key]);
      return total < 1e-3 ? 0 : Math.abs(r.target[key] - end[key]) / total;
    }));
    if (left > 0.05) check(`переход ${order[k - 1]} → ${order[k]} доходит до конца за 2 с`, false, `осталось ${(left * 100).toFixed(0)}%`);
  }
  check("переходы между состояниями без скачков", worst.rel < 0.34 && worstPhase < 0.3 && worstEnergy < 0.4,
    `за кадр не больше ${(worst.rel * 100).toFixed(0)}% пути (${worst.key}, ${worst.from} → ${worst.to}), фаза ≤ ${worstPhase.toFixed(3)} рад, энергия ≤ ${worstEnergy.toFixed(2)}`);
  await page.close();
}

// ---------- 3. разные разрешения ----------
async function resolutions(browser) {
  const sizes = [
    ["телефон 390×844 ×3", { width: 390, height: 844 }, 3],
    ["планшет 768×1024 ×2", { width: 768, height: 1024 }, 2],
    ["ноутбук 1280×720", { width: 1280, height: 720 }, 1],
    ["Full HD 1920×1080", { width: 1920, height: 1080 }, 1],
    ["4K 3840×2160 ×1,5", { width: 2560, height: 1440 }, 1.5],
  ];
  for (const [name, viewport, dpr] of sizes) {
    const { page, errors } = await open(browser, "/lab?renderer=webgl&adaptive=0", { viewport, dpr });
    await sleep(1800);
    const info = await page.evaluate(() => {
      const out = [];
      for (const c of document.querySelectorAll("canvas.plasma-canvas")) {
        const r = c.getBoundingClientRect();
        out.push({ cw: c.width, ch: c.height, w: r.width, h: r.height });
      }
      return { out, overflow: document.documentElement.scrollWidth > innerWidth + 1, stats: window.PlasmaCore.stats() };
    });
    const skew = Math.max(...info.out.map((c) => Math.abs(c.cw / c.ch - c.w / c.h) / (c.w / c.h)));
    const a = await pixels(page, "#stage");
    const ok = !info.overflow && skew < 0.03 && !errors.length && a.lit > 0.02 && a.border <= 14;
    check(`разрешение: ${name}`, ok, `ядро ${info.stats.width}×${info.stats.height}, пропорции ±${(skew * 100).toFixed(1)}%` +
      `${info.overflow ? ", есть горизонтальная прокрутка" : ""}${errors.length ? ", ошибки: " + errors[0] : ""}`);
    await page.close();
  }
}

// ---------- 4. нагрузка на процессор ----------
async function load(browser) {
  const cases = [
    ["WebGL, одно ядро", "/lab?renderer=webgl&gallery=0&adaptive=0"],
    ["WebGL, 6 ядер (лаборатория целиком)", "/lab?renderer=webgl&adaptive=0"],
    ["canvas 2D, одно ядро", "/lab?renderer=2d&gallery=0&adaptive=0"],
    ["canvas 2D, 6 ядер", "/lab?renderer=2d&adaptive=0"],
  ];
  const out = {};
  for (const [name, path] of cases) {
    const { page } = await open(browser, path, { viewport: { width: 1280, height: 800 } });
    const cdp = await page.context().newCDPSession(page);
    await cdp.send("Performance.enable");
    await sleep(1500);
    const m = async () => Object.fromEntries((await cdp.send("Performance.getMetrics")).metrics.map((x) => [x.name, x.value]));
    const a = await m();
    const t0 = Date.now();
    await sleep(4000);
    const b = await m();
    const sec = (Date.now() - t0) / 1000;
    const st = await page.evaluate(() => window.PlasmaCore.stats());
    const cpu = ((b.TaskDuration - a.TaskDuration) / sec) * 100;
    out[name] = { cpu, fps: st.fps, cpuMs: st.cpuMs };
    check(`нагрузка: ${name}`, true, `главный поток занят ${cpu.toFixed(1)}%, ${st.fps} кадров/с, ${st.cpuMs} мс на кадр`);
    await page.close();
  }
  return out;
}

// ---------- 5. утечки памяти ----------
async function leaks(browser) {
  const { page, errors } = await open(browser, "/lab?renderer=webgl&stats=0", { viewport: { width: 1280, height: 800 } });
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Performance.enable");
  await sleep(2000);
  const snap = async () => {
    await cdp.send("HeapProfiler.collectGarbage");
    await sleep(300);
    await cdp.send("HeapProfiler.collectGarbage");
    const dom = await cdp.send("Memory.getDOMCounters");
    const heap = (await cdp.send("Performance.getMetrics")).metrics.find((x) => x.name === "JSHeapUsedSize").value;
    const st = await page.evaluate(() => window.PlasmaCore.stats());
    return { heap, nodes: dom.nodes, listeners: dom.jsEventListeners, gl: st.glContexts, canvases: st.canvases, cores: st.cores };
  };
  // разогрев: один полный круг, чтобы всё лениво созданное уже было
  await page.evaluate(async () => {
    const PC = window.PlasmaCore;
    for (const s of PC.states) { PC.setState(s); await new Promise((r) => setTimeout(r, 60)); }
    PC.setRenderer("2d"); await new Promise((r) => setTimeout(r, 200)); PC.setRenderer("webgl");
    PC.setState("idle");
  });
  await sleep(1000);
  const before = await snap();
  await page.evaluate(async () => {
    const PC = window.PlasmaCore;
    const frame = () => new Promise((r) => requestAnimationFrame(() => r()));
    for (let i = 0; i < 400; i++) { PC.setState(PC.states[i % PC.states.length]); PC.kick(0.3); if (i % 4 === 0) await frame(); }
    for (let i = 0; i < 300; i++) { PC.configure({ density: Math.random(), turbulence: Math.random(), particles: Math.random(), size: Math.random() }); if (i % 5 === 0) await frame(); }
    for (let i = 0; i < 16; i++) { PC.setRenderer(i % 2 ? "webgl" : "2d"); await frame(); await frame(); }
    PC.setRenderer("webgl");
    for (let i = 0; i < 40; i++) {                      // ядро появляется и убирается, как окна и разделы
      const el = document.createElement("div");
      el.style.cssText = "position:fixed;left:0;top:0;width:120px;height:120px";
      document.body.appendChild(el);
      const core = PC.attach(el, { state: "thinking" });
      await frame(); await frame(); await frame();
      PC.detach(core);
      el.remove();
    }
    PC.configure(PC.defaults);
    PC.setState("idle");
  });
  await sleep(1500);
  const after = await snap();
  const grow = (after.heap - before.heap) / 1048576;
  check("утечки: память JS не растёт", grow < 3, `${(before.heap / 1048576).toFixed(1)} → ${(after.heap / 1048576).toFixed(1)} МБ после 400 смен состояний, 300 настроек, 16 смен рисования и 40 подключений ядра`);
  check("утечки: узлы DOM и обработчики возвращаются", after.nodes <= before.nodes + 30 && after.listeners <= before.listeners + 5,
    `узлов ${before.nodes} → ${after.nodes}, обработчиков ${before.listeners} → ${after.listeners}`);
  check("утечки: контексты WebGL и холсты не копятся", after.gl <= before.gl && after.canvases <= before.canvases && after.cores === before.cores,
    `контекстов ${before.gl} → ${after.gl}, холстов ${before.canvases} → ${after.canvases}, ядер ${before.cores} → ${after.cores}`);
  check("утечки: без ошибок в консоли", !errors.length, errors.slice(0, 3).join(" | "));
  await page.close();
}

// ---------- 6. без WebGL и после потери контекста ----------
async function noWebGL() {
  const browser = await chromium.launch({ headless: !HEADED, args: ["--disable-webgl", "--disable-3d-apis"] });
  const { page, errors } = await open(browser, "/lab", { viewport: { width: 1200, height: 800 } });
  await sleep(2500);
  const st = await page.evaluate(() => window.PlasmaCore.stats());
  const a = await pixels(page, "#stage");
  check("без WebGL: ядро рисуется на canvas 2D", st.renderer === "2d" && a.lit > 0.02 && !errors.length,
    `причина: «${st.reason}», ${st.fps} кадров/с, ${st.cpuMs} мс на кадр${errors.length ? ", ошибки: " + errors[0] : ""}`);
  for (const s of ["thinking", "error"]) {
    await page.evaluate((s) => window.PlasmaCore.setState(s), s);
    await sleep(1500);
    const b = await pixels(page, "#stage");
    check(`без WebGL: ${s}`, b.lit > 0.02 && (s === "error" ? b.off >= 0.002 && b.off < 0.3 : b.off < 0.002) && b.border <= 14,
      `светлых точек ${(b.lit * 100).toFixed(1)}%, чужих цветов ${(b.off * 100).toFixed(2)}%, край ${b.border}`);
  }
  await browser.close();
}

async function contextLoss(browser) {
  const { page, errors } = await open(browser, "/lab?renderer=webgl&gallery=0", { viewport: { width: 1200, height: 800 } });
  await sleep(1500);
  await page.evaluate(() => document.querySelector("#stage canvas").getContext("webgl").getExtension("WEBGL_lose_context").loseContext());
  await sleep(600);
  const during = await page.evaluate(() => window.PlasmaCore.inspect()[0].mode);
  const a = await pixels(page, "#stage");
  await sleep(3800);
  const after = await page.evaluate(() => window.PlasmaCore.inspect()[0].mode);
  const b = await pixels(page, "#stage");
  check("потеря контекста WebGL: ядро не гаснет и возвращается на WebGL", during === "2d" && after === "webgl" && a.lit > 0.02 && b.lit > 0.02,
    `сразу после потери — ${during}, через 4 с — ${after}${errors.length ? ", ошибки: " + errors[0] : ""}`);
  await page.close();
}

// ---------- 7. «меньше движения» ----------
async function reducedMotion(browser) {
  const { page, errors } = await open(browser, "/lab?renderer=webgl&gallery=0", { viewport: { width: 1000, height: 700 }, reducedMotion: true });
  await sleep(1200);
  const a = await pixels(page, "#stage");
  await sleep(700);
  const b = await pixels(page, "#stage");
  await page.evaluate(() => window.PlasmaCore.setState("thinking"));
  await sleep(300);
  const c = await pixels(page, "#stage");
  check("«меньше движения»: кадр стоит и меняется только при смене состояния",
    a.lit > 0.02 && diff(a, b) < 0.05 && diff(a, c) > 0.5 && !errors.length, `без смены ${diff(a, b).toFixed(2)}, после смены ${diff(a, c).toFixed(1)}`);
  await page.close();
}

(async () => {
  console.log(`Plasma Core: проверка на ${BASE}${HEADED ? " (с окном)" : " (без окна, WebGL программный)"}\n`);
  const browser = await chromium.launch({ headless: !HEADED, args: LAUNCH });
  let loadInfo = {};
  try {
    await artifacts(browser);
    await smoothness(browser);
    await resolutions(browser);
    loadInfo = await load(browser);
    await leaks(browser);
    await contextLoss(browser);
    await reducedMotion(browser);
  } finally {
    await browser.close();
  }
  await noWebGL();
  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length} из ${results.length} проверок пройдено`);
  if (JSON_OUT) require("fs").writeFileSync(JSON_OUT, JSON.stringify({ base: BASE, headed: HEADED, results, load: loadInfo }, null, 2));
  process.exit(failed.length ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
