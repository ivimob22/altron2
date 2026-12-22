/* Виджет «Ядро поверх окон»: повторяет состояние Джарвиса и передаёт ему нажатия.
 *
 * Сам виджет ничего не слушает и не говорит. Состояние приходит событиями core от главного окна
 * (или от Джарвиса в браузере): app.js → /api/app/core → /api/events. Нажатия уходят в altron/widget.py
 * (window.pywebview.api), а выполняет их главное окно.
 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const html = document.documentElement;
  const stage = $("stage"), caption = $("caption"), micBtn = $("micBtn");
  const core = window.PlasmaCore;
  const native = () => (window.pywebview && window.pywebview.api) || null;
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;

  const now = { state: "idle", label: "", mic: false };
  const confirms = new Set();       // вопросы «Разрешить?», на которые ещё не ответили
  let reminder = "", reminderTimer = 0;

  // ---------- вид ----------
  function applyLook() {
    let theme = null, perf = null;
    try { theme = localStorage.getItem("altron.theme"); perf = localStorage.getItem("altron.perf"); } catch {}
    html.dataset.theme = theme === "altron" ? "altron" : "jarvis";
    core.setPalette(html.dataset.theme);
    core.setFps(perf === "economy" ? 20 : 30);
    // размер сферы настраивается в лаборатории — стекло под ней того же размера (как radius в plasma-core.js)
    stage.style.setProperty("--sphere", Math.max(25, Math.min(90, 38 + 42 * core.params.size)) + "%");
  }
  applyLook();
  core.attach($("orb"));
  window.addEventListener("storage", () => setTimeout(applyLook, 0));

  function render() {
    core.setState(now.state);
    html.dataset.state = now.state;
    html.dataset.mic = now.mic ? "1" : "0";
    html.dataset.notice = confirms.size ? "confirm" : reminder ? "reminder" : "";
    micBtn.setAttribute("aria-pressed", String(!!now.mic));
    micBtn.title = now.mic ? "Выключить микрофон" : "Слушать постоянно";
    const text = confirms.size ? "нужен ваш ответ" : reminder || (now.state === "idle" ? "" : now.label);
    caption.textContent = text;
    caption.hidden = !text;
  }

  // Всплеск (слово, громкость голоса) — ядру и кольцу. Кольцо гаснет само, цикл живёт только на время всплеска.
  let energy = 0, raf = 0, last = 0;
  function kick(v) {
    core.kick(v);
    if (still) return;
    energy = Math.min(1, energy + v * 1.6);
    if (!raf) { last = performance.now(); raf = requestAnimationFrame(fade); }
  }
  function fade(t) {
    energy *= Math.exp(-Math.max(0, t - last) / 220);
    last = t;
    if (energy < 0.01) energy = 0;
    stage.style.setProperty("--e", energy.toFixed(3));
    raf = energy ? requestAnimationFrame(fade) : 0;
  }

  // ---------- что делает Джарвис ----------
  const get = (path) => fetch(path).then((r) => (r.ok ? r.json() : Promise.reject(new Error(r.status))));

  function onEvent(ev) {
    if (ev.type === "core") {
      if (ev.kick) kick(ev.kick);
      if (ev.state === undefined && ev.label === undefined && ev.mic === undefined) return;
      for (const k of ["state", "label", "mic"]) if (ev[k] !== undefined) now[k] = ev[k];
    } else if (ev.type === "confirm") { confirms.add(ev.id); kick(0.8); }
    else if (ev.type === "confirm_done") confirms.delete(ev.id);
    else if (ev.type === "reminder") {
      reminder = "⏰ " + (ev.text || "напоминание");
      clearTimeout(reminderTimer);
      reminderTimer = setTimeout(() => { reminder = ""; render(); }, 12000);
      kick(1);
    } else return;
    render();
  }

  const es = new EventSource("/api/events?widget=1");
  es.onmessage = (m) => { try { onEvent(JSON.parse(m.data)); } catch (e) { console.warn("виджет:", e); } };
  // При каждом подключении — полная картина: пока связи не было, события могли пройти мимо.
  es.onopen = () => {
    get("/api/widget").then((w) => { Object.assign(now, w.core); render(); }).catch(() => {});
    get("/api/confirm").then((list) => { confirms.clear(); for (const c of list) confirms.add(c.id); render(); }).catch(() => {});
  };

  // ---------- мышь ----------
  const act = (name) => { const a = native(); if (a) a.action(name); };

  let press = 0, lastPress = 0, grab = [0, 0];
  const spot = (e) => [e.clientX * devicePixelRatio, e.clientY * devicePixelRatio];   // точка окна в пикселях экрана
  stage.addEventListener("pointerdown", async (e) => {
    if (e.button !== 0 || e.target.closest("button")) return;
    const a = native();
    if (!a) return;
    press = lastPress = Math.max(Date.now(), lastPress + 1);
    grab = spot(e);
    try { stage.setPointerCapture(e.pointerId); } catch {}
    html.classList.add("held");
    let moved = true;
    try { moved = (await a.drag(press, ...grab)).moved; } catch (err) { console.warn("виджет:", err); }
    html.classList.remove("held");
    if (moved) return;
    kick(0.6);                                  // отклик сразу, не дожидаясь Джарвиса
    act(confirms.size ? "open" : "talk");       // разрешить что-то можно только в главном окне
  });
  function letGo(e) {
    if (!press) return;
    const a = native();
    if (a) a.release(press, ...(e.type === "pointerup" ? spot(e) : grab));   // у остальных событий нет места
    press = 0;
  }
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) stage.addEventListener(type, letGo);

  micBtn.addEventListener("click", () => act("mic"));
  $("openBtn").addEventListener("click", () => act("open"));
  $("offBtn").addEventListener("click", () => act("off"));

  let wheelAt = 0;
  stage.addEventListener("wheel", (e) => {
    e.preventDefault();
    const a = native();
    if (!a || !e.deltaY || Date.now() - wheelAt < 250) return;
    wheelAt = Date.now();
    a.resize(e.deltaY < 0 ? 1 : -1);
  }, { passive: false });
  document.addEventListener("contextmenu", (e) => e.preventDefault());

  render();
  window.JarvisWidget = { now, render };        // для проверок
  document.body.dataset.ready = "1";
})();
