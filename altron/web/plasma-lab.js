/* Plasma Core Lab: параметры, состояния и проверка нагрузки. Окно Джарвиса здесь не участвует:
 * состояния переключаются только кнопками, а микрофон (по желанию) лишь подкачивает ядру энергию голоса. */
(() => {
  "use strict";

  const PC = window.PlasmaCore;
  const $ = (id) => document.getElementById(id);
  const DESC = {
    idle: "Спокойное состояние", listening: "Реакция на голос", thinking: "Обработка запроса",
    speaking: "Голосовой ответ", error: "Ошибка системы",
    processing: "Окно Джарвиса: распознаёт фразу или отправляет просьбу",
    executing: "Окно Джарвиса: выполняет команду",
  };
  const ORDER = ["idle", "listening", "thinking", "speaking", "error"];

  // Параметры в адресе — для проверок: ?renderer=2d|webgl, ?fps=60, ?state=thinking, ?gallery=0, ?adaptive=0,
  // ?stats=0 (не обновлять панель нагрузки — для замеров памяти).
  const q = new URLSearchParams(location.search);
  if (q.get("renderer")) { PC.setRenderer(q.get("renderer")); $("renderer").value = q.get("renderer"); }
  if (q.get("fps")) { PC.setFps(+q.get("fps")); $("fps").value = q.get("fps"); }
  if (q.get("adaptive") === "0") { PC.setAdaptive(false); $("adaptive").checked = false; }
  if (q.get("gallery") === "0") { $("gallery").hidden = true; $("galleryToggle").checked = false; }

  // Тема — та же, что выбрана в окне Джарвиса (?theme= — для проверок).
  const theme = q.get("theme") || (() => { try { return localStorage.getItem("altron.theme"); } catch { return null; } })();
  const t = theme === "altron" ? "altron" : "jarvis";
  document.documentElement.dataset.theme = t;
  if (PC.setPalette) PC.setPalette(t, { instant: true });
  document.querySelector(".lab-title .mark").textContent = t === "altron" ? "ALTRON" : "JARVIS";

  PC.attach($("stage"), { quality: "high" });
  for (const el of document.querySelectorAll("[data-preview]")) PC.attach(el, { state: el.dataset.preview, quality: "medium" });

  // ---------- состояния ----------
  const stateButtons = [...document.querySelectorAll(".st[data-state]")];
  function setState(s) {
    PC.setState(s);
    for (const b of stateButtons) b.setAttribute("aria-checked", String(b.dataset.state === s));
    $("stateDesc").textContent = DESC[s] || s;
  }
  for (const b of stateButtons) b.addEventListener("click", () => { stopCycle(); setState(b.dataset.state); });
  setState(PC.states.includes(q.get("state")) ? q.get("state") : "idle");

  // ---------- параметры ----------
  const sliders = [...document.querySelectorAll("#sliders input[type=range]")];
  function showParams() {
    const p = PC.params;
    for (const s of sliders) {
      s.value = Math.round(p[s.dataset.param] * 100);
      s.nextElementSibling.textContent = s.value;
    }
  }
  for (const s of sliders) {
    s.addEventListener("input", () => {
      PC.configure({ [s.dataset.param]: s.value / 100 });
      s.nextElementSibling.textContent = s.value;
      $("applyNote").textContent = "";
    });
  }
  showParams();
  $("reset").addEventListener("click", () => { PC.configure(PC.defaults); showParams(); $("applyNote").textContent = ""; });
  $("apply").addEventListener("click", () => {
    $("applyNote").textContent = PC.save()
      ? "Сохранено. Окно Джарвиса в этом браузере возьмёт эти параметры (если оно открыто — сразу)."
      : "Не удалось сохранить: браузер не даёт писать в localStorage.";
  });

  // ---------- проверка ----------
  $("kick").addEventListener("click", () => PC.kick(0.6));
  $("renderer").addEventListener("change", (e) => PC.setRenderer(e.target.value));
  $("fps").addEventListener("change", (e) => PC.setFps(+e.target.value));
  $("adaptive").addEventListener("change", (e) => PC.setAdaptive(e.target.checked));
  $("galleryToggle").addEventListener("change", (e) => { $("gallery").hidden = !e.target.checked; });

  let cycleTimer = 0;
  function stopCycle() {
    if (!cycleTimer) return;
    clearInterval(cycleTimer);
    cycleTimer = 0;
    $("cycle").setAttribute("aria-pressed", "false");
  }
  $("cycle").addEventListener("click", () => {
    if (cycleTimer) return stopCycle();
    $("cycle").setAttribute("aria-pressed", "true");
    let i = Math.max(0, ORDER.indexOf(PC.state));
    cycleTimer = setInterval(() => { i = (i + 1) % ORDER.length; setState(ORDER[i]); }, 2500);
  });

  // Микрофон: громкость голоса — в энергию ядра. Звук никуда не отправляется и не записывается.
  const mic = { stream: null, ctx: null, raf: 0 };
  async function micOn() {
    try {
      mic.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch (err) {
      $("mic").setAttribute("aria-pressed", "false");
      $("applyNote").textContent = "Микрофон недоступен: " + (err && err.message ? err.message : err);
      return;
    }
    mic.ctx = new (window.AudioContext || window.webkitAudioContext)();
    const src = mic.ctx.createMediaStreamSource(mic.stream);
    const an = mic.ctx.createAnalyser();
    an.fftSize = 1024;
    src.connect(an);
    const data = new Float32Array(an.fftSize);
    const tick = () => {
      an.getFloatTimeDomainData(data);
      let sum = 0;
      for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
      const rms = Math.sqrt(sum / data.length);
      if (rms > 0.012) PC.kick(Math.min(0.35, rms * 3));
      mic.raf = requestAnimationFrame(tick);
    };
    tick();
    $("mic").setAttribute("aria-pressed", "true");
  }
  function micOff() {
    cancelAnimationFrame(mic.raf);
    if (mic.stream) mic.stream.getTracks().forEach((t) => t.stop());
    if (mic.ctx) mic.ctx.close();
    mic.stream = mic.ctx = null;
    $("mic").setAttribute("aria-pressed", "false");
  }
  $("mic").addEventListener("click", () => (mic.stream ? micOff() : micOn()));

  document.addEventListener("keydown", (e) => {
    if (e.target.closest("input, select, textarea") || e.ctrlKey || e.metaKey || e.altKey) return;
    const n = Number(e.key);
    if (n >= 1 && n <= ORDER.length) { stopCycle(); setState(ORDER[n - 1]); }
    else if (e.key === " ") { e.preventDefault(); PC.kick(0.6); }
  });

  // ---------- нагрузка ----------
  const NAMES = { webgl: "WebGL", "2d": "canvas 2D" };
  function showStats() {
    const s = PC.stats();
    $("rendererBadge").textContent = NAMES[s.renderer] + (s.precision ? " · " + s.precision : "");
    $("rendererBadge").classList.toggle("warn", s.renderer === "2d");
    $("rendererBadge").title = s.reason ? "Без WebGL: " + s.reason : "Чем рисуется ядро";
    $("fpsBadge").textContent = (s.fps ? s.fps.toFixed(0) : "—") + " FPS";
    const rows = [
      ["Рисует", NAMES[s.renderer] + (s.reason && s.renderer === "2d" ? " (" + s.reason + ")" : "")],
      ["Кадров в секунду", s.fps.toFixed(1)],
      ["Время кадра на процессоре", s.cpuMs.toFixed(2) + " мс"],
      ["Разрешение главного ядра", `${s.width} × ${s.height}`],
      ["Масштаб разрешения", Math.round(s.scale * 100) + " %"],
      ["Ядер на экране", `${s.visible} из ${s.cores}`],
      ["Частиц", String(s.particles)],
      ["Объектов WebGL", String(s.glObjects)],
    ];
    if (performance.memory) rows.push(["Память JS", (performance.memory.usedJSHeapSize / 1048576).toFixed(1) + " МБ"]);
    if (s.reducedMotion) rows.push(["Движение", "система просит меньше движения — один кадр на изменение"]);
    $("stats").replaceChildren(...rows.flatMap(([k, v]) => {
      const dt = document.createElement("dt"), dd = document.createElement("dd");
      dt.textContent = k; dd.textContent = v;
      return [dt, dd];
    }));
  }
  showStats();
  if (q.get("stats") !== "0") setInterval(() => { if (!document.hidden) showStats(); }, 500);
})();
