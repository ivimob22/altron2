/* Джарвис 2.3 — разделы окна: главная панель с виджетами, «Документы», «Память» (факты, граф, проверка,
 * копии), «Зрение» (снимок экрана только по кнопке, просмотр и область до отправки), карточки «Сохранить
 * в память?» и подтверждение снимка. Пользуется окном из app.js через window.Jarvis.
 */
(() => {
  "use strict";
  const J = window.Jarvis;
  if (!J) return;
  const $ = (id) => document.getElementById(id);
  const enc = encodeURIComponent;

  // ---------- мелочи ----------
  function el(tag, props, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") n.addEventListener(k.slice(2), v);
      else if (k === "dataset") Object.assign(n.dataset, v);
      else if (k in n && typeof v !== "string") n[k] = v;
      else if (k in n && ["value", "title", "type", "placeholder", "href", "name"].includes(k)) n[k] = v;
      else n.setAttribute(k, v === true ? "" : v);
    }
    for (const c of kids.flat()) if (c != null && c !== false) n.append(c.nodeType ? c : String(c));
    return n;
  }
  const btn = (text, onclick, cls = "btn", title = "") => el("button", { type: "button", class: cls, text, onclick, title: title || null });
  // Кнопка-значок: SVG из набора index.html, подпись — во всплывающей подсказке и для экранного диктора.
  const ibtn = (name, onclick, cls = "", title = "") => {
    const b = el("button", { type: "button", class: cls, onclick, title: title || null, "aria-label": title || null });
    b.innerHTML = J.icon(name);
    return b;
  };
  const MONTHS = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
  function fmtDate(iso, withTime = true) {
    if (!iso) return "";
    const d = new Date(iso.length === 10 ? iso + "T00:00:00" : iso);
    if (isNaN(d)) return iso;
    const today = new Date();
    const same = d.toDateString() === today.toDateString();
    const t = d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
    if (same && withTime && iso.length > 10) return "сегодня, " + t;
    return `${d.getDate()} ${MONTHS[d.getMonth()]}${d.getFullYear() !== today.getFullYear() ? " " + d.getFullYear() : ""}` +
      (withTime && iso.length > 10 ? ", " + t : "");
  }
  function fmtSize(n) {
    if (n == null) return "";
    if (n < 1024) return n + " Б";
    if (n < 2 ** 20) return Math.round(n / 1024) + " КБ";
    return (n / 2 ** 20).toFixed(1).replace(".", ",") + " МБ";
  }
  const isoDate = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  async function del(path) {
    const res = await fetch(path, { method: "DELETE" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `ошибка ${res.status}`);
    return data;
  }
  async function patch(path, body) {
    const res = await fetch(path, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `ошибка ${res.status}`);
    return data;
  }
  async function upload(path, file) {
    const res = await fetch(path, { method: "POST", headers: { "Content-Type": file.type || "application/octet-stream" }, body: file });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `ошибка ${res.status}`);
    return data;
  }
  const fail = (what) => (e) => J.toast(`${what}: ${e.message}`);
  J.ui = { el, btn, ibtn, del, patch, fmtDate, fail };      // для minibrain.js

  // ================= тема =================
  let themeTimer = null;
  function applyTheme(theme) {
    const t = theme === "altron" ? "altron" : "jarvis";
    const html = document.documentElement;
    if (html.dataset.theme !== t && document.body.dataset.ready) {      // плавная смена цветов, только при переключении
      html.classList.add("theme-switching");
      clearTimeout(themeTimer);
      themeTimer = setTimeout(() => html.classList.remove("theme-switching"), 650);
    }
    html.dataset.theme = t;
    if (J.core.setPalette) J.core.setPalette(t);
    try { localStorage.setItem("altron.theme", t); } catch {}
    $("homeLogo").textContent = t === "altron" ? "ALTRON" : (J.els.assistantName.textContent || "Джарвис").toUpperCase();
    document.querySelector('meta[name="theme-color"]').content = t === "altron" ? "#040404" : "#02060c";
    J.emit("theme", t);
  }
  applyTheme(localStorage.getItem("altron.theme") || "jarvis");

  // ================= главная панель =================
  const dash = { layout: null, titles: {}, header: null, data: {}, editing: false, drag: null, loading: false };
  const PC_IDS = ["pc", "cpu", "ram", "vram"];
  const home = $("home"), grid = $("widgets");

  async function loadDashboard() {
    const r = await J.api("/api/dashboard");
    dash.titles = Object.fromEntries(Object.entries(r.widgets || {}).map(([k, v]) => [k, v.title]));
    dash.header = r.header;
    setLayout(r.layout);
    await refreshData();
  }
  function setLayout(layout) {
    dash.layout = layout;
    applyTheme(layout.theme);
    home.classList.toggle("compact", layout.mode === "compact");
    $("homeMode").value = layout.mode;
    $("homeTheme").value = layout.theme;
    const add = $("homeAdd");
    add.innerHTML = "";
    const hidden = layout.widgets.filter((w) => w.hidden);
    add.append(el("option", { value: "", text: hidden.length ? "— скрытые виджеты —" : "— все виджеты на панели —" }));
    for (const w of hidden) add.append(el("option", { value: w.id, text: dash.titles[w.id] || w.id }));
    add.disabled = !hidden.length;
    renderWidgets();
  }
  async function saveLayout() {
    try {
      const r = await J.postJSON("/api/dashboard/layout", { mode: dash.layout.mode, theme: dash.layout.theme, widgets: dash.layout.widgets });
      setLayout(r.layout);
    } catch (e) { J.toast("Раскладка не сохранилась: " + e.message); }
  }
  const visibleIds = () => (dash.layout ? dash.layout.widgets.filter((w) => !w.hidden).map((w) => w.id) : []);

  async function refreshData(ids) {
    if (!dash.layout || dash.loading && !ids) return;
    const vis = visibleIds();
    const want = (ids || vis).filter((i) => vis.includes(i));
    if (!want.length) { renderHeader(); return; }
    if (!ids) dash.loading = true;
    try {
      const r = await J.api("/api/dashboard/data?ids=" + want.join(","));
      dash.header = r.header;
      Object.assign(dash.data, r.data);
      for (const id of want) renderBody(id);
    } catch (e) {
      $("homeHint").textContent = "Данные панели не загрузились: " + e.message;
    } finally { if (!ids) dash.loading = false; }
    renderHeader();
  }

  function greetingNow() {
    const h = new Date().getHours();
    return h >= 5 && h < 12 ? "Доброе утро" : h >= 12 && h < 18 ? "Добрый день" : h >= 18 && h < 23 ? "Добрый вечер" : "Доброй ночи";
  }
  function renderClock() {
    const d = new Date();
    $("homeClock").textContent = d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
    $("homeDate").textContent = d.toLocaleDateString("ru-RU", { weekday: "long", day: "numeric", month: "long" });
  }
  function renderHeader() {
    const h = dash.header || {};
    $("homeGreeting").textContent = greetingNow() + (h.name ? ", " + h.name : "");
    const model = $("homeModel");
    model.textContent = h.brain ? `ИИ: ${h.brain_name}${h.model ? " · " + h.model : ""}` : "ИИ: не подключён";
    model.dataset.kind = h.brain ? "on" : "bad";
    model.title = h.note || "Кто отвечает";
    const sys = $("homeSys");
    const pc = dash.data.pc;
    const linkOk = J.els.linkChip.dataset.on === "1";
    if (!linkOk) { sys.textContent = "Система: нет связи с Джарвисом"; sys.dataset.kind = "bad"; }
    else if (pc && !pc.error && (pc.warnings || []).length) { sys.textContent = pc.warnings[0]; sys.dataset.kind = "busy"; }
    else if (pc && !pc.error) {
      const bits = [pc.cpu ? `ЦП ${Math.round(pc.cpu.percent)}%` : "", pc.ram ? `ОЗУ ${Math.round(pc.ram.percent)}%` : "",
        pc.vram && pc.vram.percent != null ? `VRAM ${Math.round(pc.vram.percent)}%` : ""].filter(Boolean);
      sys.textContent = "Система: в норме" + (bits.length ? " · " + bits.join(" · ") : ""); sys.dataset.kind = "on";
    } else { sys.textContent = "Система: на связи"; sys.dataset.kind = "on"; }
    const mode = J.voiceMode();
    $("homeHint").textContent = mode === "wake" ? "Скажите «Джарвис, …» — включите микрофон вверху — или нажмите кнопку микрофона в строке команды."
      : mode === "dialog" ? "Режим диалога: включите микрофон вверху и говорите без имени." : "Нажмите кнопку микрофона в строке команды (Alt+V) и произнесите просьбу.";
  }

  const WIDGET_ICON = { weather: "weather", reminders: "bell", tasks: "tasks", chats: "chat", documents: "docs",
                        pc: "monitor", cpu: "chip", ram: "ram", vram: "gpu", model: "ai" };
  let widgetsShown = false;           // плавное появление карточек — только при первом показе панели
  function renderWidgets() {
    grid.innerHTML = "";
    let n = 0;
    for (const w of dash.layout.widgets) {
      if (w.hidden) continue;
      const card = el("section", { class: "widget" + (widgetsShown ? "" : " enter"), dataset: { id: w.id, size: w.size }, "aria-label": dash.titles[w.id] || w.id });
      card.style.setProperty("--i", n++);
      const tools = el("div", { class: "w-tools" },
        btn("◀", () => moveWidget(w.id, -1), "", "Раньше"),
        btn("▶", () => moveWidget(w.id, 1), "", "Позже"),
        ...["s", "m", "l"].map((sz) => el("button", { type: "button", text: sz.toUpperCase(), "aria-pressed": String(w.size === sz),
          title: { s: "Маленький", m: "Средний", l: "Во всю ширину" }[sz], onclick: () => { w.size = sz; saveLayout(); } })),
        ibtn("close", () => { w.hidden = true; saveLayout(); }, "", "Скрыть"));
      const head = el("div", { class: "widget-head" }, el("h4", { text: dash.titles[w.id] || w.id }), tools);
      head.insertAdjacentHTML("afterbegin", J.icon(WIDGET_ICON[w.id] || "info"));
      card.append(head, el("div", { class: "widget-body" }));
      card.draggable = dash.editing;
      card.addEventListener("dragstart", (e) => { dash.drag = w.id; card.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", w.id); });
      card.addEventListener("dragend", () => { dash.drag = null; card.classList.remove("dragging"); for (const c of grid.children) c.classList.remove("drop-before"); });
      card.addEventListener("dragover", (e) => { if (!dash.drag || dash.drag === w.id) return; e.preventDefault(); card.classList.add("drop-before"); });
      card.addEventListener("dragleave", () => card.classList.remove("drop-before"));
      card.addEventListener("drop", (e) => { e.preventDefault(); card.classList.remove("drop-before"); if (dash.drag) dropBefore(dash.drag, w.id); });
      grid.append(card);
      renderBody(w.id);
    }
    if (!grid.children.length) grid.append(el("p", { class: "muted small", text: "Все виджеты скрыты — «Настроить панель» → «Добавить»." }));
    if (n) setTimeout(() => { widgetsShown = true; }, 50);
  }
  function moveWidget(id, dir) {
    const list = dash.layout.widgets, vis = list.filter((w) => !w.hidden);
    const i = vis.findIndex((w) => w.id === id), j = i + dir;
    if (j < 0 || j >= vis.length) return;
    const a = list.indexOf(vis[i]), b = list.indexOf(vis[j]);
    [list[a], list[b]] = [list[b], list[a]];
    saveLayout();
  }
  function dropBefore(id, target) {
    const list = dash.layout.widgets;
    const item = list.splice(list.findIndex((w) => w.id === id), 1)[0];
    list.splice(list.findIndex((w) => w.id === target), 0, item);
    saveLayout();
  }

  function body(id) { const c = grid.querySelector(`.widget[data-id="${id}"] .widget-body`); return c; }
  function renderBody(id) {
    const b = body(id);
    if (!b) return;
    const d = dash.data[id];
    // Показатели ПК обновляются на месте: цифры и графики сдвигаются, карточка не перерисовывается.
    if (d && !d.error && LIVE[id] && b.dataset.live === "1") { LIVE[id](b, d); return; }
    b.innerHTML = "";
    delete b.dataset.live;
    if (!d) {
      b.setAttribute("aria-busy", "true");
      b.append(el("div", { class: "skel", style: "width:62%" }), el("div", { class: "skel", style: "width:88%" }), el("div", { class: "skel", style: "width:45%" }));
      return;
    }
    b.removeAttribute("aria-busy");
    if (d.error) {
      b.append(el("p", { class: "w-err", text: d.error }));
      if (id === "weather" && d.need_city) b.append(cityForm());
      return;
    }
    (WIDGET_RENDER[id] || (() => {}))(b, d);
    if (LIVE[id]) { b.dataset.live = "1"; LIVE[id](b, d); }
  }
  function cityForm() {
    const input = el("input", { placeholder: "Ваш город", maxLength: 80, "aria-label": "Город" });
    return el("form", { class: "row-form", onsubmit: async (e) => {
      e.preventDefault();
      if (!input.value.trim()) return;
      try { await J.postJSON("/api/profile", { city: input.value.trim() }); refreshData(["weather"]); } catch (err) { J.toast("Не сохранилось: " + err.message); }
    } }, input, el("button", { class: "btn", type: "submit", text: "Сохранить" }));
  }
  const emptyLine = (text) => el("p", { class: "w-err", text });
  const pct = (v) => (v == null ? "—" : Math.round(v) + "%");
  const WIDGET_RENDER = {
    weather(b, d) {
      const c = d.current || {};
      b.append(el("div", { class: "muted small", text: d.place }),
        el("div", { class: "big", text: c.temp == null ? "—" : `${Math.round(c.temp)}°` }),
        el("div", { text: `${c.text || ""}${c.feels != null ? `, ощущается как ${Math.round(c.feels)}°` : ""}` }),
        el("div", { class: "muted small", text: [c.wind != null ? `ветер ${c.wind} м/с` : "", c.humidity != null ? `влажность ${c.humidity}%` : ""].filter(Boolean).join(" · ") }));
      const days = el("div", { class: "days" });
      for (const day of (d.days || []).slice(0, 3)) {
        const dt = new Date(day.date + "T12:00:00");
        days.append(el("div", {}, el("b", { text: dt.toLocaleDateString("ru-RU", { weekday: "short" }) }), " ",
          `${Math.round(day.min)}…${Math.round(day.max)}°`, el("br"), day.text || "", day.rain != null ? ` · осадки ${day.rain}%` : ""));
      }
      b.append(days);
    },
    reminders(b, d) {
      if (!d.items.length) { b.append(emptyLine("Напоминаний нет. Скажите: «напомни завтра в 9 позвонить врачу».")); return; }
      const ul = el("ul");
      for (const r of d.items) {
        ul.append(el("li", {}, el("span", { class: "when", text: fmtDate(r.due) }), el("span", { class: "grow", text: r.text + (r.repeat !== "none" ? " · повтор" : ""), title: r.text }),
          ibtn("close", async () => { try { await del(`/api/reminders/${r.id}`); refreshData(["reminders"]); } catch (e) { fail("Не удалилось")(e); } }, "x", "Удалить напоминание")));
      }
      b.append(ul);
      if (d.total > d.items.length) b.append(el("div", { class: "muted small", text: `и ещё ${d.total - d.items.length}` }));
    },
    tasks(b, d) {
      const ul = el("ul");
      for (const t of d.items) {
        const box = el("input", { type: "checkbox", title: "Сделано", "aria-label": "Сделано: " + t.text });
        box.addEventListener("change", async () => { try { await patch(`/api/tasks/${t.id}`, { done: true }); refreshData(["tasks"]); } catch (e) { fail("Не получилось")(e); } });
        ul.append(el("li", {}, box, el("span", { class: "grow" + (t.priority === 2 ? " prio" : ""), text: t.text, title: t.priority === 2 ? "Важно: " + t.text : t.text }),
          t.due ? el("span", { class: "when", text: fmtDate(t.due, false) }) : null,
          ibtn("close", async () => { try { await del(`/api/tasks/${t.id}`); refreshData(["tasks"]); } catch (e) { fail("Не удалилось")(e); } }, "x", "Удалить задачу")));
      }
      if (!d.items.length) b.append(emptyLine("Задач нет."));
      else b.append(ul);
      const input = el("input", { placeholder: "Новая задача", maxLength: 500, "aria-label": "Новая задача" });
      b.append(el("form", { class: "row-form", onsubmit: async (e) => {
        e.preventDefault();
        if (!input.value.trim()) return;
        try { await J.postJSON("/api/tasks", { text: input.value.trim() }); input.value = ""; refreshData(["tasks"]); } catch (err) { fail("Не добавилось")(err); }
      } }, input, (() => { const b = el("button", { class: "btn", type: "submit", title: "Добавить задачу", "aria-label": "Добавить задачу" }); b.innerHTML = J.icon("plus"); return b; })()));
    },
    chats(b, d) {
      if (!d.items.length) { b.append(emptyLine("Разговоров ещё не было.")); return; }
      const ul = el("ul");
      for (const c of d.items) {
        ul.append(el("li", {}, el("button", { type: "button", class: "link grow", text: c.title, title: c.title,
          onclick: () => { J.openChat(c.id); J.showView("chat"); } }), el("span", { class: "when", text: fmtDate(c.updated) })));
      }
      b.append(ul);
    },
    documents(b, d) {
      const ul = el("ul");
      for (const x of d.items) {
        ul.append(el("li", {}, el("span", { class: "fmt", dataset: { ext: (x.ext || "").replace(".", "").toLowerCase() }, text: (x.ext || "").replace(".", "").toUpperCase() }),
          el("button", { type: "button", class: "link grow", text: x.name, title: x.path, onclick: () => openDocs(x.path) }),
          el("span", { class: "when", text: fmtDate(x.opened > x.mtime ? x.opened : x.mtime) })));
      }
      if (!d.items.length) b.append(emptyLine("В рабочей папке пока нет документов."));
      else b.append(ul);
      b.append(el("div", { class: "row-form" }, btn("Все документы", () => J.openSection("docs"), "btn ghost small-btn")));
    },
    pc(b, d) {
      b.append(el("div", { class: "w-meters" }), el("div", { class: "w-extra" }));
    },
    cpu: bigStat, ram: bigStat, vram: bigStat,
    model(b, d) {
      if (!d.brain) { b.append(emptyLine(d.note || "Мозг не подключён."), btn("Подключить", () => J.openSection("ai"), "btn primary small-btn")); return; }
      b.append(el("div", { class: "big", style: "font-size:22px", text: d.brain_name }), el("div", { class: "muted small", text: d.model || "" }));
      if (d.ollama && d.ollama.message) b.append(el("div", { class: "small", text: d.ollama.message }));
      if (d.note) b.append(el("div", { class: "muted small", text: d.note }));
      b.append(el("div", { class: "row-form" }, btn("Настроить", () => J.openSection("ai"), "btn ghost small-btn")));
    },
  };

  // Большое число + подпись + мини-график за последние ~3 минуты (замер раз в 5 с).
  function bigStat(b) {
    b.append(el("div", { class: "big" }), el("div", { class: "muted small sub" }));
    b.insertAdjacentHTML("beforeend", `<svg class="spark" viewBox="0 0 100 30" preserveAspectRatio="none" aria-hidden="true"></svg>`);
  }
  function setBig(b, key, v, sub) {
    const p = v == null ? null : Math.max(0, Math.min(100, v));
    b.querySelector(".big").textContent = pct(p);
    b.querySelector(".sub").textContent = sub;
    b.dataset.level = p > 90 ? "hot" : p > 70 ? "warm" : "ok";
    b.querySelector(".spark").innerHTML = J.sparkSvg(J.pushHist(key, p || 0));
  }
  const LIVE = {
    pc(b, d) {
      const box = b.querySelector(".w-meters"), extra = b.querySelector(".w-extra");
      for (const m of box.querySelectorAll(".meter")) delete m.dataset.seen;
      if (d.cpu) J.liveMeter(box, "w-cpu", "Процессор", d.cpu.percent, pct(d.cpu.percent));
      if (d.ram) J.liveMeter(box, "w-ram", "Память", d.ram.percent, `${J.GB(d.ram.used)} / ${J.GB(d.ram.total)} ГБ`);
      if (d.vram) J.liveMeter(box, "w-vram", "Видеопамять", d.vram.percent, `${J.GB(d.vram.used)} / ${J.GB(d.vram.total)} ГБ`);
      for (const m of box.querySelectorAll(".meter:not([data-seen])")) m.remove();
      extra.innerHTML = "";
      if (!d.cpu && !d.ram) extra.append(emptyLine("Нет пакета psutil — процессор и память не видны."));
      for (const w of d.warnings || []) extra.append(el("div", { class: "warn small", text: w }));
      if ((d.models || []).length) extra.append(el("div", { class: "muted small", text: "В памяти: " + d.models.map((m) => `${m.name} (${m.gpu_percent ?? 100}% в видеокарте)`).join(", ") }));
    },
    cpu(b, d) { if (d.cpu) setBig(b, "w-cpu-big", d.cpu.percent, `${d.cpu.threads || "?"} потоков`); },
    ram(b, d) { if (d.ram) setBig(b, "w-ram-big", d.ram.percent, `${J.GB(d.ram.used)} из ${J.GB(d.ram.total)} ГБ`); },
    vram(b, d) {
      if (d.vram) setBig(b, "w-vram-big", d.vram.percent,
        `${J.GB(d.vram.used)} из ${J.GB(d.vram.total)} ГБ · ${d.vram.name}${d.vram.load != null ? ` · загрузка ${Math.round(d.vram.load)}%` : ""}`);
    },
  };

  // панель: настройка, быстрая команда, голос
  $("homeEdit").addEventListener("click", () => {
    dash.editing = !dash.editing;
    home.classList.toggle("editing", dash.editing);
    $("homeEdit").setAttribute("aria-pressed", String(dash.editing));
    $("homeEdit").innerHTML = J.icon(dash.editing ? "check" : "edit") + (dash.editing ? " Готово" : " Настроить панель");
    $("homeEditBar").hidden = !dash.editing;
    for (const c of grid.querySelectorAll(".widget")) c.draggable = dash.editing;
  });
  $("homeMode").addEventListener("change", (e) => { dash.layout.mode = e.target.value; saveLayout(); });
  $("homeTheme").addEventListener("change", (e) => { dash.layout.theme = e.target.value; applyTheme(e.target.value); saveLayout(); });
  $("homeAdd").addEventListener("change", (e) => {
    const w = dash.layout.widgets.find((x) => x.id === e.target.value);
    if (!w) return;
    w.hidden = false;
    saveLayout().then(() => refreshData([w.id]));
  });
  $("homeReset").addEventListener("click", async () => {
    if (!(await J.ask("Вернуть панель как было: все виджеты, порядок и размер по умолчанию?"))) return;
    try { setLayout((await J.postJSON("/api/dashboard/reset", {})).layout); refreshData(); } catch (e) { fail("Не получилось")(e); }
  });
  $("quickForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const t = $("quickInput").value.trim();
    if (!t || J.waitAnswer()) return;
    $("quickInput").value = "";
    J.send(t);
  });
  $("homeVoice").addEventListener("click", () => J.pushToTalk());
  $("homeOrb").addEventListener("click", () => J.stopSpeaking());
  new MutationObserver(() => $("homeVoice").classList.toggle("recording", J.els.pushToTalk.classList.contains("recording")))
    .observe(J.els.pushToTalk, { attributes: true, attributeFilter: ["class"] });

  // обновление: часы — каждую секунду, состояние ПК — раз в 5 с, остальное — раз в минуту и по событиям;
  // только пока главная на экране и окно не свёрнуто
  const homeShown = () => J.state.view === "home" && !document.hidden;
  setInterval(renderClock, 1000);
  renderClock();
  setInterval(() => { if (homeShown()) refreshData(PC_IDS); }, 5000);
  setInterval(() => { if (homeShown()) refreshData(); }, 60000);
  J.on("view", (v) => { if (v === "home") refreshData(); });
  J.on("dashboard", (ev) => refreshData(ev.what === "tasks" ? ["tasks"] : ev.what === "reminders" ? ["reminders"] : undefined));
  J.on("documents_changed", () => { refreshData(["documents"]); if (docsDlg.open) loadDocs().catch(() => {}); });
  J.on("reminder", () => refreshData(["reminders"]));
  J.on("answered", () => refreshData(["chats", "tasks", "reminders"]));
  document.addEventListener("visibilitychange", () => { if (homeShown()) refreshData(); });

  // ================= документы =================
  const docsDlg = $("docsDialog");
  const docs = { info: null, current: "", selected: new Set() };
  const ACTIONS = { open: "открыт", search: "поиск", create: "создан", edit: "изменён", delete: "удалён в корзину", upload: "добавлен",
                    read: "прочитан", index: "проиндексирован", export: "сохранён ответ", analyze: "анализ" };
  J.sections.docs = () => openDocs();

  async function openDocs(path) {
    J.showDialog(docsDlg);
    J.markSection("docs");
    await loadDocs();
    if (path) previewDoc(path);
  }
  async function loadDocs() {
    const r = await J.api(`/api/documents?q=${enc($("docsFilter").value)}&ext=${enc($("docsExt").value)}`);
    docs.info = r;
    const f = r.formats || {};
    const missing = Object.entries(f).filter(([k, v]) => !v && !k.includes("_")).map(([k]) => k.toUpperCase().replace(".", ""));
    $("docsWhere").textContent = `Рабочая папка: ${r.workspace}. Документов: ${r.items.length}.` +
      (missing.length ? ` Не установлены пакеты для: ${missing.join(", ")} (см. requirements.txt).` : "") +
      (f.pdf_write === false ? " Создание PDF недоступно: нет пакета fpdf2." : "");
    for (const radio of docsDlg.querySelectorAll("[name=docsExternal]")) radio.checked = radio.value === r.external;
    const a = r.active || {};
    $("docsBrain").textContent = !a.id ? "Мозг не подключён." : a.external
      ? `Сейчас отвечает ${a.name} — внешний сервис. Текст документа уходит туда только с вашего разрешения (или по настройке выше).`
      : `Сейчас отвечает ${a.name} на этом компьютере — документы не покидают компьютер.`;
    renderDocsList(r.items);
    loadDocsHistory();
  }
  function renderDocsList(items) {
    const list = $("docsList");
    list.innerHTML = "";
    if (!items.length) {
      const e = el("div", { class: "empty-state" }, el("span", { text: "Документов нет. Добавьте файл или попросите Джарвиса создать документ." }));
      e.insertAdjacentHTML("afterbegin", J.icon("docs"));
      list.append(e);
      return;
    }
    for (const d of items) {
      const pick = el("input", { type: "checkbox", title: "Выбрать для вопроса по нескольким документам", checked: docs.selected.has(d.path) });
      pick.addEventListener("click", (e) => e.stopPropagation());
      pick.addEventListener("change", () => { if (pick.checked) docs.selected.add(d.path); else docs.selected.delete(d.path); renderMulti(); });
      const status = { new: "не прочитан", changed: "изменён", error: "ошибка" }[d.status] || "";
      const dir = d.path.includes("/") ? d.path.slice(0, d.path.lastIndexOf("/")) + " · " : "";
      const item = el("div", { class: "doc-item" + (d.path === docs.current ? " active" : ""), tabIndex: 0, dataset: { path: d.path } },
        el("span", { class: "fmt", dataset: { ext: (d.ext || "").replace(".", "").toLowerCase() }, text: (d.ext || "").replace(".", "").toUpperCase() }),
        el("span", { class: "name", text: d.name, title: d.path }), pick,
        el("span", { class: "sub" }, `${dir}${fmtDate(d.mtime)} · ${fmtSize(d.size)}`,
          status ? el("span", { class: "st-pill", dataset: { st: d.status }, text: status, title: d.status === "changed" ? "Файл изменён — Джарвис перечитает его" : null }) : null));
      item.addEventListener("click", () => previewDoc(d.path));
      item.addEventListener("keydown", (e) => { if (e.key === "Enter") previewDoc(d.path); });
      list.append(item);
    }
  }
  function renderMulti() {
    $("docsMulti").hidden = !docs.selected.size;
    $("docsMultiText").textContent = `Выбрано: ${docs.selected.size}`;
  }
  async function previewDoc(path) {
    docs.current = path;
    for (const n of $("docsList").children) n.classList && n.classList.toggle("active", n.dataset.path === path);
    const box = $("docsPreview");
    box.innerHTML = "";
    box.append(el("div", { class: "skel", style: "width:40%;height:18px" }), el("div", { class: "skel", style: "width:75%" }), el("div", { class: "skel", style: "width:90%" }), el("div", { class: "skel", style: "width:60%" }));
    let r;
    try { r = await J.api(`/api/documents/preview?path=${enc(path)}`); } catch (e) {
      box.innerHTML = ""; box.append(el("p", { class: "error", text: "Не прочитался: " + e.message.replace(/^\d+ /, "") })); return;
    }
    const d = r.doc;
    box.innerHTML = "";
    box.append(el("h4", { style: "margin:0", text: d.name }),
      el("div", { class: "muted small", text: [d.path, fmtSize(d.size), d.pages ? `${d.pages} стр.` : "", `${d.parts} фрагм.`,
        `${(d.chars || 0).toLocaleString("ru-RU")} знаков`, "изменён " + fmtDate(d.mtime)].filter(Boolean).join(" · ") }));
    const ask = (text) => askDocs([d.path], text);
    box.append(el("div", { class: "actions" },
      btn("Кратко", () => ask(`Кратко перескажи документ «${d.path}»: главное в 5–7 пунктах.`), "btn primary"),
      btn("Подробно", () => ask(`Подробно перескажи документ «${d.path}» по разделам.`)),
      btn("Спросить…", async () => { const q = await J.askText(`Вопрос по документу «${d.name}»:`, "", { title: "Вопрос по документу", ok: "Спросить" }); if (q && q.trim()) ask(`Ответь по документу «${d.path}»: ${q.trim()}`); }),
      btn("Факты в память", () => ask(`Найди в документе «${d.path}» факты обо мне, моих проектах и делах, которые стоит запомнить, и предложи их сохранить (propose_memories). Сам ничего не запоминай.`),
        "btn", "Джарвис предложит факты — сохраните только отмеченные"),
      btn("Открыть", async () => { try { await J.postJSON("/api/documents/open", { path: d.path }); } catch (e) { fail("Не открылся")(e); } }, "btn ghost"),
      el("a", { class: "btn ghost", href: `/api/documents/file?path=${enc(d.path)}`, download: d.name, text: "Скачать" }),
      btn("Перечитать", async () => { try { await J.postJSON("/api/documents/index", { path: d.path }); previewDoc(d.path); } catch (e) { fail("Не перечитался")(e); } }, "btn ghost"),
      btn("Удалить", async () => {
        if (!(await J.ask(`Удалить «${d.name}»? Файл уйдёт в корзину Джарвиса (data/trash).`))) return;
        try { await del(`/api/documents?path=${enc(d.path)}`); docs.current = ""; box.innerHTML = ""; loadDocs(); J.toast("Документ в корзине Джарвиса."); } catch (e) { fail("Не удалился")(e); }
      }, "btn ghost")));
    if ((d.outline || []).length) {
      box.append(el("div", { class: "muted small", text: "Содержание:" }),
        el("ul", { style: "margin:4px 0 8px;padding-left:18px;font-size:13px" }, d.outline.slice(0, 40).map((h) => el("li", { text: typeof h === "string" ? h : h.title || h.text || JSON.stringify(h) }))));
    }
    if (d.status === "error") box.append(el("p", { class: "error", text: d.error || "ошибка чтения" }));
    for (const p of r.parts) box.append(el("div", { class: "part" }, el("div", { class: "loc", text: p.loc || `фрагмент ${p.n + 1}` }), p.text));
    if (r.truncated) box.append(el("p", { class: "muted small", text: "Показано начало. Джарвис читает большие документы по частям и берёт нужные фрагменты." }));
  }

  // Документ в разговор: если отвечает внешний ИИ — сначала понятное согласие (или запрет из настройки).
  async function askDocs(paths, text) {
    if (J.waitAnswer()) return;
    const info = docs.info || {};
    const a = info.active || {};
    if (a.external && info.external === "never") {
      J.toast(`Отправка документов внешним ИИ запрещена в «Документах». Сейчас отвечает ${a.name}: подключите Ollama или измените настройку.`);
      return;
    }
    if (a.external && info.external !== "always") {
      const names = paths.map((p) => `«${p}»`).join(", ");
      if (!(await J.ask(`Текст ${paths.length > 1 ? "документов" : "документа"} ${names} будет отправлен в ${a.name} — это внешний сервис. Отправить?`))) return;
    }
    docsDlg.close();
    J.send(text, false, { allowDocs: a.external ? paths : [] });
  }

  async function loadDocsHistory() {
    const ul = $("docsHistory");
    let items = [];
    try { items = await J.api("/api/documents/history"); } catch { return; }
    ul.innerHTML = "";
    if (!items.length) { ul.append(el("li", { class: "muted", text: "С документами ещё не работали." })); return; }
    for (const h of items.slice(0, 40)) {
      ul.append(el("li", {}, el("span", { text: `${fmtDate(h.ts)} — ${h.path}: ${ACTIONS[h.action] || h.action}${h.detail ? " (" + h.detail + ")" : ""}${h.source && h.source !== "web" ? " · " + h.source : ""}` })));
    }
  }

  let docsTimer = null;
  $("docsFilter").addEventListener("input", () => { clearTimeout(docsTimer); docsTimer = setTimeout(() => loadDocs().catch(() => {}), 250); });
  $("docsExt").addEventListener("change", () => loadDocs().catch(() => {}));
  $("docsSearchForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = $("docsQuery").value.trim();
    if (!q) return;
    const box = $("docsPreview");
    box.innerHTML = "";
    box.append(el("p", { class: "muted small", text: "Ищу…" }));
    try {
      const r = await J.api(`/api/documents/search?q=${enc(q)}`);
      box.innerHTML = "";
      box.append(el("h4", { style: "margin:0 0 6px", text: `Найдено: ${r.items.length}` }));
      if (!r.items.length) box.append(el("p", { class: "muted small", text: "Ничего не нашлось. Новые файлы читаются при первом поиске — попробуйте «⟳ Индекс»." }));
      const words = q.toLowerCase().split(/\s+/).filter((w) => w.length > 2);
      for (const h of r.items) {
        const snip = h.text.length > 360 ? h.text.slice(0, 360) + "…" : h.text;
        const p = el("div");
        // подсветка найденных слов: сначала режем сам текст, потом экранируем кусочки (нечётные — совпадения)
        const re = words.length && new RegExp(`(${words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi");
        p.innerHTML = re ? snip.split(re).map((t, i) => (i % 2 ? `<mark>${J.esc(t)}</mark>` : J.esc(t))).join("") : J.esc(snip);
        box.append(el("div", { class: "hit", onclick: () => previewDoc(h.path) }, el("div", { class: "loc", text: `${h.path} · ${h.loc || "фрагмент " + (h.n + 1)}` }), p));
      }
      loadDocsHistory();
    } catch (err) { box.innerHTML = ""; box.append(el("p", { class: "error", text: "Поиск не удался: " + err.message })); }
  });
  $("docsUploadBtn").addEventListener("click", () => $("docsUpload").click());
  $("docsUpload").addEventListener("change", async (e) => {
    const files = [...e.target.files];
    e.target.value = "";
    for (const f of files) {
      try {
        const r = await upload(`/api/documents/upload?name=${enc(f.name)}`, f);
        J.toast(r.doc.status === "error" ? `Добавлен ${r.doc.path}, но не прочитался: ${r.doc.error}` : `Добавлен: ${r.doc.path}`);
      } catch (err) { J.toast(`«${f.name}» не добавлен: ${err.message}`); }
    }
    loadDocs().catch(() => {});
  });
  $("docsNew").addEventListener("click", () => { $("docsCreate").hidden = !$("docsCreate").hidden; if (!$("docsCreate").hidden) $("dcName").focus(); });
  $("dcCancel").addEventListener("click", () => { $("docsCreate").hidden = true; });
  $("docsCreate").addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = { path: $("dcName").value.trim(), format: $("dcFormat").value, content: $("dcText").value };
    const go = async (overwrite) => J.postJSON("/api/documents/create", { ...body, overwrite });
    try {
      let r;
      try { r = await go(false); } catch (err) {
        if (!/уже есть/.test(err.message) || !(await J.ask(err.message + "\n\nПерезаписать? Старая версия сохранится в data/doc_backups."))) throw err;
        r = await go(true);
      }
      J.toast("Сохранено: " + r.doc.path);
      $("docsCreate").hidden = true; $("dcText").value = ""; $("dcName").value = "";
      await loadDocs();
      previewDoc(r.doc.path);
    } catch (err) { J.toast("Не создан: " + err.message); }
  });
  $("docsReindex").addEventListener("click", async () => {
    try {
      const r = await J.postJSON("/api/documents/index", {});
      J.toast(`Прочитано заново: ${r.indexed}${r.errors ? `, не прочитались: ${r.errors}` : ""}.`);
      loadDocs();
    } catch (e) { fail("Индекс не обновился")(e); }
  });
  for (const radio of docsDlg.querySelectorAll("[name=docsExternal]")) {
    radio.addEventListener("change", async () => {
      try { await J.postJSON("/api/documents/settings", { external: radio.value }); if (docs.info) docs.info.external = radio.value; J.toast("Сохранено."); }
      catch (e) { fail("Не сохранилось")(e); }
    });
  }
  $("docsAskMany").addEventListener("click", async () => {
    const paths = [...docs.selected];
    const q = await J.askText(`Что сделать с документами (${paths.length})? Например: «сравни», «сведи в таблицу», «найди противоречия».`, "", { title: "Несколько документов", ok: "Спросить" });
    if (!q || !q.trim()) return;
    askDocs(paths, `По документам ${paths.map((p) => `«${p}»`).join(", ")}: ${q.trim()}`);
  });
  $("docsClearSel").addEventListener("click", () => { docs.selected.clear(); renderMulti(); loadDocs().catch(() => {}); });

  // ================= память =================
  const memDlg = $("memoryDialog");
  const mem = { tab: "facts", categories: {}, graph: null, sel: null };
  const PRIORITY = { 0: "низкий", 1: "обычный", 2: "высокий" };
  J.sections.memory = () => openMemory();

  async function openMemory(tab) {
    J.showDialog(memDlg);
    J.markSection("memory");
    await switchTab(tab || mem.tab);
  }
  async function switchTab(tab) {
    mem.tab = tab;
    for (const b of $("memTabs").children) b.classList.toggle("active", b.dataset.tab === tab);
    for (const p of memDlg.querySelectorAll("[data-pane]")) p.hidden = p.dataset.pane !== tab;
    const load = { facts: loadFacts, graph: loadGraph, review: loadReview, backup: loadBackups, settings: loadMemSettings }[tab];
    try { await load(); } catch (e) { J.toast("Не загрузилось: " + e.message); }
  }
  for (const b of $("memTabs").children) b.addEventListener("click", () => switchTab(b.dataset.tab));

  async function loadFacts() {
    const q = $("factSearch").value.trim(), cat = $("factCategory").value;
    const [profile, reminders, facts, stats] = await Promise.all([J.api("/api/profile"), J.api("/api/reminders"),
      J.api(`/api/memory?q=${enc(q)}&category=${enc(cat)}`), J.api("/api/memory/stats")]);
    mem.categories = stats.categories || {};
    const sel = $("factCategory");
    if (sel.options.length <= 1) for (const [k, v] of Object.entries(mem.categories)) sel.append(el("option", { value: k, text: v }));
    const labels = { name: "Имя", city: "Город", language: "Язык", address: "Обращение", about: "О себе" };
    const p = Object.entries(profile);
    $("profileView").textContent = p.length ? p.map(([k, v]) => `${labels[k] || k}: ${v}`).join(" · ") : "Пока пусто — Джарвис спросит при знакомстве.";
    J.fillList($("reminderList"), reminders, (r) => `${r.due.replace("T", " ").slice(0, 16)}${r.repeat !== "none" ? " · повтор" : ""} — ${r.text}`,
      (r) => J.api(`/api/reminders/${r.id}`, { method: "DELETE" }), "Напоминаний нет.");
    const st = $("memStats");
    st.innerHTML = "";
    st.append(el("span", { text: `Фактов: ${stats.total}` }), el("span", { text: `закреплено: ${stats.important}` }),
      stats.stale ? el("span", { text: `устарело: ${stats.stale}` }) : null, stats.expired ? el("span", { text: `истёк срок: ${stats.expired}` }) : null,
      el("span", { text: `автопамять: ${stats.auto ? "вкл" : "выкл"}` }), el("span", { text: `поиск по смыслу: ${stats.search}` }));
    renderFacts(facts, q || cat);
  }

  function renderFacts(facts, filtered) {
    const ul = $("factList");
    ul.innerHTML = "";
    if (!facts.length) { ul.append(el("li", { class: "muted", text: filtered ? "Ничего не нашлось." : "Память пока пуста." })); return; }
    for (const f of facts) ul.append(factRow(f));
  }
  const today = () => isoDate(new Date());
  function factRow(f) {
    const li = el("li", { class: "fact-row" });
    const draw = () => {
      li.innerHTML = "";
      li.classList.toggle("stale", !!f.stale);
      li.classList.toggle("expired", !!(f.expires && f.expires.slice(0, 10) < today()));
      const star = btn(f.important ? "★" : "☆", () => save({ important: !f.important }), "star" + (f.important ? " on" : ""),
        f.important ? "Закреплено — снять" : "Закрепить: помнить в каждом разговоре");
      const text = el("span", { class: "fact-text", text: f.text, title: "Нажмите, чтобы исправить", tabIndex: 0 });
      const edit = () => {
        const input = el("input", { value: f.text, class: "fact-edit", maxLength: 2000 });
        text.replaceWith(input); input.focus();
        let done = false;
        const finish = async (keep) => {
          if (done) return; done = true;
          const t = input.value.trim();
          if (keep && t && t !== f.text) await save({ text: t }); else draw();
        };
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") finish(true); else if (e.key === "Escape") finish(false); });
        input.addEventListener("blur", () => finish(true));
      };
      text.addEventListener("click", edit);
      text.addEventListener("keydown", (e) => { if (e.key === "Enter") edit(); });
      const more = btn("⋯", () => { details.hidden = !details.hidden; if (!details.hidden) loadRelated(); }, "", "Категория, приоритет, срок, похожие");
      const x = ibtn("close", async () => {
        if (!(await J.ask(`Забыть: «${f.text}»?`))) return;
        try { await del(`/api/memory/${f.id}`); li.remove(); } catch (e) { fail("Не удалилось")(e); }
      }, "", "Забыть");
      li.append(el("div", { class: "fact-main" }, star, text, more, x));
      li.append(el("div", { class: "fact-meta" },
        el("span", { class: "cat-tag", text: mem.categories[f.category] || f.category || "без категории" }),
        f.topic ? el("span", { text: "тема: " + f.topic }) : null,
        f.source ? el("span", { text: "источник: " + f.source }) : null,
        el("span", { text: "записано " + fmtDate(f.created) }),
        f.priority !== 1 && f.priority != null ? el("span", { text: "приоритет: " + PRIORITY[f.priority] }) : null,
        f.expires ? el("span", { text: "хранить до " + fmtDate(f.expires.slice(0, 10), false) }) : null,
        f.stale ? el("span", { text: "устарело" }) : null,
        f.uses ? el("span", { text: `вспоминал ${f.uses} раз` }) : null));
      const cat = el("select", {}, Object.entries(mem.categories).map(([k, v]) => el("option", { value: k, text: v })));
      cat.value = f.category;
      cat.addEventListener("change", () => save({ category: cat.value }));
      const topic = el("input", { value: f.topic || "", placeholder: "Проекты/Джарвис", maxLength: 120 });
      topic.addEventListener("change", () => save({ topic: topic.value.trim() }));
      const prio = el("select", {}, Object.entries(PRIORITY).map(([k, v]) => el("option", { value: k, text: v })));
      prio.value = String(f.priority ?? 1);
      prio.addEventListener("change", () => save({ priority: Number(prio.value) }));
      const exp = el("input", { type: "date", value: (f.expires || "").slice(0, 10) });
      exp.addEventListener("change", () => save({ expires: exp.value || "" }));
      const stale = el("input", { type: "checkbox", checked: !!f.stale });
      stale.addEventListener("change", () => save({ stale: stale.checked }));
      const related = el("div", { class: "fact-related muted" });
      const details = el("div", { class: "fact-edit-box", hidden: true },
        el("label", {}, "Категория", cat), el("label", {}, "Тема (через /)", topic), el("label", {}, "Приоритет", prio),
        el("label", {}, "Хранить до (пусто — всегда)", exp), el("label", { class: "check" }, stale, " Устарело"), related);
      async function loadRelated() {
        related.textContent = "Ищу похожие…";
        try {
          const r = await J.api(`/api/memory/${f.id}/related`);
          related.innerHTML = "";
          if (!r.related.length) { related.textContent = "Похожих фактов нет."; return; }
          related.append(el("div", { text: "Похожие и связанные:" }), el("ul", { class: "item-list" },
            r.related.map((x) => el("li", {}, el("span", { text: `${x.text} (${Math.round((x.score || 0) * 100)}%)` })))));
        } catch (e) { related.textContent = "Не загрузилось: " + e.message; }
      }
      li.append(details);
    };
    async function save(change) {
      try { Object.assign(f, await patch(`/api/memory/${f.id}`, change)); } catch (e) { fail("Не сохранилось")(e); }
      draw();
    }
    draw();
    return li;
  }

  let factTimer = null;
  $("factSearch").addEventListener("input", () => { clearTimeout(factTimer); factTimer = setTimeout(() => loadFacts().catch(() => {}), 250); });
  $("factCategory").addEventListener("change", () => loadFacts().catch(() => {}));
  $("factAdd").addEventListener("click", async () => {
    const text = await J.askText("Одной фразой, например: «Хозяин не ест острое».", "", { title: "Запомнить факт", ok: "Запомнить" });
    if (!text || !text.trim()) return;
    try {
      const r = await J.postJSON("/api/memory", { text, category: $("factCategory").value || "" });
      if (!r.new) J.toast("Такой факт уже есть — обновил его.");
      if ((r.conflicts || []).length) J.toast("Похоже, это меняет старое: «" + r.conflicts[0].text + "». Проверьте во вкладке «Проверка».");
      $("factSearch").value = "";
      loadFacts();
    } catch (e) { fail("Не запомнил")(e); }
  });

  // ----- граф памяти -----
  const canvas = $("memGraph");
  const view = { scale: 1, x: 0, y: 0 };
  // Цвета графа — из переменных темы (--cat-1…7, --accent, --gold, --text): JARVIS и ALTRON различаются.
  let GC = null;
  function graphColors() {
    const cs = getComputedStyle(document.documentElement);
    const v = (n, d) => (cs.getPropertyValue(n) || "").trim() || d;
    GC = {
      cats: [1, 2, 3, 4, 5, 6, 7].map((i) => v("--cat-" + i, "#38c6ff")),
      accent: v("--accent-rgb", "56,198,255"), gold: v("--gold-rgb", "232,182,76"),
      text: v("--text", "#e4f3fc"), muted: v("--muted", "#8aa0b4"), root: v("--accent-hi", "#bdefff"),
    };
    return GC;
  }
  async function loadGraph() {
    mem.graph = await J.api("/api/memory/graph");
    graphColors();
    if (!Object.keys(mem.categories).length) mem.categories = (await J.api("/api/memory/stats")).categories || {};
    layoutGraph();
    view.scale = 1; view.x = 0; view.y = 0;
    drawGraph();
    showNode(mem.graph.nodes.find((n) => n.kind === "root"));
  }
  // Радиальное дерево: хозяин в центре, у каждой ветки — сектор по числу фактов в ней.
  function layoutGraph() {
    const g = mem.graph;
    const byId = new Map(g.nodes.map((n) => [n.id, n]));
    const kids = new Map();
    for (const e of g.edges) if (e.kind === "tree") { if (!kids.has(e.a)) kids.set(e.a, []); kids.get(e.a).push(e.b); }
    const leaves = (id) => { const k = kids.get(id) || []; const n = byId.get(id); n.leaves = k.length ? k.reduce((s, c) => s + leaves(c), 0) : 1; return n.leaves; };
    const root = g.nodes.find((n) => n.kind === "root");
    if (!root) return;
    leaves(root.id);
    let maxDepth = 1;
    const place = (id, a0, a1, depth, color) => {
      const n = byId.get(id);
      n.depth = depth; n.angle = (a0 + a1) / 2; n.color = color;
      maxDepth = Math.max(maxDepth, depth);
      let a = a0;
      (kids.get(id) || []).forEach((c, i) => {
        const w = (a1 - a0) * byId.get(c).leaves / Math.max(1, n.leaves);
        place(c, a, a + w, depth + 1, depth === 0 ? i % 7 : color);
        a += w;
      });
    };
    place(root.id, 0, Math.PI * 2, 0, -1);      // цвет — номер ветки; сам цвет берётся из темы при рисовании
    g.maxDepth = maxDepth;
    renderLegend(g, byId, kids.get(root.id) || []);
    g.byId = byId;
    g.kids = kids;
  }
  const colorOf = (n) => (n.color < 0 ? GC.root : GC.cats[n.color % GC.cats.length]);
  function renderLegend(g, byId, cats) {
    const box = $("graphLegend");
    if (!box) return;
    box.innerHTML = "";
    for (const id of cats) {
      const n = byId.get(id);
      const i = el("i"); i.style.background = colorOf(n); i.style.color = colorOf(n);
      box.append(el("span", {}, i, n.label));
    }
  }
  function graphSize() {
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || 600, h = canvas.clientHeight || 480;
    if (canvas.width !== Math.round(w * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
    return { w, h, dpr };
  }
  function nodePos(n, w, h) {
    const R = Math.min(w, h) * 0.36 * view.scale;   // запас по краям для подписей
    const r = mem.graph.maxDepth ? (n.depth / mem.graph.maxDepth) * R : 0;
    return { x: w / 2 + view.x + Math.cos(n.angle) * r, y: h / 2 + view.y + Math.sin(n.angle) * r };
  }
  const nodeR = (n) => ({ root: 12, category: 9, topic: 6, fact: n.important ? 5 : 3.5 }[n.kind] || 4);
  function drawGraph() {
    const g = mem.graph;
    if (!g || !g.byId) return;
    const { w, h, dpr } = graphSize();
    const c = canvas.getContext("2d");
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.clearRect(0, 0, w, h);
    const pos = new Map(g.nodes.map((n) => [n.id, nodePos(n, w, h)]));
    const sel = mem.sel ? mem.sel.id : "";
    const near = new Set();
    for (const e of g.edges) {
      const a = pos.get(e.a), b = pos.get(e.b);
      if (!a || !b) continue;
      const hot = e.a === sel || e.b === sel;
      if (hot) { near.add(e.a); near.add(e.b); }
      c.beginPath();
      c.setLineDash(e.kind === "tree" ? [] : [3, 5]);
      c.strokeStyle = hot ? `rgba(${GC.gold},.85)` : e.kind === "tree" ? `rgba(${GC.accent},.2)` : `rgba(${GC.gold},.3)`;
      c.lineWidth = hot ? 1.6 : 1;
      c.moveTo(a.x, a.y);
      if (e.kind === "tree") c.lineTo(b.x, b.y);
      else {                                    // похожие факты — дугой к центру, чтобы не сливались с ветками
        const cx = w / 2 + view.x, cy = h / 2 + view.y, mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
        c.quadraticCurveTo(mx + (cx - mx) * 0.35, my + (cy - my) * 0.35, b.x, b.y);
      }
      c.stroke();
    }
    c.setLineDash([]);
    const fewFacts = g.nodes.filter((n) => n.kind === "fact").length <= 30;
    c.font = "12px " + getComputedStyle(document.body).fontFamily;
    for (const n of g.nodes) {
      const p = pos.get(n.id);
      c.beginPath();
      c.arc(p.x, p.y, nodeR(n) * (n.id === sel ? 1.6 : 1), 0, Math.PI * 2);
      const col = colorOf(n);
      c.globalAlpha = n.stale || n.expired ? 0.4 : 1;
      c.fillStyle = col;
      c.shadowColor = col; c.shadowBlur = n.id === sel || near.has(n.id) ? 14 : n.kind === "fact" ? 0 : 6;
      c.fill();
      c.shadowBlur = 0; c.globalAlpha = 1;
      if (n.id === sel) { c.beginPath(); c.arc(p.x, p.y, nodeR(n) * 1.6 + 4, 0, Math.PI * 2); c.strokeStyle = `rgba(${GC.gold},.9)`; c.lineWidth = 1.2; c.stroke(); }
      if (n.kind !== "fact" || fewFacts || n.id === sel || near.has(n.id)) {
        const label = n.kind === "fact" ? (n.label.length > 28 ? n.label.slice(0, 27) + "…" : n.label) : n.label + (n.count ? ` (${n.count})` : "");
        c.fillStyle = n.kind === "fact" && n.id !== sel ? GC.muted : GC.text;
        c.textAlign = p.x < w / 2 + view.x - 4 ? "right" : "left";
        const gap = n.id === sel ? nodeR(n) * 1.6 + 9 : nodeR(n) + 5;
        c.fillText(label, p.x + (c.textAlign === "left" ? 1 : -1) * gap, p.y + 4);
      }
    }
  }
  function hitNode(ev) {
    const g = mem.graph;
    if (!g || !g.byId) return null;
    const r = canvas.getBoundingClientRect();
    const x = ev.clientX - r.left, y = ev.clientY - r.top;
    let best = null, bd = 14 * 14;
    for (const n of g.nodes) {
      const p = nodePos(n, r.width, r.height);
      const d = (p.x - x) ** 2 + (p.y - y) ** 2;
      if (d < bd) { bd = d; best = n; }
    }
    return best;
  }
  let dragFrom = null;
  canvas.addEventListener("pointerdown", (e) => { dragFrom = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y, moved: false }; canvas.setPointerCapture(e.pointerId); });
  canvas.addEventListener("pointermove", (e) => {
    if (!dragFrom) return;
    const dx = e.clientX - dragFrom.x, dy = e.clientY - dragFrom.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) dragFrom.moved = true;
    if (dragFrom.moved) { view.x = dragFrom.vx + dx; view.y = dragFrom.vy + dy; drawGraph(); }
  });
  canvas.addEventListener("pointerup", (e) => {
    const moved = dragFrom && dragFrom.moved;
    dragFrom = null;
    if (!moved) { const n = hitNode(e); if (n) showNode(n); }
  });
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    view.scale = Math.max(0.4, Math.min(4, view.scale * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
    drawGraph();
  }, { passive: false });
  window.addEventListener("resize", () => { if (memDlg.open && mem.tab === "graph") drawGraph(); });
  const zoom = (k) => { view.scale = Math.max(0.4, Math.min(4, view.scale * k)); drawGraph(); };
  const resetView = () => { view.scale = 1; view.x = 0; view.y = 0; drawGraph(); };
  $("graphZoomIn").addEventListener("click", () => zoom(1.25));
  $("graphZoomOut").addEventListener("click", () => zoom(1 / 1.25));
  $("graphReset").addEventListener("click", resetView);
  canvas.addEventListener("keydown", (e) => {
    const step = 40, mv = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] }[e.key];
    if (mv) { view.x += mv[0]; view.y += mv[1]; drawGraph(); }
    else if (e.key === "+" || e.key === "=") zoom(1.25);
    else if (e.key === "-" || e.key === "_") zoom(1 / 1.25);
    else if (e.key === "0") resetView();
    else return;
    e.preventDefault();
  });
  J.on("theme", () => { if (mem.graph && mem.graph.byId) { setTimeout(() => { graphColors(); renderLegend(mem.graph, mem.graph.byId, mem.graph.kids.get(mem.graph.nodes.find((n) => n.kind === "root").id) || []); drawGraph(); }, 60); } });

  // Подробности узла: факт — текст, метки и похожие; категория и тема — их факты.
  async function showNode(n) {
    if (!n) return;
    mem.sel = n;
    drawGraph();
    const box = $("graphInfo");
    box.innerHTML = "";
    const g = mem.graph;
    const factsUnder = (id) => {
      const out = [];
      const walk = (x) => { for (const c of g.kids.get(x) || []) { const k = g.byId.get(c); if (k.kind === "fact") out.push(k); else walk(c); } };
      walk(id);
      return out;
    };
    const factList = (list) => el("ul", {}, list.slice(0, 60).map((f) => el("li", { text: f.label, onclick: () => showNode(f) })));
    if (n.kind === "fact") {
      box.append(el("h4", { text: "Факт #" + n.fact }), el("p", { text: n.label }),
        el("div", { class: "muted small", text: [mem.categories[n.category] || n.category, n.important ? "закреплено" : "",
          n.stale ? "устарело" : "", n.expired ? "истёк срок" : "", "приоритет: " + PRIORITY[n.priority ?? 1]].filter(Boolean).join(" · ") }));
      const rel = el("div", { class: "small", text: "Ищу связанные…" });
      box.append(rel, el("div", { class: "key-row", style: "margin-top:8px" },
        btn("Изменить", () => { $("factSearch").value = n.label.slice(0, 60); switchTab("facts"); }, "btn ghost small-btn")));
      try {
        const r = await J.api(`/api/memory/${n.fact}/related`);
        if (mem.sel !== n) return;
        rel.innerHTML = "";
        const f = r.fact || {};
        rel.append(el("div", { class: "muted small", text: [f.source ? "источник: " + f.source : "", f.created ? "записано " + fmtDate(f.created) : ""].filter(Boolean).join(" · ") }));
        if (r.related.length) {
          rel.append(el("div", { text: "Связанные:" }), el("ul", {}, r.related.map((x) => el("li", {
            text: x.text, onclick: () => showNode(g.byId.get("fact:" + x.id)) }))));
        } else rel.append(el("div", { class: "muted small", text: "Связанных фактов нет." }));
      } catch (e) { rel.textContent = "Не загрузилось: " + e.message; }
    } else {
      const list = factsUnder(n.id);
      box.append(el("h4", { text: n.kind === "root" ? `${n.label}: вся память` : n.label }),
        el("div", { class: "muted small", text: `${list.length} факт(ов)` + (n.kind === "topic" && n.path ? ` · ${n.path}` : "") }));
      if (n.kind === "root") {
        box.append(el("ul", {}, g.nodes.filter((x) => x.kind === "category").map((x) => el("li", { text: `${x.label} (${x.count})`, onclick: () => showNode(x) }))));
      } else box.append(factList(list));
    }
  }

  // ----- проверка -----
  async function loadReview() {
    const r = await J.api("/api/memory/review");
    const box = $("memReview");
    box.innerHTML = "";
    const group = (title, items, render, actions) => {
      if (!items.length) return;
      box.append(el("div", { class: "review-group" }, el("h4", { style: "margin:0", text: `${title} (${items.length})` }), ...items.map(render), actions || null));
    };
    const reload = () => loadReview().catch(fail("Не загрузилось"));
    const act = (label, fn, cls = "btn ghost small-btn") => btn(label, async () => { try { await fn(); reload(); } catch (e) { fail("Не получилось")(e); } }, cls);
    group("Повторы", r.duplicates, (gr) => el("div", {}, el("ul", {}, gr.map((f) => el("li", { text: f.text }))),
      act("Объединить", async () => {
        const text = await J.askText("Текст объединённого факта:", gr[0].text, { title: "Объединить повторы", ok: "Объединить", area: true });
        if (text === null) return;
        await J.postJSON("/api/memory/merge", { ids: gr.map((f) => f.id), text: text.trim() || null });
      }, "btn small-btn")));
    group("Возможные противоречия", r.conflicts, (c) => el("div", {}, el("ul", {},
      el("li", { text: `раньше (${fmtDate(c.old.created, false)}): ${c.old.text}` }), el("li", { text: `теперь (${fmtDate(c.new.created, false)}): ${c.new.text}` })),
      el("div", { class: "key-row" }, act("Старое устарело", () => patch(`/api/memory/${c.old.id}`, { stale: true }), "btn small-btn"),
        act("Удалить старое", () => del(`/api/memory/${c.old.id}`)))));
    group("Истёк срок хранения", r.expired, (f) => el("div", { class: "key-row" }, el("span", { style: "flex:1", text: `${f.text} — до ${fmtDate(f.expires.slice(0, 10), false)}` }),
      act("Продлить на год", () => { const d = new Date(); d.setFullYear(d.getFullYear() + 1); return patch(`/api/memory/${f.id}`, { expires: isoDate(d) }); }),
      act("Хранить всегда", () => patch(`/api/memory/${f.id}`, { expires: "" }))),
      act("Удалить все истёкшие", () => J.postJSON("/api/memory/purge-expired", {}), "btn small-btn"));
    group("Помечено устаревшим", r.stale, (f) => el("div", { class: "key-row" }, el("span", { style: "flex:1", text: f.text }),
      act("Снова верно", () => patch(`/api/memory/${f.id}`, { stale: false })), act("Удалить", () => del(`/api/memory/${f.id}`))));
    group("Давно не пригождалось", r.unused, (f) => el("div", { class: "key-row" }, el("span", { style: "flex:1", text: `${f.text} (${fmtDate(f.created, false)})` }),
      act("Закрепить", () => patch(`/api/memory/${f.id}`, { important: true })), act("Удалить", () => del(`/api/memory/${f.id}`))));
    if (!box.children.length) box.append(el("p", { class: "muted", text: "Всё в порядке: повторов, противоречий и устаревшего нет." }));
  }

  // ----- копии и перенос -----
  async function loadBackups() {
    const list = await J.api("/api/memory/backups");
    const ul = $("memBackups");
    ul.innerHTML = "";
    if (!list.length) { ul.append(el("li", { class: "muted", text: "Копий пока нет." })); return; }
    for (const b of list) {
      ul.append(el("li", {}, el("span", { text: `${fmtDate(b.modified)} · ${b.name} · ${fmtSize(b.size)}` }),
        btn("Восстановить память", async () => {
          const mode = $("memImportMode").value;
          if (!(await J.ask(`Восстановить факты и профиль из копии ${b.name} (${mode === "replace" ? "заменив текущие" : "добавив к текущим"})? Перед этим сделается новая копия.`))) return;
          try { const r = await J.postJSON("/api/memory/restore", { name: b.name, mode }); J.toast(`Восстановлено: ${r.added}, пропущено: ${r.skipped}.`); loadBackups(); }
          catch (e) { fail("Не восстановилось")(e); }
        }, "btn ghost small-btn")));
    }
  }
  $("memBackup").addEventListener("click", async () => {
    try { const r = await J.postJSON("/api/memory/backup", {}); J.toast("Копия базы сохранена: " + r.path); loadBackups(); } catch (e) { fail("Не получилось")(e); }
  });
  $("memImportBtn").addEventListener("click", () => $("memImportFile").click());
  $("memImportFile").addEventListener("change", async (e) => {
    const f = e.target.files[0];
    e.target.value = "";
    if (!f) return;
    try {
      const data = JSON.parse(await f.text());
      const mode = $("memImportMode").value;
      if (mode === "replace" && !(await J.ask("Заменить всю текущую память фактами из файла? Перед этим сделается копия базы."))) return;
      const r = await J.postJSON("/api/memory/import", { data, mode });
      J.toast(`Загружено: ${r.added}, пропущено: ${r.skipped}${r.secrets ? `, не сохранено секретов: ${r.secrets}` : ""}.`);
    } catch (err) { J.toast("Не загрузилось: " + err.message); }
  });

  // ----- настройки -----
  async function loadMemSettings() {
    const s = await J.api("/api/memory/settings");
    $("memAuto").checked = !!s.auto;
    $("memEmbed").value = s.embed_model || "";
    $("memEmbedNote").textContent = `Сейчас: ${s.search || "встроенный поиск по смыслу"}.` + (s.error ? ` Ошибка: ${s.error}.` : "") +
      " Без модели работает встроенный поиск (без сети). Модель Ollama точнее; скачивается только вами — командой ollama pull.";
  }
  $("memAuto").addEventListener("change", async () => {
    try { await J.postJSON("/api/memory/settings", { auto: $("memAuto").checked });
      J.toast($("memAuto").checked ? "Автопамять включена." : "Автопамять выключена: запоминаю только по просьбе."); }
    catch (e) { fail("Не сохранилось")(e); }
  });
  $("memEmbedSave").addEventListener("click", async () => {
    try { await J.postJSON("/api/memory/settings", { embed_model: $("memEmbed").value.trim() }); J.toast("Сохранено."); loadMemSettings(); }
    catch (e) { fail("Не сохранилось")(e); }
  });
  $("memEmbedCheck").addEventListener("click", async () => {
    try { const r = await J.postJSON("/api/memory/embed-check", {}); J.toast(r.ok ? `Модель отвечает: векторы по ${r.dims} чисел.` : r.error); }
    catch (e) { fail("Проверка не удалась")(e); }
  });
  J.on("memory_changed", () => { if (memDlg.open) switchTab(mem.tab).catch(() => {}); });

  // ================= предложения «Сохранить в память?» =================
  // Джарвис предлагает факты (propose_memories); сохраняются только отмеченные хозяином.
  J.on("memory_proposal", (ev) => {
    const box = el("div", { class: "proposal", role: "dialog", "aria-label": "Сохранить в память?" });
    const checks = ev.facts.map((f) => {
      const c = el("input", { type: "checkbox", checked: true });
      box.append(el("label", {}, c, el("span", {}, f.text, el("span", { class: "cat-tag", text: mem.categories[f.category] || f.category }))));
      return { c, f };
    });
    box.prepend(el("div", { class: "confirm-text", text: "Сохранить в память?" }), ev.reason ? el("div", { class: "muted small", text: ev.reason }) : null);
    const save = btn("Сохранить отмеченные", async () => {
      save.disabled = true;
      let ok = 0;
      for (const { c, f } of checks) {
        if (!c.checked) continue;
        try { await J.postJSON("/api/memory", { text: f.text, category: f.category, topic: f.topic, source: ev.source || "предложено Джарвисом" }); ok++; }
        catch (e) { J.toast(`«${f.text.slice(0, 40)}» не сохранён: ${e.message}`); }
      }
      box.remove();
      J.toast(ok ? `Сохранено в память: ${ok}.` : "Ничего не сохранено.");
      if (memDlg.open) switchTab(mem.tab).catch(() => {});
    }, "btn primary");
    box.append(el("div", { class: "key-row" }, save, btn("Не сохранять", () => box.remove(), "btn ghost")));
    J.els.confirms.append(box);
    J.say("Отметьте, что сохранить в память.");
  });

  // ================= зрение =================
  const visDlg = $("visionDialog");
  const vis = { shot: null, crop: null, info: null, busy: false };
  J.sections.vision = () => openVision();

  async function openVision() {
    J.showDialog(visDlg);
    J.markSection("vision");
    await loadVision();
  }
  async function loadVision() {
    const r = await J.api("/api/vision");
    vis.info = r;
    const mode = $("visMode");
    if (!mode.options.length) for (const [k, v] of Object.entries(r.modes)) mode.append(el("option", { value: k, text: v }));
    const t = r.target || {};
    const target = $("visTarget");
    target.textContent = t.error ? t.error : `Анализ: ${t.where}.`;
    target.className = t.error ? "small error" : "small " + (t.external ? "warn" : "muted");
    if (t.error && r.suggest_ollama) target.textContent += ` Модели Ollama, которые видят картинки: ${r.suggest_ollama.join(", ")} (скачиваются только вами).`;
    $("visAnalyze").textContent = t.error ? "Анализировать" : `Анализировать — ${t.external ? "отправить в " : ""}${t.brain === "ollama" ? "Ollama (" + t.model + ")" : J.BRAIN_NAMES[t.brain] || t.brain}`;
    renderVisSettings(r.settings);
    renderVisHistory(r.history || []);
  }
  function renderVisSettings(s) {
    const box = $("visSettings");
    box.innerHTML = "";
    const row = (label, control, hint) => box.append(el("label", { class: "voice-row" }, el("span", { text: label }), control, hint ? el("small", { class: "muted", text: hint }) : null));
    const save = async (k, v) => { try { await J.postJSON("/api/vision/settings", { [k]: v }); loadVision(); } catch (e) { fail("Не сохранилось")(e); } };
    const side = el("select", {}, [[1024, "1024 px — быстрее, дешевле"], [1600, "1600 px — обычно"], [2048, "2048 px"], [2560, "2560 px — мелкий текст"]].map(([v, t]) => el("option", { value: v, text: t })));
    side.value = String([1024, 1600, 2048, 2560].includes(s.max_side) ? s.max_side : 1600);
    side.addEventListener("change", () => save("max_side", Number(side.value)));
    row("Размер снимка", side, "длинная сторона после уменьшения");
    const q = el("input", { type: "range", min: 40, max: 95, step: 1, value: s.quality });
    q.addEventListener("change", () => save("quality", Number(q.value)));
    row("Качество JPEG", q, `${s.quality} — выше значит чётче, но больше`);
    const brain = el("select", {}, [["auto", "Кто отвечает сейчас (или подходящий)"], ["claude", "Claude"], ["gemini", "Gemini"], ["grok", "Grok"], ["ollama", "Ollama на этом компьютере"]]
      .map(([v, t]) => el("option", { value: v, text: t })));
    brain.value = s.brain;
    brain.addEventListener("change", () => save("brain", brain.value));
    row("Кто смотрит", brain);
    const om = el("input", { value: s.ollama_model, placeholder: "например qwen2.5vl:7b", maxLength: 120 });
    om.addEventListener("change", () => save("ollama_model", om.value.trim()));
    row("Модель Ollama для картинок", om, "пусто — основная модель, если она видит картинки");
    const hide = el("input", { type: "checkbox", checked: s.hide_window });
    hide.addEventListener("change", () => save("hide_window", hide.checked));
    row("Прятать окно Джарвиса на время снимка", hide);
    const keep = el("input", { type: "checkbox", checked: s.save_shots });
    keep.addEventListener("change", () => save("save_shots", keep.checked));
    row("Сохранять снимки, которые просил Джарвис", keep, "в рабочую папку, «Снимки»; иначе снимок стирается после анализа");
  }
  function renderVisHistory(items) {
    const ul = $("visHistory");
    ul.innerHTML = "";
    if (!items.length) { ul.append(el("li", { class: "muted", text: "Анализов ещё не было." })); return; }
    for (const h of items) {
      const text = el("span", { text: `${fmtDate(h.ts)} · ${vis.info.modes[h.mode] || h.mode} · ${h.brain}${h.model ? " (" + h.model + ")" : ""}` +
        (h.question ? ` — «${h.question}»` : "") + (h.error ? ` — ошибка: ${h.error}` : "") });
      const more = el("div", { class: "muted small", hidden: true, text: h.answer });
      ul.append(el("li", { style: "flex-wrap:wrap" }, el("div", { style: "flex:1" }, text, more),
        h.answer ? btn("ответ", () => { more.hidden = !more.hidden; }, "mini") : null,
        ibtn("close", async () => { try { await del(`/api/vision/history/${h.id}`); loadVision(); } catch (e) { fail("Не удалилось")(e); } }, "", "Удалить из истории")));
    }
  }

  // Снимок: сервер (только по кнопке; окно прячется на миг) или выбор экрана через браузер.
  async function captureServer() {
    J.toast("Делаю снимок экрана…");
    return J.postJSON("/api/vision/capture", {});
  }
  async function captureBrowser() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) throw new Error("этот браузер не умеет снимать экран — загрузите картинку из файла");
    const stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
    try {
      const video = el("video", { muted: true, playsInline: true });
      video.srcObject = stream;
      await video.play();
      await new Promise((r) => setTimeout(r, 250));
      const c = el("canvas");
      c.width = video.videoWidth; c.height = video.videoHeight;
      c.getContext("2d").drawImage(video, 0, 0);
      const blob = await new Promise((r) => c.toBlob(r, "image/png"));
      return upload("/api/vision/upload?source=browser", blob);
    } finally { for (const t of stream.getTracks()) t.stop(); }       // захват экрана сразу выключается
  }
  async function setShot(shot) {
    if (vis.shot && vis.shot.id !== shot.id) del(`/api/vision/shot/${vis.shot.id}`).catch(() => {});
    vis.shot = shot; vis.crop = null;
    $("visStage").hidden = false;
    $("visAnswer").hidden = true;
    $("visSel").hidden = true;
    $("visImg").src = `/api/vision/shot/${shot.id}?t=${Date.now()}`;
    $("visSelNote").textContent = `Снимок ${shot.width}×${shot.height}. Выделите мышью область — уйдёт только она.`;
  }
  const visCall = (fn) => async () => { try { await setShot(await fn()); } catch (e) { if (e.name !== "NotAllowedError") J.toast("Снимок не получился: " + e.message); } };
  $("visCapture").addEventListener("click", visCall(captureServer));
  $("visBrowser").addEventListener("click", visCall(captureBrowser));
  $("visUploadBtn").addEventListener("click", () => $("visUpload").click());
  $("visUpload").addEventListener("change", async (e) => {
    const f = e.target.files[0];
    e.target.value = "";
    if (f) visCall(() => upload(`/api/vision/upload?source=upload&name=${enc(f.name)}`, f))();
  });

  // Выделение области: прямоугольник мышью поверх картинки → crop [x, y, w, h] в пикселях снимка.
  function selectable(wrap, img, selBox, onCrop, size) {
    let start = null;
    const pt = (e) => { const r = wrap.getBoundingClientRect(); return { x: Math.max(0, Math.min(r.width, e.clientX - r.left)), y: Math.max(0, Math.min(r.height, e.clientY - r.top)), r }; };
    wrap.addEventListener("pointerdown", (e) => { start = pt(e); wrap.setPointerCapture(e.pointerId); });
    wrap.addEventListener("pointermove", (e) => {
      if (!start) return;
      const p = pt(e);
      const x = Math.min(start.x, p.x), y = Math.min(start.y, p.y), w = Math.abs(p.x - start.x), h = Math.abs(p.y - start.y);
      Object.assign(selBox.style, { left: x + "px", top: y + "px", width: w + "px", height: h + "px" });
      selBox.hidden = w < 4 || h < 4;
    });
    wrap.addEventListener("pointerup", (e) => {
      if (!start) return;
      const p = pt(e);
      const { width: W, height: H } = size();
      const kx = W / p.r.width, ky = H / p.r.height;          // пиксели на экране → пиксели снимка
      const x = Math.min(start.x, p.x), y = Math.min(start.y, p.y), w = Math.abs(p.x - start.x), h = Math.abs(p.y - start.y);
      start = null;
      if (w < 8 || h < 8) { selBox.hidden = true; onCrop(null); return; }
      onCrop([Math.round(x * kx), Math.round(y * ky), Math.round(w * kx), Math.round(h * ky)]);
    });
  }
  selectable($("visWrap"), $("visImg"), $("visSel"), (crop) => {
    vis.crop = crop;
    $("visSelNote").textContent = crop ? `Уйдёт область ${crop[2]}×${crop[3]}.` : "Уйдёт вся картинка. Выделите мышью область, чтобы отправить только её.";
  }, () => vis.shot || { width: 1, height: 1 });
  $("visClearHistory").addEventListener("click", async () => {
    if (!(await J.ask("Очистить историю анализов? Сами снимки не хранятся, удалятся только записи."))) return;
    try { await del("/api/vision/history"); loadVision(); } catch (e) { fail("Не очистилось")(e); }
  });
  $("visClearSel").addEventListener("click", () => { vis.crop = null; $("visSel").hidden = true; $("visSelNote").textContent = "Уйдёт вся картинка."; });
  $("visDrop").addEventListener("click", async () => {
    if (vis.shot) await del(`/api/vision/shot/${vis.shot.id}`).catch(() => {});
    vis.shot = null; $("visStage").hidden = true; $("visImg").removeAttribute("src");
    J.toast("Снимок удалён.");
  });
  $("visSave").addEventListener("click", async () => {
    if (!vis.shot) return;
    try { const r = await J.postJSON("/api/vision/save", { shot_id: vis.shot.id, name: "" }); J.toast("Снимок сохранён: " + r.path); }
    catch (e) { fail("Не сохранился")(e); }
  });
  $("visAnalyze").addEventListener("click", async () => {
    if (!vis.shot || vis.busy) return;
    const t = (vis.info && vis.info.target) || {};
    if (t.error) { J.toast(t.error); return; }
    if (t.external && !(await J.ask(`Снимок${vis.crop ? " (выделенная область)" : ""} уйдёт во внешний сервис: ${t.where}. Отправить?`))) return;
    vis.busy = true;
    const b = $("visAnalyze");
    b.disabled = true; const label = b.textContent; b.textContent = "Смотрю…";
    const ans = $("visAnswer");
    ans.hidden = false; ans.classList.add("loading"); ans.setAttribute("aria-busy", "true");
    ans.innerHTML = `<div class="vis-wait"><span class="dots"><i></i><i></i><i></i></span>Смотрю на ${vis.crop ? "выделенную область" : "снимок"}…</div>` +
      `<div class="skel" style="width:80%"></div><div class="skel" style="width:92%"></div><div class="skel" style="width:55%"></div>`;
    try {
      const r = await J.postJSON("/api/vision/analyze", { shot_id: vis.shot.id, question: $("visQuestion").value, mode: $("visMode").value, crop: vis.crop });
      ans.hidden = false;
      ans.innerHTML = J.markdown(r.answer);
      ans.append(el("div", { class: "muted small", text: `Смотрел ${J.BRAIN_NAMES[r.brain] || r.brain}${r.model ? " (" + r.model + ")" : ""}, картинка ${r.width}×${r.height}.` }),
        el("div", { class: "key-row" },
          btn("Обсудить в разговоре", () => { if (J.waitAnswer()) return; visDlg.close(); J.send(`Вот что ты увидел на снимке${$("visQuestion").value ? ` (вопрос: «${$("visQuestion").value}»)` : ""}:\n\n${r.answer}\n\nОбъясни подробнее, что делать.`); }, "btn"),
          btn("Решение — в память", () => offerSolution(r.answer), "btn ghost")));
      loadVision();
    } catch (e) {
      ans.hidden = false; ans.innerHTML = ""; ans.append(el("p", { class: "error", text: e.message.replace(/^\d+ /, "") }));
    } finally { vis.busy = false; b.disabled = false; b.textContent = label; ans.classList.remove("loading"); ans.removeAttribute("aria-busy"); }
  });
  // Решение ошибки — в память, только после «Сохранить» в карточке.
  async function offerSolution(answer) {
    const first = answer.replace(/[#*`>_]/g, "").split(/\n+/).map((s) => s.trim()).filter(Boolean).slice(0, 3).join(" ").slice(0, 400);
    const text = await J.askText("Сохранить в память такое решение? Поправьте текст, если нужно:", "Решение проблемы с экрана: " + first, { title: "Сохранить решение", ok: "Сохранить", area: true });
    if (!text || !text.trim()) return;
    J.postJSON("/api/memory", { text: text.trim(), category: "tech", source: "анализ снимка экрана" })
      .then(() => J.toast("Решение сохранено в память.")).catch(fail("Не сохранилось"));
  }

  // Просьба Джарвиса посмотреть на экран (look_at_screen): кнопка делает снимок, его видно до отправки,
  // можно выделить область или отказаться. Без нажатия снимок не делается.
  J.confirmKinds.screenshot = (ev, { row, box, answer, button }) => {
    let shot = null, crop = null;
    const note = el("div", { class: "muted small", text: ev.payload && ev.payload.where ? `Анализ: ${ev.payload.where}.` : "" });
    box.append(note);
    const take = async (how) => {
      try {
        shot = how === "browser" ? await captureBrowser() : await captureServer();
      } catch (e) { if (e.name !== "NotAllowedError") J.toast("Снимок не получился: " + e.message); return; }
      row.innerHTML = "";
      const wrap = el("div", { class: "shot-wrap" });
      const img = el("img", { alt: "Снимок экрана для Джарвиса", src: `/api/vision/shot/${shot.id}?t=${Date.now()}` });
      const sel = el("div", { class: "vis-sel", hidden: true });
      wrap.append(img, sel);
      const hint = el("div", { class: "muted small", text: "Это уйдёт на анализ. Выделите мышью область, чтобы отправить только её." });
      selectable(wrap, img, sel, (c) => { crop = c; hint.textContent = c ? `Уйдёт область ${c[2]}×${c[3]}.` : "Уйдёт весь снимок."; }, () => shot);
      box.insertBefore(el("div", {}, wrap, hint), row);
      button("Отправить на анализ", "primary", () => answer(true, { shot_id: shot.id, crop }));
      button("Не отправлять", "ghost", () => { del(`/api/vision/shot/${shot.id}`).catch(() => {}); answer(false); });
    };
    const first = button("Сделать снимок", "primary", () => take("server"));
    if (navigator.mediaDevices && navigator.mediaDevices.getDisplayMedia) button("Выбрать окно…", "", () => take("browser"));
    button("Отказать", "ghost", () => answer(false));
    return first;
  };
  J.on("vision_shot", () => J.toast("Снимок экрана сделан (по вашей кнопке).", "ok"));

  // ================= запуск =================
  J.on("ready", () => {
    loadDashboard().catch((e) => { $("homeHint").textContent = "Панель не загрузилась: " + e.message; });
    J.api("/api/memory/stats").then((s) => { mem.categories = s.categories || {}; }).catch(() => {});
  });
})();
