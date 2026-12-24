/* Джарвис — окно чата: потоковые ответы, голос (распознавание и озвучка в браузере), напоминания. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const els = {
    messages: $("messages"), empty: $("empty"), input: $("input"), composer: $("composer"), send: $("send"),
    chatList: $("chatList"), newChat: $("newChat"), orb: $("orb"), stateText: $("stateText"),
    micToggle: $("micToggle"), speakToggle: $("speakToggle"), pushToTalk: $("pushToTalk"),
    interim: $("interim"), banner: $("banner"), sidebar: $("sidebar"), toggleSide: $("toggleSide"),
    memoryDialog: $("memoryDialog"), openMemory: $("openMemory"), toasts: $("toasts"),
    profileView: $("profileView"), reminderList: $("reminderList"), factList: $("factList"),
    assistantName: $("assistantName"), settingsDialog: $("settingsDialog"), openSettings: $("openSettings"),
    brainSelect: $("brainSelect"), speedSelect: $("speedSelect"), providerList: $("providerList"), offline: $("offline"), ollamaBox: $("ollamaBox"),
    modeToggle: $("modeToggle"), voiceBanner: $("voiceBanner"), appFoot: $("appFoot"), appVersion: $("appVersion"),
    quitApp: $("quitApp"), windowBox: $("windowBox"), closeToTray: $("closeToTray"), autostartBox: $("autostartBox"),
    hotkeyInput: $("hotkeyInput"), hotkeySave: $("hotkeySave"), windowNote: $("windowNote"), voiceBox: $("voiceBox"),
    winctlBox: $("winctlBox"), factSearch: $("factSearch"), factAdd: $("factAdd"), memBackup: $("memBackup"),
    chatSearch: $("chatSearch"), searchBox: $("searchBox"), winctlToggle: $("winctlToggle"), confirms: $("confirms"),
    stopBtn: $("stopBtn"), brainChip: $("brainChip"), miniChip: $("miniChip"), ollamaChip: $("ollamaChip"), linkChip: $("linkChip"),
    voiceDialog: $("voiceDialog"), toolsDialog: $("toolsDialog"), monitorDialog: $("monitorDialog"),
    appDialog: $("appDialog"), aboutDialog: $("aboutDialog"), toolList: $("toolList"), toolStats: $("toolStats"),
    monGrid: $("monGrid"), monWarn: $("monWarn"), monModel: $("monModel"), monTools: $("monTools"), monAdvice: $("monAdvice"),
    speakToggleBox: $("speakToggleBox"), zoomValue: $("zoomValue"), appNoWindow: $("appNoWindow"),
    aboutList: $("aboutList"), aboutName: $("aboutName"), aboutVersion: $("aboutVersion"), emptyName: $("emptyName"),
    homeState: $("homeState"), homeTask: $("homeTask"),
    widgetRow: $("widgetRow"), widgetBox: $("widgetBox"), widgetSize: $("widgetSize"),
    voiceDock: $("voiceDock"), vdMic: $("vdMic"), vdStage: $("vdStage"), vdLevel: $("vdLevel"), vdMode: $("vdMode"), vdStop: $("vdStop"),
  };
  const BRAIN_NAMES = { claude: "Claude", gemini: "Gemini", grok: "Grok", ollama: "Ollama", minibrain: "JARVIS MiniBrain" };
  // События окна для разделов из features.js: события сервера (memory_proposal, documents_changed, …),
  // а также view, answered, ready.
  const listeners = {};
  const on = (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); };
  function emit(type, ev) {
    for (const fn of listeners[type] || []) { try { fn(ev); } catch (e) { console.warn("Джарвис:", type, e); } }
  }
  const core = window.AltronCore || { attach() {}, setState() {}, kick() {} };
  for (const o of document.querySelectorAll(".orb")) core.attach(o);

  const state = {
    chatId: localStorage.getItem("altron.chat") || null,
    busy: false,
    speakOn: localStorage.getItem("altron.speak") !== "off",
    micOn: false,
    speaking: false,
    followUntil: 0,
    pendingFollow: false,
    voice: { wake_words: ["джарвис"], follow_up_seconds: 8, lang: "ru-RU" },
    // Голос на этом компьютере: движки распознавания и озвучки (раздел «Голос»)
    engines: { stt_engine: "browser", tts_engine: "browser", piper_voice: "", browser_voice: "", rate: 1, pitch: 1, volume: 1,
               stream_sentences: true, vad_silence_ms: 900, vad_threshold: 0.015, mode: "wake", barge_in: true,
               barge_ratio: 2.5, dialog_idle_s: 60, lang_mode: "fixed", adaptive_vad: true },
    // Своё окно Джарвиса (pywebview) — не браузер: ссылки, масштаб и голос там работают чуть иначе.
    desktop: !!window.pywebview,
    modelLoading: "",
    ollama: null,
    // Что сейчас делает ядро, пока идёт ответ: processing — отправка и подготовка, thinking — модель думает
    // и пишет, executing — выполняет команду (инструмент). errorUntil — сколько ещё показывать ошибку.
    phase: "processing",
    action: "",            // какая команда выполняется (подпись на виджете)
    widgetAt: 0,           // когда нажали на виджет: его просьбы и ошибки показывает это окно
    errorUntil: 0,
    transcribing: false,
    activeBrain: null,
    brainName: "",
    speechGen: 0,          // растёт при «замолчи»: недосказанное старым ответом уже не озвучивается
    dialogUntil: 0,        // режим «диалог»: до какого времени микрофон ждёт следующей фразы
    queuedVoice: "",       // голосовая просьба, сказанная, пока шёл прошлый ответ
    localVoice: { installed: false, models: [], offer: null },   // можно ли слушать без распознавания браузера
    heardLang: "",         // язык последней фразы (Whisper, «язык — сам»)
    view: "home",          // home — главная панель, chat — разговор
  };

  // ---------- виджет: ядро поверх окон ----------
  // Виджет (widget.js) повторяет это окно: сюда — что изменилось, дальше /api/app/core → события → виджет.
  // Просьбы идут по одной, поэтому виджет не застрянет в прошлом состоянии; промежуточные склеиваются.
  const IDLE = '["idle","",false]';
  const mirror = { on: false, sent: IDLE, next: null, busy: false, kick: 0, kickAt: 0 };
  async function mirrorSend(change) {
    if (!mirror.on) return;
    mirror.next = { ...mirror.next, ...change };
    if (mirror.busy) return;
    mirror.busy = true;
    try {
      while (mirror.next) {
        const body = JSON.stringify(mirror.next);
        mirror.next = null;
        await fetch("/api/app/core", { method: "POST", headers: { "Content-Type": "application/json" }, body });
      }
    } catch { mirror.next = null; mirror.sent = ""; }   // Джарвис не ответил — состояние уйдёт со следующей проверкой
    finally { mirror.busy = false; }
  }
  function mirrorState(name, label, mic) {
    const key = JSON.stringify([name, label, mic]);
    if (!mirror.on || key === mirror.sent) return;
    mirror.sent = key;
    mirrorSend({ state: name, label, mic });
  }
  function mirrorKick(v) {
    if (!mirror.on) return;
    mirror.kick = Math.min(1, mirror.kick + v);
    if (Date.now() - mirror.kickAt < 100) return;       // не чаще 10 раз в секунду
    mirror.kickAt = Date.now();
    mirrorSend({ kick: mirror.kick });
    mirror.kick = 0;
  }
  const ownKick = core.kick.bind(core);
  core.kick = (v = 0.4) => { ownKick(v); mirrorKick(v); };
  // Страница закрывается посреди ответа или записи — виджет не должен «слушать» вечно.
  window.addEventListener("pagehide", () => {
    if (!mirror.on || mirror.sent === IDLE) return;
    navigator.sendBeacon("/api/app/core", new Blob([JSON.stringify({ state: "idle", label: "", mic: false })], { type: "application/json" }));
  });

  // ---------- своё окно (Windows: WebView2) ----------
  const desktopApi = () => (window.pywebview && window.pywebview.api) || null;
  window.addEventListener("pywebviewready", () => { state.desktop = true; document.documentElement.classList.add("desktop"); });
  if (state.desktop) document.documentElement.classList.add("desktop");

  // Чужие ссылки — в обычный браузер, а не внутрь окна Джарвиса.
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("a[href]");
    if (!a || !state.desktop) return;
    let url;
    try { url = new URL(a.href, location.href); } catch { return; }
    if (url.origin === location.origin || !/^https?:$/.test(url.protocol)) return;
    const api = desktopApi();
    if (api && api.open_external) { e.preventDefault(); api.open_external(url.href); }
  });

  // Масштаб окна: Ctrl+плюс, Ctrl+минус, Ctrl+0 (в браузере этим занимается сам браузер).
  const ZOOMS = [0.67, 0.75, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2];
  function applyZoom(z) {
    document.documentElement.style.zoom = z === 1 ? "" : String(z);
    localStorage.setItem("altron.zoom", String(z));
    if (els.zoomValue) els.zoomValue.textContent = Math.round(z * 100) + "%";
    if (core.refresh) core.refresh();
  }
  function stepZoom(dir) {
    const cur = parseFloat(localStorage.getItem("altron.zoom")) || 1;
    let i = ZOOMS.findIndex((z) => z >= cur - 0.001);
    if (i < 0) i = ZOOMS.indexOf(1);
    applyZoom(dir === 0 ? 1 : ZOOMS[Math.max(0, Math.min(ZOOMS.length - 1, i + dir))]);
  }
  if (state.desktop) applyZoom(parseFloat(localStorage.getItem("altron.zoom")) || 1);
  document.addEventListener("keydown", (e) => {
    if (!state.desktop || !(e.ctrlKey || e.metaKey)) return;
    if (e.key === "+" || e.key === "=") stepZoom(1);
    else if (e.key === "-" || e.key === "_") stepZoom(-1);
    else if (e.key === "0") stepZoom(0);
    else return;
    e.preventDefault();
  });

  // ---------- сервер ----------
  async function api(path, opts = {}) {
    const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
    if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
    return res.json();
  }

  // Поток событий (SSE) из ответа fetch: ответ модели, ход скачивания модели.
  async function readSSE(res, onEvent) {
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let cut;
      while ((cut = buf.indexOf("\n\n")) >= 0) {
        const raw = buf.slice(0, cut);
        buf = buf.slice(cut + 2);
        const data = raw.split("\n").filter((l) => l.startsWith("data: ")).map((l) => l.slice(6)).join("\n");
        if (data) onEvent(JSON.parse(data));
      }
    }
  }

  // ---------- безопасный markdown ----------
  const esc = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // Значок из набора в index.html: icon("copy") → <svg class="i"><use href="#i-copy"/></svg>
  const icon = (name) => `<svg class="i" aria-hidden="true"><use href="#i-${name}"/></svg>`;

  function inline(s) {
    s = esc(s);
    s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
    s = s.replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
    s = s.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?:;]|$)/g, "$1<i>$2</i>");
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
    return s;
  }

  function markdown(src) {
    const out = [];
    const lines = src.replace(/\r/g, "").split("\n");
    let i = 0;
    let para = [];
    const flush = () => { if (para.length) { out.push(`<p>${para.map(inline).join("<br>")}</p>`); para = []; } };
    while (i < lines.length) {
      const line = lines[i];
      const fence = line.match(/^```\s*([\w+-]*)/);
      if (fence) {
        flush();
        const code = [];
        i++;
        while (i < lines.length && !lines[i].startsWith("```")) code.push(lines[i++]);
        i++;
        const lang = esc(fence[1] || "код");
        out.push(`<div class="code-block"><div class="code-head"><span>${lang}</span><button type="button" class="mini copy-code" title="Копировать код">` +
          `${icon("copy")}<span>Копировать</span></button></div><pre><code>${esc(code.join("\n"))}</code></pre></div>`);
        continue;
      }
      // таблица: | a | b | и строка-разделитель | --- | --- |
      if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
        flush();
        const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
        const head = cells(line);
        i += 2;
        const rows = [];
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(cells(lines[i++]));
        out.push(`<table><thead><tr>${head.map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>` +
          rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("") + "</tbody></table>");
        continue;
      }
      if (/^\s*>\s?/.test(line)) {
        flush();
        const q = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) q.push(lines[i++].replace(/^\s*>\s?/, ""));
        out.push(`<blockquote>${q.map(inline).join("<br>")}</blockquote>`);
        continue;
      }
      if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { flush(); out.push("<hr>"); i++; continue; }
      const h = line.match(/^(#{1,3})\s+(.*)/);
      if (h) { flush(); out.push(`<h${h[1].length + 1}>${inline(h[2])}</h${h[1].length + 1}>`); i++; continue; }
      if (/^\s*([-*•]|\d+[.)])\s+/.test(line)) {
        flush();
        const ordered = /^\s*\d+[.)]/.test(line);
        const items = [];
        while (i < lines.length && /^\s*([-*•]|\d+[.)])\s+/.test(lines[i])) {
          items.push(`<li>${inline(lines[i].replace(/^\s*([-*•]|\d+[.)])\s+/, ""))}</li>`);
          i++;
        }
        out.push(ordered ? `<ol>${items.join("")}</ol>` : `<ul>${items.join("")}</ul>`);
        continue;
      }
      if (!line.trim()) { flush(); i++; continue; }
      para.push(line);
      i++;
    }
    flush();
    return out.join("");
  }

  // Копирование: кнопки у блоков кода и под ответами.
  async function copyText(text, btn) {
    try { await navigator.clipboard.writeText(text); }
    catch {
      const t = document.createElement("textarea"); t.value = text; t.style.cssText = "position:fixed;opacity:0";
      document.body.append(t); t.select(); try { document.execCommand("copy"); } catch {} t.remove();
    }
    if (btn) {
      btn.classList.add("done");
      const label = btn.querySelector("span");
      const was = label ? label.textContent : "";
      if (label) label.textContent = "Скопировано";
      setTimeout(() => { btn.classList.remove("done"); if (label) label.textContent = was; }, 1400);
    }
  }
  document.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest(".copy-code");
    if (!b) return;
    const code = b.closest(".code-block").querySelector("code");
    copyText(code.textContent, b);
  });

  // ---------- сообщения ----------
  function fmtTime(ts) {
    if (!ts) return "";
    const d = new Date(ts);
    return isNaN(d) ? "" : d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  }

  // Кто ответил: «· Claude (claude-haiku-5-5)». В «Авто» модель у каждого ответа своя.
  const brainLabel = (brain, model) => (BRAIN_NAMES[brain] ? `· ${BRAIN_NAMES[brain]}${model ? ` (${model})` : ""}` : "");

  function addMessage(role, text, opts = {}) {
    els.empty.hidden = true; $("stageOrb").hidden = false;
    const wrap = document.createElement("div");
    wrap.className = `msg ${role}`;
    const tools = document.createElement("div");
    tools.className = "tools";
    for (const t of opts.tools || []) tools.appendChild(chip(t));
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    if (role === "user") bubble.textContent = text;
    else bubble.innerHTML = markdown(text || "");
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = [fmtTime(opts.ts), opts.channel === "voice" ? "· голосом" : opts.channel === "telegram" ? "· Telegram" : "",
      brainLabel(opts.brain, opts.model)].filter(Boolean).join(" ");
    if (role === "assistant") wrap.appendChild(tools);
    wrap.appendChild(bubble);
    if (opts.error) wrap.appendChild(errorBox(opts.error));
    wrap.appendChild(meta);
    if (role === "assistant" && text) meta.appendChild(exportRow(text));
    els.messages.appendChild(wrap);
    scrollDown();
    return { wrap, bubble, tools, meta };
  }

  // Ответ — в документ рабочей папки (PDF, DOCX, Markdown): кнопками под ответом.
  function exportRow(text) {
    const row = document.createElement("span");
    row.className = "msg-actions";
    const copy = document.createElement("button");
    copy.type = "button"; copy.className = "mini"; copy.title = "Копировать ответ";
    copy.innerHTML = `${icon("copy")}<span>Копировать</span>`;
    copy.addEventListener("click", () => copyText(text, copy));
    row.append(copy);
    for (const [fmt, label] of [["pdf", "PDF"], ["docx", "DOCX"], ["md", "MD"]]) {
      const b = document.createElement("button");
      b.type = "button"; b.className = "mini"; b.innerHTML = `${icon("download")}<span>${label}</span>`; b.title = `Сохранить ответ в ${label} в рабочей папке`;
      b.addEventListener("click", async () => {
        const d = new Date();
        const pad = (n) => String(n).padStart(2, "0");
        const stamp = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}-${pad(d.getMinutes())}`;
        const title = text.replace(/[#*`>_]/g, "").trim().split("\n")[0].slice(0, 80);
        b.disabled = true;
        try {
          const r = await postJSON("/api/documents/export", { path: `Ответы/Ответ Джарвиса ${stamp}`, content: text, format: fmt, title });
          toast(`Сохранено в рабочую папку: ${r.doc.path}`, "ok");
        } catch (e) { toast("Не сохранилось: " + e.message, "error"); }
        finally { b.disabled = false; }
      });
      row.append(b);
    }
    return row;
  }

  function chip(label, live = false) {
    const c = document.createElement("span");
    c.className = "tool-chip" + (live ? " live" : "");
    c.textContent = label;
    return c;
  }

  function errorBox(text) {
    const e = document.createElement("div");
    e.className = "error";
    e.textContent = text;
    return e;
  }

  function scrollDown() { els.messages.scrollTop = els.messages.scrollHeight; }

  function clearMessages() {
    for (const n of [...els.messages.children]) if (n !== els.empty) n.remove();
    els.empty.hidden = false; $("stageOrb").hidden = true;
    if (core.refresh) core.refresh();
  }

  const STATE_TEXT = { listening: "слушаю", processing: "обрабатываю…", thinking: "думаю…",
                       executing: "выполняю команду…", speaking: "говорю", error: "ошибка" };
  function setOrb(s) {
    for (const o of document.querySelectorAll(".orb")) o.dataset.state = s;
    document.documentElement.dataset.state = s;
    core.setState(s);
    const idle = state.modelLoading ? "загружаю модель…" : state.micOn ?
      (voiceMode() === "dialog" ? "слушаю — говорите" : "жду слова «Джарвис»") : "готов";
    els.stateText.textContent = s === "idle" ? idle : STATE_TEXT[s] || s;
    if (els.homeState) els.homeState.textContent = els.stateText.textContent;
    els.stopBtn.hidden = !(state.busy || state.speaking);
    mirrorState(s, s === "idle" ? "" : s === "executing" && state.action ? state.action : els.stateText.textContent,
                !!(state.micOn || ptt || (local.once && local.stream)));
    updateDock();
  }

  // Текущая задача — строка под ядром на главной: что делается сейчас или что было последним.
  function setTask(text) { if (els.homeTask) { els.homeTask.textContent = text; els.homeTask.title = text; } }
  const quoteShort = (t) => "«" + (t.length > 70 ? t.slice(0, 69) + "…" : t) + "»";

  function refreshOrb() {
    if (state.speaking) setOrb("speaking");
    else if (state.busy) setOrb(state.phase);
    else if (state.transcribing) setOrb("processing");
    else if (Date.now() < state.errorUntil) setOrb("error");
    else if (Date.now() < state.followUntil || ptt || (local.once && local.stream) || local.talking ||
             (state.micOn && voiceMode() === "dialog")) setOrb("listening");
    else setOrb("idle");
  }
  function showError() { state.errorUntil = Date.now() + 4000; refreshOrb(); }

  // ---------- разговоры ----------
  // Разговоры по датам: сегодня, вчера, неделя, месяц, раньше.
  function dateGroup(iso) {
    const d = new Date(iso);
    if (isNaN(d)) return "Раньше";
    const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
    const diff = Math.round((day(new Date()) - day(d)) / 86400000);
    return diff <= 0 ? "Сегодня" : diff === 1 ? "Вчера" : diff < 7 ? "На этой неделе" : diff < 31 ? "В этом месяце" : "Раньше";
  }
  async function loadChats() {
    let chats = [];
    try { chats = await api("/api/chats"); } catch { return; }
    els.chatList.innerHTML = "";
    if (!chats.length) {
      els.chatList.innerHTML = `<div class="empty-state">${icon("chat")}<span>Разговоров пока нет.<br>Начните новый — он появится здесь.</span></div>`;
      return;
    }
    let group = "";
    for (const c of chats) {
      const g = dateGroup(c.updated || c.created);
      if (g !== group) {
        group = g;
        const h = document.createElement("div"); h.className = "chat-group"; h.textContent = g;
        els.chatList.appendChild(h);
      }
      const b = document.createElement("div");
      b.className = "chat-item" + (c.id === state.chatId ? " active" : "");
      b.tabIndex = 0; b.setAttribute("role", "button");
      b.innerHTML = `<span class="t"></span><span class="when"></span><button class="del" type="button" title="Удалить разговор" aria-label="Удалить разговор">${icon("trash")}</button>`;
      b.querySelector(".t").textContent = c.title || "Без названия";
      b.title = c.title || "";
      const d = new Date(c.updated || c.created);
      b.querySelector(".when").textContent = isNaN(d) ? "" : g === "Сегодня" || g === "Вчера"
        ? d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" }) : d.toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
      const open = () => { openChat(c.id); showView("chat"); els.sidebar.classList.remove("open"); };
      b.addEventListener("click", (e) => {
        if (e.target.closest(".del")) return deleteChat(c.id);
        open();
      });
      b.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && e.target === b) { e.preventDefault(); open(); } });
      els.chatList.appendChild(b);
    }
  }

  let chatTurn = 0;
  async function openChat(id) {
    clearMessages();
    state.chatId = id;
    const turn = ++chatTurn;   // быстро открыли другой разговор — опоздавший ответ не подмешивается
    if (!id) { localStorage.removeItem("altron.chat"); loadChats(); return; }
    try {
      const chat = await api(`/api/chats/${encodeURIComponent(id)}`);
      if (turn !== chatTurn) return;
      localStorage.setItem("altron.chat", id);
      for (const m of chat.messages) addMessage(m.role, m.text, m);
    } catch {
      if (turn !== chatTurn) return;
      state.chatId = null;
      localStorage.removeItem("altron.chat");
    }
    loadChats();
  }

  async function deleteChat(id) {
    if (!(await ask("Удалить этот разговор? Его нельзя будет вернуть.", { title: "Удалить разговор", ok: "Удалить", danger: true }))) return;
    await api(`/api/chats/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (id === state.chatId) openChat(null); else loadChats();
  }

  // ---------- отправка и потоковый ответ ----------
  async function send(text, viaVoice = false, opts = {}) {
    text = text.trim();
    if (!text || state.busy) return;
    showView("chat");
    state.busy = true;
    state.busyChat = state.chatId;   // «Стоп» — этому разговору, даже если открыли другой
    const turn = chatTurn;
    state.phase = "processing";
    els.send.disabled = true;
    refreshOrb();
    addMessage("user", text, { ts: new Date().toISOString(), channel: viaVoice ? "voice" : "web" });
    setTask(quoteShort(text) + " · обрабатываю");
    const ans = addMessage("assistant", "");
    ans.bubble.classList.add("cursor");
    let full = "";
    let brain = "", model = "";
    let liveChip = null;
    const speaker = viaVoice && state.speakOn ? new SentenceSpeaker(state.engines.stream_sentences !== false) : null;

    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, chat_id: state.chatId, voice: viaVoice,
                               ...(opts.allowDocs && opts.allowDocs.length ? { allow_docs: opts.allowDocs } : {}) }),
      });
      if (!res.ok || !res.body) throw new Error(`сервер ответил ${res.status}`);
      await readSSE(res, (ev) => {
          if (ev.type === "chat") {
            state.busyChat = ev.id;
            if (turn === chatTurn && state.chatId !== ev.id) { state.chatId = ev.id; localStorage.setItem("altron.chat", ev.id); }
            state.phase = "thinking"; refreshOrb();
          } else if (ev.type === "text") {
            if (state.phase !== "thinking") { state.phase = "thinking"; refreshOrb(); }
            if (liveChip) { liveChip.classList.remove("live"); liveChip = null; }
            full += ev.text;
            core.kick(0.06);
            ans.bubble.innerHTML = markdown(full);
            if (speaker) speaker.push(ev.text);
            scrollDown();
          } else if (ev.type === "tool") {
            if (liveChip) liveChip.classList.remove("live");
            const action = !["notice", "brain", "switch", "stopped", "compact"].includes(ev.name);
            liveChip = chip(ev.label, action);
            if (action) setTask(quoteShort(text) + " · " + ev.label);
            ans.tools.appendChild(liveChip);
            if (!action) liveChip = null;
            state.action = action ? ev.label : "";
            state.phase = action ? "executing" : "thinking"; refreshOrb();
            core.kick(0.35);
            scrollDown();
          } else if (ev.type === "done") {
            brain = ev.brain || ""; model = ev.model || "";
            if (brain && brain !== "minibrain") setBrainChip(brain);   // чип — про большую модель
          } else if (ev.type === "error") {
            showError();
            ans.wrap.insertBefore(errorBox(ev.message), ans.meta);
            if (speaker && !full) speaker.push("Не получилось. " + ev.message);
          }
      });
    } catch (err) {
      ans.wrap.insertBefore(errorBox("Джарвис не отвечает: похоже, он выключен. " +
        "Запусти Jarvis.exe снова и повтори сообщение."), ans.meta);
      els.offline.hidden = false;
      showError();
    } finally {
      if (liveChip) liveChip.classList.remove("live");
      ans.bubble.classList.remove("cursor");
      if (!full && !ans.wrap.querySelector(".error")) ans.bubble.innerHTML = "<p class='muted'>(пустой ответ)</p>";
      setTask(`Последняя команда: ${quoteShort(text)} · ${ans.wrap.querySelector(".error") ? "не выполнена" : "готово"}, ${fmtTime(new Date().toISOString())}`);
      ans.meta.textContent = [fmtTime(new Date().toISOString()), brainLabel(brain, model)].filter(Boolean).join(" ");
      if (full) ans.meta.appendChild(exportRow(full));
      if (speaker) speaker.end();
      state.busy = false;
      els.send.disabled = false;
      // Уходили в другой разговор и вернулись, пока Джарвис отвечал: показать готовый ответ.
      if (turn !== chatTurn && state.busyChat && state.chatId === state.busyChat) openChat(state.chatId);
      if (viaVoice) {
        // Можно продолжить без имени — но только когда Джарвис договорит.
        if (state.speaking || piperBusy() ||
            ("speechSynthesis" in window && (speechSynthesis.speaking || speechSynthesis.pending))) state.pendingFollow = true;
        else openFollowUp();
        touchDialog();
      }
      refreshOrb();
      loadChats();
      emit("answered", { chatId: state.busyChat, text: full });
      if (state.queuedVoice) { const q = state.queuedVoice; state.queuedVoice = ""; setTimeout(() => send(q, true), 30); }
    }
  }

  // ---------- озвучка ----------
  let ruVoice = null;
  function pickVoice() {
    if (!("speechSynthesis" in window)) return;
    const lang = (state.voice.lang || "ru-RU").slice(0, 2);
    const all = speechSynthesis.getVoices();
    const named = state.engines.browser_voice && all.find((v) => v.name === state.engines.browser_voice);
    const voices = all.filter((v) => v.lang && v.lang.toLowerCase().startsWith(lang));
    ruVoice = named || voices.find((v) => /google|milena|yuri|svetlana|dmitry|natural/i.test(v.name)) || voices[0] || null;
  }
  if ("speechSynthesis" in window) { pickVoice(); speechSynthesis.onvoiceschanged = pickVoice; }

  function speakable(text) {
    return text
      .replace(/```[\s\S]*?```/g, " (код — на экране) ")
      .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
      .replace(/https?:\/\/\S+/g, "ссылка")
      .replace(/[*_#`>|~]/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  // ---------- голос 2.0: режимы, перебивание, язык ----------
  // Режимы: button — только кнопка микрофона; dialog — микрофон слушает, имя не нужно, сам выключается после
  // тишины; wake — отзывается на имя «Джарвис» (как раньше). Перебивание (barge_in): пока Джарвис говорит,
  // микрофон не на паузе; громкий голос (свой STT) или фраза, не похожая на эхо (браузер), обрывает речь.
  const VL = window.VoiceLogic || null;
  const voiceMode = () => (["button", "dialog", "wake"].includes(state.engines.mode) ? state.engines.mode : "wake");
  const bargeOn = () => !!VL && state.engines.barge_in !== false && state.micOn && voiceMode() !== "button";
  const baseLang = () => state.voice.lang || "ru-RU";
  const spoken = { text: "", at: 0 };
  // Эхо сверяется только с текущей речью: прошлые ответы, после которых была тишина, не в счёт.
  function rememberSpoken(t) {
    if (!state.speaking && Date.now() - spoken.at > 2500) spoken.text = "";
    spoken.text = (spoken.text + " " + t).slice(-800); spoken.at = Date.now();
  }
  // Это Джарвис услышал сам себя? (говорит сейчас или только что договорил)
  function echoOf(text) {
    if (!VL || !spoken.text) return false;
    if (!state.speaking && Date.now() - spoken.at > 2500) return false;
    return VL.isEcho(text, spoken.text);
  }

  // Язык озвучки: в режиме «язык — сам» английский ответ читается английским голосом браузера.
  function speechLang(clean) {
    if (state.engines.lang_mode !== "auto" || !VL) return baseLang();
    const l = VL.guessLang(clean);
    return l && l !== baseLang().slice(0, 2) ? VL.bcp47(l) || baseLang() : baseLang();
  }
  function voiceFor(lang) {
    if (lang === baseLang()) return ruVoice;
    if (!("speechSynthesis" in window)) return null;
    const p = lang.slice(0, 2).toLowerCase();
    const vs = speechSynthesis.getVoices().filter((v) => v.lang && v.lang.toLowerCase().startsWith(p));
    return vs.find((v) => /google|natural|neural/i.test(v.name)) || vs[0] || null;
  }

  // Начало и конец речи — общие для озвучки браузера и Piper. Без перебивания микрофон на паузе,
  // пока Джарвис говорит, чтобы он не слушал сам себя.
  function speechStarted() { state.speaking = true; if (!bargeOn()) pauseListening(); refreshOrb(); }
  const piperBusy = () => piper.busy || piper.sources.size > 0 || piper.queue.length > 0 || !!piper.el;
  function speechMaybeEnded() {
    const browserBusy = "speechSynthesis" in window && (speechSynthesis.speaking || speechSynthesis.pending);
    if (browserBusy || piperBusy()) return;
    state.speaking = false;
    spoken.at = Date.now();
    if (state.pendingFollow) { state.pendingFollow = false; openFollowUp(); }
    resumeListening();
    touchDialog();
    refreshOrb();
  }

  function sayBrowser(clean, lang = baseLang()) {
    if (!("speechSynthesis" in window)) return;
    const u = new SpeechSynthesisUtterance(clean);
    u.lang = lang;
    const v = voiceFor(lang);
    if (v) u.voice = v;
    u.rate = 1.05 * (state.engines.rate || 1);
    u.pitch = state.engines.pitch || 1;
    u.volume = state.engines.volume ?? 1;
    u.onboundary = () => core.kick(0.4);       // каждое слово — вспышка ядра
    u.onstart = speechStarted;
    u.onend = u.onerror = speechMaybeEnded;
    rememberSpoken(clean);
    speechSynthesis.speak(u);
  }

  // Piper: фразы озвучиваются на этом компьютере; следующая готовится, пока играет текущая, и ставится
  // в очередь WebAudio встык — без пауз между предложениями. Громкость — GainNode, высота — playbackRate.
  const piper = { queue: [], busy: false, warned: false, gen: 0, ctx: null, gain: null, sources: new Set(), endAt: 0,
                  el: null, kick: null, an: null, buf: null, lvl: 0 };
  function audioOut() {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    if (!piper.ctx) {
      piper.ctx = new AC(); piper.gain = piper.ctx.createGain();
      // Анализатор между громкостью и выходом: ядро и полоски голоса двигаются от настоящего звука речи.
      try {
        piper.an = piper.ctx.createAnalyser(); piper.an.fftSize = 512; piper.an.smoothingTimeConstant = 0.5;
        piper.buf = new Float32Array(piper.an.fftSize);
        piper.gain.connect(piper.an); piper.an.connect(piper.ctx.destination);
      } catch { piper.an = null; piper.gain.connect(piper.ctx.destination); }
    }
    if (piper.ctx.state === "suspended") piper.ctx.resume().catch(() => {});
    piper.gain.gain.value = state.engines.volume ?? 1;
    return piper.ctx;
  }
  function sayPiper(clean) {
    const gen = piper.gen;
    rememberSpoken(clean);
    const job = { text: clean, audio: fetch("/api/voice/speak", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: clean }),
    }).then(async (r) => { if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status); return r.blob(); }) };
    job.audio.catch(() => {});
    piper.queue.push(job);
    if (!piper.busy) pumpPiper(gen);
  }
  async function pumpPiper(gen) {
    piper.busy = true;
    speechStarted();
    while (piper.queue.length && gen === piper.gen) {
      const job = piper.queue[0];
      let blob = null;
      try { blob = await job.audio; } catch (e) {
        if (!piper.warned) { piper.warned = true; toast("Piper не озвучил (" + e.message + ") — говорю голосом браузера."); }
      }
      if (gen !== piper.gen) break;
      piper.queue.shift();
      if (!blob) { sayBrowser(job.text); continue; }
      if (!(await schedulePiper(blob, gen))) await playPiperElement(blob, gen);
    }
    if (gen === piper.gen) { piper.busy = false; speechMaybeEnded(); }
  }
  async function schedulePiper(blob, gen) {
    const ctx = audioOut();
    if (!ctx) return false;
    let buf;
    try { buf = await ctx.decodeAudioData(await blob.arrayBuffer()); } catch { return false; }
    if (gen !== piper.gen) return true;
    const src = ctx.createBufferSource();
    src.buffer = buf;
    // Высота голоса: сервер растянул фразу в pitch раз, здесь она играет в pitch раз быстрее —
    // длительность та же, голос ниже или выше.
    const pitch = state.engines.pitch || 1;
    src.playbackRate.value = pitch;
    src.connect(piper.gain);
    const at = Math.max(ctx.currentTime + 0.03, piper.endAt);
    src.start(at);
    piper.endAt = at + buf.duration / pitch;
    piper.sources.add(src);
    if (!piper.kick) piper.kick = setInterval(voicePulse, 80);
    src.onended = () => {
      piper.sources.delete(src);
      if (!piper.sources.size && piper.kick) { clearInterval(piper.kick); piper.kick = null; speakLevel(0); }
      if (gen === piper.gen) speechMaybeEnded();
    };
    return true;
  }
  // Громкость речи 12 раз в секунду: толчок ядру пропорционален голосу, полоски дока — тоже.
  // Без анализатора — ровные толчки, как раньше.
  function voicePulse() {
    if (!piper.an) { core.kick(0.08); return; }
    piper.an.getFloatTimeDomainData(piper.buf);
    let sum = 0;
    for (let i = 0; i < piper.buf.length; i++) sum += piper.buf[i] * piper.buf[i];
    const rms = Math.sqrt(sum / piper.buf.length);
    const v = Math.min(1, rms * 5);
    piper.lvl = piper.lvl * 0.4 + v * 0.6;
    if (piper.lvl > 0.04) core.kick(0.05 + piper.lvl * 0.22);
    speakLevel(piper.lvl);
  }
  function speakLevel(v) {
    if (!els.voiceDock) return;
    els.voiceDock.style.setProperty("--lvl", v.toFixed(2));
    els.voiceDock.dataset.speaking = v > 0 ? "live" : state.speaking ? "1" : "0";
  }
  // Запасной путь (нет WebAudio или формат не разобрался): обычный <audio>.
  function playPiperElement(blob, gen) {
    return new Promise((resolve) => {
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audio.volume = state.engines.volume ?? 1;
      const pitch = state.engines.pitch || 1;
      if (pitch !== 1) { audio.preservesPitch = false; audio.webkitPreservesPitch = false; audio.playbackRate = pitch; }
      piper.el = audio;
      const kick = setInterval(() => core.kick(0.25), 250);
      const done = () => { clearInterval(kick); URL.revokeObjectURL(url); if (piper.el === audio) piper.el = null; resolve(); };
      audio.onended = audio.onerror = done;
      if (gen !== piper.gen) { done(); return; }
      audio.play().catch(done);
    });
  }

  function say(text) {
    if (!state.speakOn) return;
    const clean = speakable(text);
    if (!clean) return;
    const lang = speechLang(clean);
    if (state.engines.tts_engine === "piper" && state.engines.piper_voice && lang === baseLang()) sayPiper(clean);
    else sayBrowser(clean, lang);
  }

  function openFollowUp() { state.followUntil = Date.now() + state.voice.follow_up_seconds * 1000; }

  // Диалог: микрофон сам выключается после dialog_idle_s секунд тишины.
  function touchDialog() { state.dialogUntil = Date.now() + (state.engines.dialog_idle_s || 60) * 1000; }
  function checkDialogIdle() {
    if (!state.micOn || voiceMode() !== "dialog" || state.busy || state.speaking || state.transcribing || local.talking) return;
    if (state.dialogUntil && Date.now() > state.dialogUntil) {
      setMic(false);
      toast(`Диалог завершён: ${state.engines.dialog_idle_s || 60} с тишины — микрофон выключен.`);
    }
  }

  function stopSpeaking() {
    if ("speechSynthesis" in window) speechSynthesis.cancel();
    state.speechGen += 1;                     // недосказанные предложения этого ответа уже не озвучиваются
    piper.gen += 1; piper.queue = []; piper.busy = false; piper.endAt = 0;
    for (const s of piper.sources) { try { s.onended = null; s.stop(); } catch {} }
    piper.sources.clear();
    if (piper.kick) { clearInterval(piper.kick); piper.kick = null; }
    speakLevel(0);
    if (piper.el) { try { piper.el.pause(); } catch {} piper.el = null; }
    state.speaking = false;
    resumeListening();
    refreshOrb();
  }

  // Человек перебил Джарвиса: замолчать, остановить ответ и слушать без имени.
  function bargeIn() {
    const wasBusy = state.busy;
    stopSpeaking();
    state.pendingFollow = false;
    openFollowUp();
    touchDialog();
    if (wasBusy) stopAnswer();
    setDockNote("перебили — слушаю");
  }

  // Говорит ответ по предложениям, пока он ещё печатается.
  class SentenceSpeaker {
    constructor(stream = true) { this.buf = ""; this.inCode = false; this.stream = stream; this.gen = state.speechGen; }
    say(t) { if (this.gen === state.speechGen) say(t); }
    push(chunk) {
      this.buf += chunk;
      if (!this.stream) return;                 // «говорить по предложениям» выключено — весь ответ в конце
      for (;;) {
        const m = this.buf.match(/^([\s\S]*?[.!?…:;\n])(\s+)/);
        if (!m) break;
        const sentence = m[1];
        this.buf = this.buf.slice(m[0].length);
        const fences = (sentence.match(/```/g) || []).length;
        if (this.inCode) { if (fences % 2) this.inCode = false; continue; }
        if (fences % 2) { this.inCode = true; continue; }
        this.say(sentence);
      }
    }
    end() { if (!this.inCode && this.buf.trim()) this.say(this.buf); this.buf = ""; }
  }

  // ---------- распознавание речи ----------
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  let rec = null;
  let recPaused = false;
  let ptt = null;

  const norm = (s) => s.toLowerCase().replace(/ё/g, "е").replace(/[.,!?;:«»"“”—–-]+/g, " ").replace(/\s+/g, " ").trim();
  const STOP_WORDS = new Set(["стоп", "хватит", "замолчи", "тихо", "stop"]);

  // Просьба без имени («Джарвис, открой браузер» → «открой браузер»; "" — только позвали); null — говорят не с ним.
  const names = () => state.voice.wake_words.map(norm).filter(Boolean);
  const addressed = (text) => (VL ? VL.address(text, names()) : null);
  // Имя не обязательно (кнопка, диалог), но если его сказали — в просьбе оно лишнее.
  const withoutName = (text) => addressed(text) || text.trim();

  // Голосовая просьба: пока идёт ответ, она ждёт его конца (перебивание сначала останавливает ответ).
  function sendVoice(text) {
    if (state.busy) { state.queuedVoice = text; return; }
    send(text, true);
  }

  // at — когда человек начал говорить: продолжение разговора считается по началу фразы, а не по концу распознавания.
  function onHeard(text, at = Date.now()) {
    const t = norm(text);
    if (!t) return;
    if (STOP_WORDS.has(t)) { stopSpeaking(); state.followUntil = 0; refreshOrb(); return; }
    touchDialog();
    if (voiceMode() === "dialog") { state.followUntil = 0; sendVoice(withoutName(text)); return; }   // имя не нужно
    const request = addressed(text);
    if (request !== null) {
      if (!request) {                                   // позвали по имени — ждём просьбу
        openFollowUp();
        // «Джарвис… открой браузер» с паузой: человек уже говорит просьбу — не перебивать его ответом
        if (!local.talking && !local.queue.length) say("Слушаю.");
        refreshOrb();
        return;
      }
      state.followUntil = 0;
      if (STOP_WORDS.has(norm(request))) { stopSpeaking(); return; }     // «Джарвис, стоп»
      sendVoice(request);
    } else if (at < state.followUntil) {                // продолжение разговора без имени
      state.followUntil = 0;
      sendVoice(text.trim());
    } else {                                            // расслышал, но просьба не ему — видно, почему молчит
      const said = text.trim();
      setDockNote(`«${said.length > 40 ? said.slice(0, 40) + "…" : said}» — начните с имени «Джарвис»`);
    }
  }

  // В своём окне (WebView2) браузерное распознавание речи Microsoft не поддерживает. Тогда предлагаем слушать
  // на этом компьютере: одна кнопка скачивает русскую модель и включает её. Второй путь — тот же Джарвис
  // в Edge или Chrome: память, разговоры и настройки там общие.
  const canLocalStt = () => !!(state.localVoice.installed && (state.localVoice.models.length || state.localVoice.offer));
  const mkButton = (text, cls, onClick) => {
    const b = document.createElement("button");
    b.type = "button"; b.className = "btn " + cls; b.textContent = text;
    b.addEventListener("click", onClick);
    return b;
  };
  function voiceFallback(reason) {
    if (!state.desktop && !canLocalStt()) return false;
    if (voiceSetup.busy) { els.voiceBanner.hidden = false; return true; }   // уже скачивается
    const buttons = [];
    if (canLocalStt()) buttons.push(mkButton(localSetupLabel(), "primary", () => setupLocalVoice(els.voiceBanner)));
    if (state.desktop) buttons.push(mkButton("Открыть голосовой режим в браузере", canLocalStt() ? "ghost" : "primary",
      () => { const a = desktopApi(); if (a) a.open_in_browser(); els.voiceBanner.hidden = true; }));
    fillVoiceBanner(els.voiceBanner, reason + (canLocalStt()
      ? " Джарвис может слушать сам, на этом компьютере: интернет для этого не нужен, звук никуда не уходит."
      : " Говорить голосом можно в браузере Edge или Chrome — там тот же Джарвис, с той же памятью и разговорами. " +
        "Чтобы он слушал прямо в окне, нужно распознавание на этом компьютере: как поставить, написано в разделе «Голос»."), buttons);
    tellFromWidget();
    return true;
  }
  function fillVoiceBanner(box, text, buttons, extra) {
    box.innerHTML = "";
    const t = document.createElement("div");
    t.textContent = text;
    const row = document.createElement("div");
    row.className = "key-row";
    row.append(...buttons);
    if (box === els.voiceBanner && !voiceSetup.busy) row.append(mkButton("Закрыть", "ghost", () => { box.hidden = true; }));
    box.append(t);
    if (extra) box.append(extra);
    if (row.childElementCount) box.append(row);
    box.hidden = false;
  }

  const voiceSetup = { busy: false };
  const localModel = () => state.localVoice.models[0] || state.localVoice.offer.name;
  const localSetupLabel = () => (state.localVoice.models.length ? "Включить голос на этом компьютере"
    : `Включить голос на этом компьютере (скачать ${state.localVoice.offer.mb} МБ)`);
  // Скачать модель (если её нет), проверить и включить. box — где показывать ход: баннер или раздел «Голос».
  // Микрофон сам не включается: после настройки его включает человек, кнопкой.
  async function setupLocalVoice(box, name = localModel()) {
    if (voiceSetup.busy) return false;
    voiceSetup.busy = true;
    if (state.micOn) setMic(false);                      // слушал браузер, дальше будет слушать Джарвис
    const bar = document.createElement("progress");
    bar.max = 1; bar.removeAttribute("value");
    const place = () => (box.isConnected ? box : els.voiceBanner);      // раздел «Голос» могли перерисовать
    const show = (text) => fillVoiceBanner(place(), text, [], bar);
    show("Готовлю распознавание речи…");
    const MB = (n) => Math.round(n / 1e6);
    const timer = setInterval(async () => {
      try {
        const p = await api("/api/voice/sherpa/progress");
        if (!voiceSetup.busy) return;
        if (p.stage === "download") { bar.value = p.done / p.total; show(`Скачиваю русское распознавание речи: ${MB(p.done)} из ${MB(p.total)} МБ. Окно можно свернуть.`); }
        else if (p.stage) { bar.removeAttribute("value"); show(p.stage === "unpack" ? "Распаковываю…" : "Проверяю, что всё работает…"); }
      } catch { /* связь моргнула — покажет следующий раз */ }
    }, 700);
    let error = "", r = null;
    try { r = await postJSON("/api/voice/sherpa/setup", { model: name }); } catch (e) { error = e.message; }
    clearInterval(timer);
    voiceSetup.busy = false;
    if (error) {
      fillVoiceBanner(place(), "Не получилось включить голос. " + error, [mkButton("Повторить", "primary", () => setupLocalVoice(place(), name))]);
      tellFromWidget();
      return false;
    }
    state.engines = { ...state.engines, ...r.settings };
    state.localVoice = r.local;
    els.micToggle.disabled = els.pushToTalk.disabled = false;
    els.micToggle.title = "";
    applyVoiceMode();
    const byButton = voiceMode() === "button";
    fillVoiceBanner(els.voiceBanner, byButton || voiceMode() === "dialog" ? "Готово: Джарвис слышит вас прямо здесь. Скажите, например: «Открой браузер»."
      : "Готово: Джарвис слышит вас прямо здесь. Включите микрофон и скажите: «Джарвис, открой браузер».",
      [mkButton(byButton ? "Сказать" : "Включить микрофон", "primary", () => { els.voiceBanner.hidden = true; if (byButton) pushToTalk(); else setMic(true); })]);
    if (els.voiceDialog.open) {                          // баннер сейчас под панелью раздела
      toast("Готово: Джарвис слышит вас прямо здесь. Теперь включите микрофон.");
      loadVoice().catch(() => {});
    }
    return true;
  }

  // Браузерное распознавание в своём окне: включается, но часто молчит и об ошибке не сообщает. Пока оно
  // ни разу не сработало, сразу показываем, что можно слушать на этом компьютере.
  function offerLocalVoice() {
    if (state.desktop && canLocalStt() && !localStorage.getItem("altron.sr")) voiceFallback("Распознавание речи браузера в этом окне обычно не работает.");
  }
  function browserHeard() {
    if (!state.desktop || localStorage.getItem("altron.sr")) return;
    localStorage.setItem("altron.sr", "1");
    if (!voiceSetup.busy) els.voiceBanner.hidden = true;
  }

  // ---------- распознавание на этом компьютере (Whisper, sherpa-onnx) ----------
  // Микрофон пишется здесь же, конец фразы — по тишине (порог подстраивается под шум комнаты);
  // запись уходит только во внутренний сервер Джарвиса (/api/voice/transcribe) и нигде не сохраняется.
  const local = { stream: null, ctx: null, src: null, node: null, chunks: [], pre: [], talking: false,
                  paused: false, once: false, sending: false, vad: null, barge: null, queue: [], startedAt: 0 };
  const PRE_ROLL = 8;       // ≈0,5 с звука до начала речи: тихое «Дж…» не теряется
  const usesLocalStt = () => state.engines.stt_engine && state.engines.stt_engine !== "browser";

  function newVad() {
    return VL ? VL.createVad({ threshold: state.engines.vad_threshold || 0.015, silenceMs: state.engines.vad_silence_ms || 900,
                               adaptive: state.engines.adaptive_vad !== false }) : null;
  }

  async function startLocalListening(once = false) {
    if (local.stream) { local.once = local.once && once; return true; }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { toast("Это окно не даёт доступ к микрофону."); return false; }
    try {
      local.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch (e) {
      toast(e.name === "NotFoundError" ? "Микрофон не найден. Подключите его и выберите в параметрах звука системы."
        : e.name === "NotReadableError" ? "Микрофон занят другой программой или выключен."
        : "Нет доступа к микрофону. Разрешите его, когда спросит окно, и в системе: в Windows — Параметры → " +
          "Конфиденциальность → Микрофон → доступ для классических приложений.", "error");
      return false;
    }
    postJSON("/api/voice/prepare", {}).catch(() => {});      // модель грузится сейчас, а не на первой фразе; ошибку покажет сама фраза
    local.once = once;
    local.vad = newVad();
    local.barge = null;
    // Сразу 16 кГц, как нужно распознаванию: браузер понижает частоту чисто, и запись втрое короче.
    // Firefox так не умеет — тогда частота микрофона, а понизит её сервер.
    const AC = window.AudioContext || window.webkitAudioContext;
    try { local.ctx = new AC({ sampleRate: 16000 }); local.src = local.ctx.createMediaStreamSource(local.stream); }
    catch { if (local.ctx) local.ctx.close().catch(() => {}); local.ctx = new AC(); local.src = local.ctx.createMediaStreamSource(local.stream); }
    local.node = local.ctx.createScriptProcessor(local.ctx.sampleRate > 16000 ? 4096 : 1024, 1, 1);   // ≈64–93 мс
    local.node.onaudioprocess = (e) => onLocalAudio(e.inputBuffer.getChannelData(0));
    local.src.connect(local.node);
    local.node.connect(local.ctx.destination);   // без этого обработчик не вызывается; на выходе тишина
    refreshOrb();
    return true;
  }

  function onLocalAudio(data) {
    const ms = data.length / local.ctx.sampleRate * 1000;
    const level = VL ? VL.rms(data) : 0;
    showLevel(level);
    // Пока фраза распознаётся, микрофон слушает дальше: просьба сразу после «Джарвис» не теряется.
    if (local.paused || !local.vad || (local.once && local.sending)) return;
    const copy = new Float32Array(data);
    if (state.speaking) {
      // Джарвис говорит: слушаем только перебивание (голос заметно громче эха его речи).
      if (!bargeOn() || local.once) return;
      local.pre.push(copy);
      if (local.pre.length > PRE_ROLL) local.pre.shift();
      if (!local.barge) local.barge = VL.createBargeIn({ ratio: state.engines.barge_ratio || 2.5,
                                                         minLevel: state.engines.vad_threshold || 0.015 });
      if (local.barge.step(level, ms)) {
        bargeIn();
        local.talking = true; local.chunks = local.pre.slice(); local.pre = []; local.startedAt = Date.now();
        local.vad.begin(250);
      }
      return;
    }
    if (local.barge) local.barge.reset();
    const r = local.vad.step(level, ms);
    if (!local.talking) {
      local.pre.push(copy);                      // чуть звука до начала речи, чтобы не съесть первый слог
      if (local.pre.length > PRE_ROLL) local.pre.shift();
      if (r.event !== "start") return;
      local.talking = true; local.chunks = local.pre.slice(); local.pre = []; local.startedAt = Date.now();
      refreshOrb();
      return;
    }
    local.chunks.push(copy);
    if (r.loud) { core.kick(0.15); els.interim.textContent = "…"; }
    if (r.event === "end") finishPhrase();
    else if (r.event === "drop") { local.talking = false; local.chunks = []; els.interim.textContent = ""; refreshOrb(); }  // щелчок или шум
  }

  // Фразы распознаются по очереди, в том порядке, в каком сказаны.
  function finishPhrase() {
    local.queue.push({ wav: encodeWav(local.chunks, local.ctx.sampleRate), at: local.startedAt });
    local.talking = false; local.chunks = [];
    if (local.vad) local.vad.reset();
    if (!local.sending) recognizeQueue();
  }

  async function recognizeQueue() {
    local.sending = true;
    state.transcribing = true; refreshOrb();
    while (local.queue.length) await recognizePhrase(local.queue.shift());
    local.sending = false; state.transcribing = false; refreshOrb();
  }

  async function recognizePhrase({ wav, at }) {
    els.interim.textContent = "распознаю…";
    try {
      const res = await fetch("/api/voice/transcribe", { method: "POST", headers: { "Content-Type": "audio/wav" }, body: wav });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `ошибка ${res.status}`);
      els.interim.textContent = "";
      state.heardLang = data.lang || "";
      if (local.once) { stopLocalListening(); els.pushToTalk.classList.remove("recording"); if (data.text) sendVoice(withoutName(data.text)); }
      else if (data.text) onHeard(data.text, at);
    } catch (e) {
      els.interim.textContent = "";
      toast("Не распознал: " + e.message);
      if (res409(e)) { setMic(false); stopLocalListening(); }
    }
  }
  const res409 = (e) => /не скачана|не установлен|не выбран|не запустился|Не понял/.test(e.message);

  function encodeWav(chunks, rate) {
    const n = chunks.reduce((a, c) => a + c.length, 0);
    const buf = new ArrayBuffer(44 + n * 2);
    const v = new DataView(buf);
    const str = (o, t) => { for (let i = 0; i < t.length; i++) v.setUint8(o + i, t.charCodeAt(i)); };
    str(0, "RIFF"); v.setUint32(4, 36 + n * 2, true); str(8, "WAVE"); str(12, "fmt ");
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true);
    v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, "data"); v.setUint32(40, n * 2, true);
    let o = 44;
    for (const c of chunks) for (let i = 0; i < c.length; i++, o += 2) v.setInt16(o, Math.max(-1, Math.min(1, c[i])) * 32767, true);
    return new Blob([buf], { type: "audio/wav" });
  }

  function stopLocalListening() {
    try { local.node && local.node.disconnect(); local.src && local.src.disconnect(); } catch {}
    if (local.stream) for (const t of local.stream.getTracks()) t.stop();   // индикатор микрофона в системе гаснет
    if (local.ctx) local.ctx.close().catch(() => {});
    Object.assign(local, { stream: null, ctx: null, src: null, node: null, chunks: [], pre: [], talking: false, paused: false,
                           once: false, vad: null, barge: null, queue: [], startedAt: 0 });
    showLevel(0);
    refreshOrb();
  }

  // Индикатор громкости для браузерного распознавания: свой поток микрофона только для полоски уровня.
  // Включается вместе с микрофоном (по кнопке) и гаснет с ним; если доступа нет — просто без полоски.
  const meterIn = { stream: null, ctx: null, an: null, timer: null, buf: null };
  async function startMeter() {
    if (meterIn.stream || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      if (!state.micOn || usesLocalStt()) { for (const t of stream.getTracks()) t.stop(); return; }
      meterIn.stream = stream;
      meterIn.ctx = new (window.AudioContext || window.webkitAudioContext)();
      meterIn.an = meterIn.ctx.createAnalyser();
      meterIn.an.fftSize = 1024;
      meterIn.buf = new Float32Array(meterIn.an.fftSize);
      meterIn.ctx.createMediaStreamSource(stream).connect(meterIn.an);
      meterIn.timer = setInterval(() => { meterIn.an.getFloatTimeDomainData(meterIn.buf); showLevel(VL ? VL.rms(meterIn.buf) : 0); }, 120);
    } catch { /* без полоски уровня */ }
  }
  function stopMeter() {
    if (meterIn.timer) clearInterval(meterIn.timer);
    if (meterIn.stream) for (const t of meterIn.stream.getTracks()) t.stop();
    if (meterIn.ctx) meterIn.ctx.close().catch(() => {});
    Object.assign(meterIn, { stream: null, ctx: null, an: null, timer: null, buf: null });
    showLevel(0);
  }

  const NO_SR = "Этот браузер не умеет распознавать речь. Откройте Джарвиса в Chrome, Edge или Safari.";
  const SR_NO_SERVICE = ["network", "language-not-supported"];      // микрофон есть, а сервиса распознавания нет
  const SR_BROKEN = ["network", "service-not-allowed", "not-allowed", "language-not-supported", "audio-capture"];

  function startListening() {
    if (usesLocalStt()) {
      startLocalListening().then((ok) => { if (!ok && state.micOn) setMic(false); });
      return true;
    }
    if (!SR) { if (!voiceFallback("В этом окне нет распознавания речи.")) toast(NO_SR); return false; }
    rec = new SR();
    rec.lang = baseLang();
    rec.continuous = true;
    rec.interimResults = true;
    rec.maxAlternatives = 5;                                  // имя часто есть не в первом варианте
    let since = 0;                                            // когда началась фраза
    rec.onresult = (e) => {
      browserHeard();
      let interim = "";
      since = since || Date.now();
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        const said = r.isFinal && VL ? VL.pickHeard([...r].map((v) => v.transcript), names()) : r[0].transcript;
        if (r.isFinal) {
          const at = since; since = 0;
          els.interim.textContent = "";
          if (echoOf(said)) continue;                         // Джарвис услышал сам себя
          if (state.speaking) {
            if (!bargeOn() || STOP_WORDS.has(norm(said))) { onHeard(said, at || Date.now()); continue; }
            bargeIn();
          }
          onHeard(said, at || Date.now());
        } else interim += said;
      }
      if (interim && !echoOf(interim)) {
        // Перебивание браузерным распознаванием: три слова, не похожие на эхо, — замолчать сразу.
        if (state.speaking && bargeOn() && norm(interim).split(" ").length >= 3) bargeIn();
        els.interim.textContent = interim; core.kick(0.15);
      }
    };
    let heardAudio = false;
    rec.onaudiostart = () => { heardAudio = true; };
    rec.onerror = (e) => {
      if (state.desktop && SR_BROKEN.includes(e.error)) {
        voiceFallback("Распознавание речи в окне не работает или нет доступа к микрофону.");
        setMic(false);
      } else if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        toast("Нет доступа к микрофону. Разрешите его в настройках браузера.");
        setMic(false);
      } else if (SR_NO_SERVICE.includes(e.error) && voiceFallback("Этот браузер не смог распознать речь.")) setMic(false);
    };
    rec.onend = () => { if (state.micOn && !recPaused) setTimeout(() => { try { rec && rec.start(); } catch {} }, 300); };
    try { rec.start(); } catch {}
    offerLocalVoice();
    startMeter();
    if (state.desktop) {
      // Молчит и не сообщает об ошибке — значит, распознавание в окне не заработало.
      const mine = rec;
      setTimeout(() => { if (state.micOn && rec === mine && !heardAudio && !recPaused) { voiceFallback("Микрофон в окне не включился."); setMic(false); } }, 6000);
    }
    return true;
  }

  function pauseListening() {
    local.paused = true;
    if (rec && state.micOn) { recPaused = true; try { rec.abort(); } catch {} }
  }
  function resumeListening() {
    local.paused = false;
    if (rec && state.micOn && recPaused) { recPaused = false; try { rec.start(); } catch {} }
  }

  function setMicLabel(on) {
    const word = voiceMode() === "dialog" ? "Диалог" : "Микрофон";
    els.micToggle.querySelector(".mic-label").textContent = on ? ` ${word} вкл` : ` ${word} выкл`;
    els.micToggle.setAttribute("aria-label", on ? "Микрофон включён" : "Микрофон выключен");
    els.micToggle.title = voiceMode() === "dialog" ? "Разговор без имени: микрофон слушает, сам выключится после тишины"
      : "Слушать всё время и отзываться на имя";
  }

  function reportMic() {
    // Значок в трее показывает, что микрофон слушает: скрытно он не включается.
    if (state.desktop) postJSON("/api/app/mic", { on: !!state.micOn }).catch(() => {});
  }

  function setMic(on) {
    if (on && voiceMode() === "button") {
      toast("Режим «по кнопке»: нажмите кнопку микрофона и скажите фразу. Постоянное прослушивание включается в разделе «Голос».");
      return;
    }
    state.micOn = on;
    els.micToggle.setAttribute("aria-pressed", String(on));
    setMicLabel(on);
    if (on) {
      if (!startListening()) { state.micOn = false; els.micToggle.setAttribute("aria-pressed", "false"); setMicLabel(false); }
      else touchDialog();
      askNotifications();
    } else {
      if (rec) { const r = rec; rec = null; recPaused = false; try { r.abort(); } catch {} }
      if (local.stream && !local.once) stopLocalListening();
      stopMeter();
      state.followUntil = 0;
      els.interim.textContent = "";
    }
    reportMic();
    refreshOrb();
  }

  // Режим голоса поменялся в настройках: кнопка микрофона и подписи — под него.
  function applyVoiceMode() {
    els.micToggle.hidden = voiceMode() === "button";
    if (state.micOn && voiceMode() === "button") setMic(false);
    setMicLabel(state.micOn);
    refreshOrb();
  }

  function pushToTalk() {
    if (usesLocalStt()) {
      if (local.once) { if (local.talking) finishPhrase(); else { stopLocalListening(); els.pushToTalk.classList.remove("recording"); } return; }
      stopSpeaking();
      if (state.micOn) { toast("Микрофон и так слушает — просто говорите."); return; }
      els.pushToTalk.classList.add("recording");
      startLocalListening(true).then((ok) => { if (!ok) els.pushToTalk.classList.remove("recording"); });
      return;
    }
    if (!SR) { if (!voiceFallback("В этом окне нет распознавания речи.")) toast(NO_SR); return; }
    if (ptt) { try { ptt.stop(); } catch {} return; }
    stopSpeaking();
    pauseListening();
    ptt = new SR();
    ptt.lang = baseLang();
    ptt.interimResults = true;
    els.pushToTalk.classList.add("recording");
    setOrb("listening");
    ptt.onresult = (e) => {
      browserHeard();
      const r = e.results[e.results.length - 1];
      if (r.isFinal) { els.interim.textContent = ""; sendVoice(withoutName(r[0].transcript)); }
      else { els.interim.textContent = r[0].transcript; core.kick(0.15); }
    };
    ptt.onerror = (e) => {
      if (state.desktop && SR_BROKEN.includes(e.error)) voiceFallback("Распознавание речи в окне не работает или нет доступа к микрофону.");
      else if (SR_NO_SERVICE.includes(e.error)) voiceFallback("Этот браузер не смог распознать речь.");
    };
    ptt.onend = () => { ptt = null; els.pushToTalk.classList.remove("recording"); els.interim.textContent = ""; resumeListening(); refreshOrb(); };
    try { ptt.start(); } catch { ptt = null; }
    offerLocalVoice();
    refreshOrb();
  }
  // Остановить запись прямо сейчас: микрофон, «нажми и скажи», речь.
  function stopMicNow() {
    if (ptt) { try { ptt.abort(); } catch {} }
    if (local.once) { stopLocalListening(); els.pushToTalk.classList.remove("recording"); els.interim.textContent = ""; }
    if (state.micOn) setMic(false);
    stopSpeaking();
    refreshOrb();
  }

  // ---------- нажатия на виджет ----------
  // Окно в это время обычно спрятано или за другими. Если человеку нужно что-то увидеть — вопрос о доступе
  // к микрофону, ошибку, «в этом окне нет распознавания речи», — окно показывается само.
  const showWindow = () => (state.desktop ? postJSON("/api/app/show", {}).catch(() => {}) : Promise.resolve());
  function tellFromWidget() { if (Date.now() - state.widgetAt < 20000) { state.widgetAt = 0; showWindow(); } }
  async function micAllowed() {
    let answer = "";
    try { answer = (await navigator.permissions.query({ name: "microphone" })).state; } catch {}
    if (answer !== "granted") await showWindow();
  }
  // Щелчок по ядру: замолчать, если Джарвис говорит или отвечает, иначе — слушать одну фразу.
  async function widgetTalk() {
    state.widgetAt = Date.now();
    if (state.busy || state.speaking) { stopAnswer(); return; }
    if (state.transcribing) return;
    if (state.micOn) {                                   // микрофон уже включён: щелчок вместо имени «Джарвис»
      touchDialog();
      if (Date.now() < state.followUntil) state.followUntil = 0; else openFollowUp();
      refreshOrb();
      return;
    }
    if (!ptt && !local.once) await micAllowed();
    pushToTalk();
  }
  async function widgetMic() {
    if (state.micOn) { setMic(false); return; }
    if (voiceMode() === "button") { widgetTalk(); return; }   // постоянное прослушивание выключено в настройках
    state.widgetAt = Date.now();
    await micAllowed();
    setMic(true);
  }
  // Открыты и окно, и вкладка браузера (голосовой режим) — отвечает одна страница: та, что занята делом,
  // потом та, что умеет слушать, и только потом окно без распознавания речи (оно объяснит, что включить).
  const WIDGET_ACTIONS = { widget_talk: widgetTalk, widget_mic: widgetMic };
  async function onWidgetAction(ev) {
    if (ev.pages > 1) {
      const active = state.busy || state.speaking || state.micOn || ptt || local.once;
      const able = usesLocalStt() || (SR && !state.desktop);
      if (!active) await new Promise((r) => setTimeout(r, able ? 120 : 1500));
      try { if (!(await postJSON("/api/app/claim", { id: ev.id })).ok) return; } catch { return; }
    }
    WIDGET_ACTIONS[ev.action]();
  }

  // ---------- индикаторы голоса ----------
  let level = 0, dockNote = "", dockNoteUntil = 0;
  function showLevel(v) {
    level = v;
    const thr = state.engines.vad_threshold || 0.015;
    const pct = Math.max(0, Math.min(100, (Math.sqrt(v / (thr * 8)) || 0) * 100));
    if (els.vdLevel) { els.vdLevel.style.width = pct.toFixed(0) + "%"; els.vdLevel.dataset.on = v > thr ? "1" : "0"; }
    if (els.voiceDock && !state.speaking) {
      els.voiceDock.style.setProperty("--lvl", (pct / 100).toFixed(2));
      els.voiceDock.dataset.hot = v > thr ? "1" : "0";
    }
  }
  function setDockNote(t) { dockNote = t; dockNoteUntil = Date.now() + 2500; updateDock(); }
  const MODE_TEXT = { button: "по кнопке", dialog: "диалог без имени", wake: "по слову «Джарвис»" };
  function updateDock() {
    if (!els.voiceDock) return;
    const recording = !!ptt || !!(local.once && local.stream);
    const show = state.micOn || recording || state.speaking || state.transcribing;
    els.voiceDock.hidden = !show;
    updateVoiceTiles(recording);
    if (!show) return;
    if (els.voiceDock.dataset.speaking !== "live") els.voiceDock.dataset.speaking = state.speaking ? "1" : "0";
    if (!state.speaking && !state.micOn && !recording) els.voiceDock.style.setProperty("--lvl", "0");
    const on = state.micOn || recording;
    els.vdMic.dataset.on = on ? "1" : "0";
    els.vdMic.title = on ? "Микрофон включён" : "Микрофон выключен";
    let stage;
    if (Date.now() < dockNoteUntil) stage = dockNote;
    else if (state.transcribing) stage = "распознаю…";
    else if (state.speaking) stage = bargeOn() ? "говорю — можно перебить" : "говорю";
    else if (state.busy) stage = "обрабатываю…";
    else if (local.talking || recording) stage = "слушаю — говорите";
    else if (state.micOn) stage = voiceMode() === "dialog" || Date.now() < state.followUntil ? "слушаю" : "жду слова «Джарвис»";
    else stage = "микрофон выключен";
    els.vdStage.textContent = stage;
    els.vdMode.textContent = "режим: " + MODE_TEXT[voiceMode()] + (bargeOn() ? " · перебивание" : "") +
      (state.heardLang && state.engines.lang_mode === "auto" ? ` · язык: ${state.heardLang}` : "");
    els.vdStop.innerHTML = icon("stop") + (on ? " Выключить микрофон" : " Замолчать");
  }
  // Плитки состояния в разделе «Голос»: микрофон, распознавание, озвучка.
  function updateVoiceTiles(recording) {
    const mic = $("vsMic"), stt = $("vsStt"), tts = $("vsTts");
    if (!mic) return;
    const tile = (el, on, text) => { el.textContent = text; el.closest(".vs-tile").dataset.on = on ? "1" : "0"; };
    const micOn = state.micOn || recording;
    tile(mic, micOn, micOn ? (local.talking || recording ? "слышит голос" : "включён · " + MODE_TEXT[voiceMode()]) : "выключен");
    const sttName = usesLocalStt() ? `${state.engines.stt_engine === "sherpa" ? "sherpa-onnx" : "Whisper"} на этом ПК` : SR ? "распознавание браузера" : "недоступно";
    tile(stt, !!state.transcribing, state.transcribing ? "распознаю…" : sttName);
    const ttsName = !state.speakOn ? "выключена" : state.engines.tts_engine === "piper" && state.engines.piper_voice ? "Piper" : "голос системы";
    tile(tts, !!state.speaking, state.speaking ? "говорю · " + ttsName : ttsName);
  }

  // ---------- напоминания и уведомления ----------
  // Уведомление: kind — info, ok, warn, error (без него — по смыслу текста). Не больше четырёх на экране.
  const TOAST_ICON = { info: "info", ok: "check", warn: "alert", error: "alert" };
  function toast(text, kind) {
    kind = kind || (/^(не |ошибка|нет связи|джарвис не)/i.test(text) ? "error" : /^(сохранено|готово|добавлен|скопировано)/i.test(text) ? "ok" : "info");
    const t = document.createElement("div");
    t.className = "toast";
    t.dataset.kind = kind;
    if (kind === "error") tellFromWidget();
    t.setAttribute("role", kind === "error" ? "alert" : "status");
    t.innerHTML = icon(TOAST_ICON[kind] || "info") + "<span></span>";
    t.querySelector("span").textContent = text;
    const close = () => { if (t.classList.contains("out")) return; t.classList.add("out"); setTimeout(() => t.remove(), 220); };
    els.toasts.appendChild(t);
    while (els.toasts.children.length > 4) els.toasts.firstElementChild.remove();
    setTimeout(close, kind === "error" ? 14000 : 9000);
    t.addEventListener("click", close);
  }

  // ---------- окна «Подтвердите» и «Введите» (вместо системных confirm и prompt) ----------
  // ask(text, {title, ok, cancel, danger}) → Promise<boolean>; askText(text, value) → Promise<string|null>.
  // Esc — отмена, Enter — согласие; фокус возвращается туда, где был.
  const modalLayer = $("modalLayer");
  let modalOpen = null;
  function modal({ title, body, html, input, value = "", ok = "Да", cancel = "Отмена", danger = false, wide = false, iconName }) {
    if (modalOpen) modalOpen(null);
    return new Promise((resolve) => {
      const back = document.activeElement;
      const box = document.createElement("div");
      box.className = "modal" + (danger ? " danger" : "") + (wide ? " wide" : "");
      box.setAttribute("role", "dialog"); box.setAttribute("aria-modal", "true");
      box.innerHTML = `<h2>${icon(iconName || (danger ? "alert" : "info"))}<span></span></h2>`;
      box.querySelector("h2 span").textContent = title;
      if (body) { const p = document.createElement("p"); p.textContent = body; box.append(p); }
      if (html) box.insertAdjacentHTML("beforeend", html);
      let field = null;
      if (input) {
        field = document.createElement(input === "area" ? "textarea" : "input");
        if (input === "area") field.rows = 3;
        field.value = value; field.maxLength = 2000;
        box.append(field);
      }
      const actions = document.createElement("div"); actions.className = "modal-actions";
      const mk = (label, cls, val) => { const b = document.createElement("button"); b.type = "button"; b.className = "btn " + cls; b.textContent = label;
        b.addEventListener("click", () => done(val === "field" ? field.value : val)); actions.append(b); return b; };
      if (cancel) mk(cancel, "ghost", input ? null : false);
      const okBtn = ok ? mk(ok, danger ? "danger" : "primary", input ? "field" : true) : null;
      box.append(actions);
      modalLayer.innerHTML = ""; modalLayer.append(box); modalLayer.hidden = false; modalLayer.classList.remove("out");
      const onKey = (e) => {
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); done(input ? null : false); }
        else if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.target.tagName !== "TEXTAREA" && e.target.tagName !== "BUTTON") {
          e.preventDefault(); e.stopPropagation(); done(input ? field.value : true); }
        else if (e.key === "Tab") {                                   // фокус не уходит из окна
          const f = [...box.querySelectorAll("button, input, textarea, select, a[href]")];
          const i = f.indexOf(document.activeElement);
          if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
          else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
        }
      };
      const onBack = (e) => { if (e.target === modalLayer) done(input ? null : false); };
      function done(v) {
        if (modalOpen !== done) return;
        modalOpen = null;
        window.removeEventListener("keydown", onKey, true);
        modalLayer.removeEventListener("mousedown", onBack);
        modalLayer.classList.add("out");
        setTimeout(() => { if (!modalOpen) { modalLayer.hidden = true; modalLayer.innerHTML = ""; } }, 200);
        if (back && back.focus && back.isConnected) back.focus();
        resolve(v);
      }
      modalOpen = done;
      window.addEventListener("keydown", onKey, true);
      modalLayer.addEventListener("mousedown", onBack);
      (field || (danger ? actions.querySelector(".ghost") : okBtn) || box.querySelector("button")).focus();
      if (field && input === "area") field.setSelectionRange(field.value.length, field.value.length);   // текст правят — курсор в конец
      else if (field) field.select();                                                                    // строку чаще заменяют
    });
  }
  // Глагол для кнопки: «Удалить этот разговор?» → «Удалить», «… Отправить?» → «Отправить».
  function verbOf(text) {
    const m = text.match(/([А-ЯЁа-яё]+ть)\?\s*$/) || text.match(/^([А-ЯЁ][а-яё]+ть)(?=[\s?,])/);
    return m ? m[1][0].toUpperCase() + m[1].slice(1) : "Да";
  }
  function ask(text, opts = {}) {
    const verb = verbOf(text);
    const danger = opts.danger ?? /^(Удалить|Забыть|Выключить|Отключить|Заменить|Очистить)/.test(verb);
    return modal({ title: opts.title || (danger ? "Подтвердите действие" : "Подтвердите"), body: text, ok: opts.ok || verb,
                   cancel: opts.cancel || "Отмена", danger });
  }
  function askText(text, value = "", opts = {}) {
    return modal({ title: opts.title || "Джарвис спрашивает", body: text, input: opts.area ? "area" : "text", value,
                   ok: opts.ok || "Готово", iconName: "edit" });
  }

  function askNotifications() {
    if ("Notification" in window && Notification.permission === "default") Notification.requestPermission();
  }

  function listenEvents() {
    const es = new EventSource("/api/events");
    // Постоянное соединение с Джарвисом: оборвалось — значит, он выключен; браузер сам переподключится.
    let wasOffline = false;
    es.onerror = () => { if (es.readyState !== EventSource.OPEN) { els.offline.hidden = false; wasOffline = true; setLink(false); } };
    es.onopen = () => {
      els.offline.hidden = true;
      setLink(true);
      api("/api/confirm").then((list) => list.forEach((c) => showConfirm({ ...c, timeout: 60 }))).catch(() => {});
      if (wasOffline) { wasOffline = false; refreshStatus(); }
    };
    es.onmessage = (m) => {
      let ev;
      try { ev = JSON.parse(m.data); } catch { return; }
      if (ev.type === "ollama") { onOllamaState(ev); return; }
      if (ev.type === "minibrain" && ev.what === "mode") refreshStatus();
      if (ev.type === "ui") { if (WIDGET_ACTIONS[ev.action]) onWidgetAction(ev); else onTrayAction(ev.action); return; }
      if (ev.type === "core") return;                     // это окно и рассказало
      if (ev.type === "widget") {
        if (ev.on && !mirror.on) mirror.sent = "";        // виджет только что открыт — рассказать ему всё
        mirror.on = ev.on;
        refreshOrb();
        renderWidgetSettings(ev);
        return;
      }
      if (ev.type === "confirm") { showConfirm(ev); return; }
      if (ev.type === "confirm_done") { const c = document.getElementById("confirm-" + ev.id); if (c) c.remove(); return; }
      if (ev.type !== "reminder") { emit(ev.type, ev); return; }
      emit("reminder", ev);
      toast(ev.message);
      say("Напоминаю: " + ev.text);
      if ("Notification" in window && Notification.permission === "granted" && document.hidden) {
        new Notification("Джарвис", { body: ev.message, icon: "/static/icon.svg" });
      }
    };
  }

  // Пункты меню в трее и глобальная клавиша приходят сюда через поток событий.
  function onTrayAction(action) {
    if (action === "mic_on") { if (!state.micOn) setMic(true); }
    else if (action === "mic_off") { if (state.micOn) setMic(false); }
    else if (action === "voice_pause") {
      stopSpeaking();
      if (state.micOn) setMic(false);
      toast("Голос приостановлен: микрофон выключен, ответ вслух остановлен.");
    } else if (action === "settings") openSection("ai");
  }

  // ---------- «Разрешить?» для опасных действий ----------
  // Джарвис ждёт ответа человека; модель сама себе разрешить не может. Виды просьб:
  // docs — отправить документ внешнему ИИ (можно «всё в этом разговоре»), screenshot — снимок экрана
  // (кнопка делает снимок, его видно до отправки; обработчик — features.js), остальное — «Разрешить / Отказать».
  const confirmKinds = {};
  function showConfirm(ev) {
    if (document.getElementById("confirm-" + ev.id)) return;
    const box = document.createElement("div");
    box.className = "confirm" + (ev.kind ? " kind-" + ev.kind : ""); box.id = "confirm-" + ev.id; box.setAttribute("role", "alertdialog");
    const text = document.createElement("div"); text.className = "confirm-text";
    text.innerHTML = icon(ev.kind === "screenshot" ? "vision" : ev.kind === "docs" ? "docs" : "alert") + "<span></span>";
    text.lastChild.textContent = ev.text;
    const left = document.createElement("div"); left.className = "muted small";
    const row = document.createElement("div"); row.className = "key-row";
    const answer = async (ok, extra) => {
      box.remove();
      try { await postJSON("/api/confirm", { id: ev.id, ok, ...(extra ? { extra } : {}) }); } catch (e) { toast("Не дошло: " + e.message); }
    };
    const button = (label, cls, fn) => {
      const b = document.createElement("button"); b.type = "button"; b.className = "btn " + cls; b.textContent = label;
      b.addEventListener("click", fn); row.append(b); return b;
    };
    box.append(text);
    let focus = null;
    if (confirmKinds[ev.kind]) {
      focus = confirmKinds[ev.kind](ev, { box, row, answer, button });
    } else {
      button("Разрешить", "primary", () => answer(true));
      if (ev.kind === "docs") button("Разрешить все документы в этом разговоре", "", () => answer(true, { all: true }));
      focus = button("Отказать", "ghost", () => answer(false));
    }
    box.append(left, row);
    els.confirms.append(box);
    let rest = ev.timeout || 90;
    const tick = () => { left.textContent = `Без ответа через ${rest} с — не выполню.`; if (rest-- <= 0 || !box.isConnected) { clearInterval(timer); box.remove(); } };
    const timer = setInterval(tick, 1000); tick();
    if (focus) focus.focus();
    say("Нужно ваше разрешение.");
  }

  // ---------- окно и трей ----------
  async function loadWindowSettings(app) {
    els.windowBox.hidden = !(app && app.window);
    if (els.windowBox.hidden) return;
    const st = await api("/api/app/settings");
    renderWindowSettings(st);
  }

  function renderWidgetSettings(w) {
    els.widgetRow.hidden = !(w && w.available);
    if (els.widgetRow.hidden) return;
    els.widgetBox.checked = w.on;
    els.widgetSize.value = w.size;
    els.widgetSize.disabled = !w.on;
  }

  function renderWindowSettings(st) {
    renderWidgetSettings(st.widget);
    els.closeToTray.checked = st.close_to_tray;
    els.closeToTray.disabled = !st.tray;
    els.autostartBox.checked = !!(st.autostart && st.autostart.enabled);
    els.autostartBox.disabled = !(st.autostart && st.autostart.supported);
    els.hotkeyInput.value = st.hotkey || "";
    els.hotkeyInput.disabled = els.hotkeySave.disabled = !st.hotkey_supported;
    const notes = [];
    if (!st.tray) notes.push("Значок в трее недоступен (нужен пакет pystray) — крестик закрывает Джарвиса.");
    if (!st.hotkey_supported) notes.push("Глобальная клавиша работает только в Windows.");
    if (st.hotkey_error) notes.push(st.hotkey_error);
    if (!(st.autostart && st.autostart.supported)) notes.push("Автозапуск на macOS и Linux: ./install.sh --autostart");
    els.windowNote.textContent = notes.join(" ");
  }

  async function saveWindowSettings(body) {
    try { renderWindowSettings(await postJSON("/api/app/settings", body)); toast("Сохранено."); }
    catch (e) { toast("Не получилось: " + e.message); loadWindowSettings({ window: true }).catch(() => {}); }
  }

  // ---------- Поиск в интернете ----------
  function renderSearch(info) {
    const box = els.searchBox;
    box.innerHTML = "";
    for (const sv of info.services) {
      const form = document.createElement("form");
      form.className = "provider";
      const head = document.createElement("div"); head.className = "provider-head";
      const b = document.createElement("b"); b.textContent = sv.name;
      const st = document.createElement("span"); st.className = "status";
      st.textContent = sv.key ? (info.service === sv.id ? "подключён" : "ключ есть") : "нет ключа";
      head.append(b, st);
      const row = document.createElement("div"); row.className = "key-row";
      if (sv.key) {
        const del = document.createElement("button"); del.type = "button"; del.className = "btn ghost"; del.textContent = "Удалить ключ";
        del.addEventListener("click", async () => {
          try { await api(`/api/key/${sv.id}`, { method: "DELETE" }); renderSearch(await api("/api/websearch")); } catch (e) { toast("Не получилось: " + e.message); }
        });
        row.append(del);
      } else {
        const input = document.createElement("input"); input.type = "password"; input.autocomplete = "off";
        input.placeholder = sv.id === "tavily" ? "tvly-…" : "ключ Brave Search";
        const save = document.createElement("button"); save.className = "btn"; save.textContent = "Сохранить";
        const link = document.createElement("a"); link.href = sv.page; link.target = "_blank"; link.rel = "noopener noreferrer";
        link.textContent = "где взять ключ"; link.className = "small";
        row.append(input, save, link);
        form.addEventListener("submit", async (e) => {
          e.preventDefault();
          try { await postJSON("/api/key", { provider: sv.id, key: input.value }); input.value = ""; toast(`${sv.name} подключён.`); renderSearch(await api("/api/websearch")); }
          catch (err) { toast("Не сохранилось: " + err.message); }
        });
      }
      form.append(head, row);
      box.append(form);
    }
  }

  // ---------- Голос ----------
  const WHISPER_MB = { tiny: 75, base: 145, small: 485, medium: 1530, "large-v3": 3100, "large-v3-turbo": 1620 };
  async function loadVoice() { renderVoice(await api("/api/voice")); }

  function renderVoice(info) {
    const s = info.settings, av = info.available, box = els.voiceBox;
    state.engines = { ...state.engines, ...s };
    box.innerHTML = "";
    const row = (label, control, hint) => {
      const l = document.createElement("label"); l.className = "voice-row";
      const t = document.createElement("span"); t.textContent = label; l.append(t, control);
      if (hint) { const h = document.createElement("small"); h.className = "muted"; h.textContent = hint; l.append(h); }
      box.append(l); return control;
    };
    const select = (name, options, value) => {
      const el = document.createElement("select"); el.dataset.name = name;
      for (const [v, text, disabled] of options) { const o = new Option(text, v); o.disabled = !!disabled; el.add(o); }
      el.value = value; return el;
    };
    const range = (name, min, max, step, value) => {
      const el = document.createElement("input"); el.type = "range"; el.min = min; el.max = max; el.step = step; el.value = value; el.dataset.name = name; return el;
    };
    const note = (text, cls = "muted small") => { const p = document.createElement("p"); p.className = cls; p.textContent = text; box.append(p); return p; };

    const h = document.createElement("h3"); h.textContent = "Как слушать"; box.append(h);
    row("Режим", select("mode", [["wake", "По слову «Джарвис» (микрофон слушает всё время)"],
      ["dialog", "Диалог — без имени, микрофон выключится сам после тишины"], ["button", "Только по кнопке микрофона"]], s.mode || "wake"),
      "Микрофон включается только вашей кнопкой и выключается кнопкой «■ Выключить микрофон».");
    if ((s.mode || "wake") === "dialog") row("Диалог заканчивается после тишины, с", range("dialog_idle_s", 10, 900, 10, s.dialog_idle_s || 60), `${s.dialog_idle_s || 60} с`);
    if ((s.mode || "wake") !== "button") {
      const bi = document.createElement("input"); bi.type = "checkbox"; bi.checked = s.barge_in !== false; bi.dataset.name = "barge_in";
      row("Перебивать голосом", bi, "Пока Джарвис говорит, микрофон не выключается: скажите что-нибудь — он замолчит и выслушает.");
      if (s.barge_in !== false && s.stt_engine !== "browser") row("Перебивание: во сколько раз громче эха", range("barge_ratio", 1.2, 8, 0.1, s.barge_ratio || 2.5),
        `${s.barge_ratio || 2.5}× — больше значит реже срабатывает от собственной речи`);
    }
    row("Язык распознавания", select("lang_mode", [["fixed", "Русский"], ["auto", "Определять сам (Whisper) и отвечать голосом этого языка"]],
      s.lang_mode || "fixed"), s.stt_engine === "browser" ? "Браузер слушает выбранный язык; «сам» здесь влияет только на голос ответа." : "");
    const h2 = document.createElement("h3"); h2.textContent = "Движки"; box.append(h2);
    row("Распознавание речи", select("stt_engine", [
      ["browser", "Браузер (Web Speech)"],
      ["whisper", "Whisper на этом компьютере" + (av.whisper.installed ? "" : " — не установлен"), !av.whisper.installed],
      ["sherpa", "sherpa-onnx на этом компьютере" + (av.sherpa.installed ? "" : " — не установлен"), !av.sherpa.installed],
    ], s.stt_engine));
    if (s.stt_engine === "whisper") {
      row("Модель Whisper", select("whisper_model", Object.keys(WHISPER_MB).map((m) =>
        [m, `${m} (${WHISPER_MB[m] >= 1000 ? (WHISPER_MB[m] / 1000).toFixed(1).replace(".", ",") + " ГБ" : WHISPER_MB[m] + " МБ"})` +
            (av.whisper.downloaded.includes(m) ? " ✓" : "")]), s.whisper_model));
      row("Где запускать", select("whisper_device", [["auto", "Сам решит"], ["cpu", "Процессор (int8)"], ["cuda", "Видеокарта (float16)"]], s.whisper_device),
          info.whisper_advice.why);
      if (info.whisper_advice.warning) note(info.whisper_advice.warning, "warn small");
      if (!av.whisper.downloaded.includes(s.whisper_model)) {
        const b = document.createElement("button"); b.type = "button"; b.className = "btn";
        b.textContent = `Скачать модель ${s.whisper_model} (${WHISPER_MB[s.whisper_model]} МБ)`;
        b.addEventListener("click", async () => {
          if (!(await ask(`Скачать модель Whisper «${s.whisper_model}» (≈${WHISPER_MB[s.whisper_model]} МБ) с huggingface.co?`))) return;
          b.disabled = true; b.textContent = "Скачиваю… (может занять несколько минут)";
          try { await postJSON("/api/voice/whisper/download", { model: s.whisper_model }); toast("Модель скачана."); loadVoice(); }
          catch (e) { toast("Не скачалась: " + e.message); b.disabled = false; b.textContent = "Повторить скачивание"; }
        });
        box.append(b);
      }
    }
    if (av.sherpa.installed && s.stt_engine !== "whisper") {
      const about = (n) => ((av.sherpa.catalog || []).find((c) => c.name === n) || {}).about || n;
      const missing = (av.sherpa.catalog || []).filter((c) => !av.sherpa.models.includes(c.name));
      const ready = s.stt_engine === "browser" ? av.sherpa.models : [];
      if (ready.length || missing.length) {
        if (s.stt_engine === "browser") note("Чтобы Джарвис слушал сам, без сервиса браузера, — включите русскую модель. Звук не уходит с компьютера, интернет не нужен.");
        const wrap = document.createElement("div"); wrap.className = "voice-downloads";
        const place = document.createElement("div"); place.className = "voice-setup"; place.hidden = true;
        for (const n of ready) wrap.append(mkButton(`Включить: ${about(n)}`, "", () => setupLocalVoice(place, n)));
        for (const c of missing) wrap.append(mkButton(`Скачать и включить: ${c.about} (${c.mb} МБ)`, "", () => setupLocalVoice(place, c.name)));
        box.append(wrap, place);
      }
    }
    if (s.stt_engine === "sherpa") {
      const models = av.sherpa.models;
      row("Модель sherpa-onnx", select("sherpa_model", [["", models.length ? "— выберите —" : "— нет моделей —"], ...models.map((m) => [m, m])], s.sherpa_model));
      note(`Свою модель sherpa-onnx (папка с encoder, decoder, joiner и tokens.txt) можно положить в ${av.sherpa.folder}.`);
    }
    if (!av.whisper.installed && !av.sherpa.installed) note(`Локальное распознавание — по желанию (ставится отдельно, с вашего согласия). Whisper: ${av.whisper.install}. sherpa-onnx: ${av.sherpa.install}.`);

    row("Озвучка", select("tts_engine", [["browser", "Голос браузера"],
      ["piper", "Piper на этом компьютере" + (av.piper.installed ? "" : " — не установлен"), !av.piper.installed]], s.tts_engine));
    if (!av.piper.installed) note(`Piper — по желанию (ставится отдельно, с вашего согласия): ${av.piper.install}.`);
    if (s.tts_engine === "piper") {
      const voices = av.piper.voices;
      const about = Object.fromEntries((av.piper.catalog || []).map((c) => [c.name + ".onnx", c.about]));
      row("Голос Piper", select("piper_voice", [["", voices.length ? "— выберите —" : "— нет голосов —"],
        ...voices.map((v) => [v, about[v] ? `${about[v]} (${v.replace(/\.onnx$/, "")})` : v.replace(/\.onnx$/, "")])], s.piper_voice));
      // Русские голоса Piper — кнопкой, с согласия: каждый ≈63 МБ с huggingface.co.
      const missing = (av.piper.catalog || []).filter((c) => !voices.includes(c.name + ".onnx"));
      if (missing.length) {
        const wrap = document.createElement("div"); wrap.className = "voice-downloads";
        for (const c of missing) {
          const b = document.createElement("button"); b.type = "button"; b.className = "btn";
          b.textContent = `Скачать: ${c.about} (${c.mb} МБ)`;
          b.addEventListener("click", async () => {
            if (!(await ask(`Скачать голос Piper «${c.about}» (≈${c.mb} МБ) с huggingface.co?`))) return;
            b.disabled = true; b.textContent = "Скачиваю…";
            try {
              await postJSON("/api/voice/piper/download", { voice: c.name });
              if (!s.piper_voice) await postJSON("/api/voice/settings", { piper_voice: c.name + ".onnx" });
              toast("Голос скачан."); loadVoice();
            } catch (e) { toast("Не скачался: " + e.message); b.disabled = false; b.textContent = `Повторить: ${c.about}`; }
          });
          wrap.append(b);
        }
        box.append(wrap);
      }
      note(`Свои голоса Piper (.onnx вместе с .onnx.json) можно положить в ${av.piper.folder}.`);
    } else if ("speechSynthesis" in window) {
      const lang = (state.voice.lang || "ru-RU").slice(0, 2).toLowerCase();
      const vs = speechSynthesis.getVoices().slice().sort((a, b) =>
        (b.lang.toLowerCase().startsWith(lang) - a.lang.toLowerCase().startsWith(lang)) || a.name.localeCompare(b.name));
      row("Голос браузера", select("browser_voice", [["", "Лучший русский"], ...vs.map((v) => [v.name, `${v.name} (${v.lang})`])], s.browser_voice));
      note("Голосов мало? В Windows: Параметры → Время и язык → Речь → «Добавить голоса» → русский. " +
           "Живее всего звучат голоса Piper на этом компьютере (выберите «Озвучка: Piper»).");
    }
    row("Скорость речи", range("rate", 0.5, 2, 0.05, s.rate), `${s.rate}×`);
    row("Высота голоса", range("pitch", 0.5, 1.5, 0.05, s.pitch ?? 1),
        `${s.pitch ?? 1}× — меньше 1 ниже и глуше, больше 1 выше`);
    row("Громкость", range("volume", 0, 1, 0.05, s.volume), `${Math.round(s.volume * 100)}%`);
    if (s.stt_engine !== "browser") {
      row("Пауза — конец фразы, мс", range("vad_silence_ms", 300, 3000, 100, s.vad_silence_ms), `${s.vad_silence_ms} мс`);
      row("Чувствительность микрофона", range("vad_threshold", 0.003, 0.08, 0.001, s.vad_threshold),
          `порог ${s.vad_threshold} — меньше значит чувствительнее (слышит тихий голос, но и шум)`);
      const ad = document.createElement("input"); ad.type = "checkbox"; ad.checked = s.adaptive_vad !== false; ad.dataset.name = "adaptive_vad";
      row("Подстраивать порог под шум комнаты", ad, "в шумной комнате порог поднимается сам");
    }
    const stream = document.createElement("input"); stream.type = "checkbox"; stream.checked = s.stream_sentences; stream.dataset.name = "stream_sentences";
    row("Говорить по предложениям, пока ответ печатается", stream);

    // Английские слова в русской речи: распознавание пишет «клод код» — словарь превращает в «Claude Code».
    const fixes = document.createElement("textarea"); fixes.dataset.name = "fixes"; fixes.rows = 6; fixes.value = s.fixes || "";
    fixes.className = "voice-text"; fixes.spellcheck = false;
    row("Словарь: что слышится = что имелось в виду", fixes,
        "По строке на замену, например «дискорд = Discord». Работает для всего, что сказано голосом.");
    if (s.stt_engine === "whisper" || s.stt_engine === "sherpa") {
      const hot = document.createElement("input"); hot.type = "text"; hot.dataset.name = "hotwords"; hot.value = s.hotwords || "";
      hot.placeholder = "Claude Code, Discord, Python"; hot.className = "voice-text";
      row("Подсказать слова", hot, "Через запятую: имена, названия, термины, которые вы часто говорите, — распознавание будет чаще их узнавать. Имя «Джарвис» подсказывается само.");
    }

    const test = document.createElement("button"); test.type = "button"; test.className = "btn"; test.innerHTML = icon("speaker") + " Проверить голос";
    test.addEventListener("click", () => { const was = state.speakOn; state.speakOn = true; say("Привет! Я Джарвис. Так звучит мой голос."); state.speakOn = was; });
    box.append(test);
    note(info.privacy);

    for (const el of box.querySelectorAll("[data-name]")) {
      el.addEventListener("change", async () => {
        const value = el.type === "checkbox" ? el.checked : el.value;
        const num = el.type === "range" ? Number(value) : value;
        try { await postJSON("/api/voice/settings", { [el.dataset.name]: num }); await loadVoice(); pickVoice(); applyVoiceMode(); }
        catch (e) { toast("Не сохранилось: " + e.message); loadVoice().catch(() => {}); }
        if (el.dataset.name === "stt_engine" && state.micOn) { setMic(false); toast("Распознавание переключено — включите микрофон снова."); }
      });
    }
  }

  // Своя модель: проверка, загрузка в память, готовность — в строке состояния и всплывающих сообщениях.
  function onOllamaState(ev) {
    const was = state.modelLoading;
    state.modelLoading = ev.state === "checking" || ev.state === "loading" ? (ev.message || "загружаю модель…") : "";
    if (ev.state === "ready" && was) toast(ev.message || "Модель готова.");
    else if (["missing", "offline", "error"].includes(ev.state) && ev.message) toast(ev.message);
    setOllamaChip(ev.state, ev.message);
    refreshOrb();
  }

  // ---------- строка состояния: кто отвечает, Ollama, связь ----------
  const OLLAMA_CHIP = { idle: ["Ollama: подключена", "idle"], checking: ["Ollama: проверяю…", "busy"], loading: ["Ollama: загружаю модель…", "busy"],
                        ready: ["Ollama: готова", "on"], unloaded: ["Ollama: модель выгружена", "idle"], missing: ["Ollama: нет модели", "bad"],
                        offline: ["Ollama: не запущена", "bad"], error: ["Ollama: ошибка", "bad"] };
  function setOllamaChip(st, message) {
    const [text, cls] = OLLAMA_CHIP[st] || [`Ollama: ${st}`, "idle"];
    els.ollamaChip.textContent = text;
    els.ollamaChip.dataset.kind = cls;
    els.ollamaChip.title = message || "Своя модель в Ollama";
  }
  function setBrainChip(id) {
    state.activeBrain = id || null;
    const p = state.providers && state.providers.find((x) => x.id === id);
    const model = p && p.model ? ` · ${p.model}` : "";
    els.brainChip.textContent = id ? `ИИ: ${BRAIN_NAMES[id] || id}${model}` : "ИИ: не подключён";
    els.brainChip.dataset.kind = id ? "on" : "bad";
    els.ollamaChip.hidden = !(state.providers || []).some((x) => x.id === "ollama" && x.key);
  }
  function setLink(on) {
    els.linkChip.dataset.on = on ? "1" : "0";
    els.linkChip.textContent = on ? "на связи" : "нет связи";
  }
  const MINI_MODES = { minibrain: "MiniBrain Only", hybrid: "Hybrid Mode", ollama: "Ollama Mode" };
  function applyStatus(st) {
    state.providers = st.providers || [];
    state.miniMode = (st.minibrain && st.minibrain.mode) || "off";
    els.miniChip.hidden = !MINI_MODES[state.miniMode];
    els.miniChip.textContent = MINI_MODES[state.miniMode] || "";
    els.miniChip.dataset.kind = state.miniMode === "ollama" ? "idle" : "on";
    setBrainChip(st.active || null);
    const name = st.name || "Джарвис";
    els.assistantName.textContent = name;
    if (els.emptyName) els.emptyName.textContent = name;
    mirror.on = !!(st.app && st.app.widget);
    if (st.ollama) setOllamaChip(st.ollama.state, st.ollama.message);
  }

  // ---------- режим своей модели: AUTO / FAST / SMART ----------
  const MODES = {
    auto: { icon: "bolt", next: "fast", title: "AUTO: обычные ответы сразу, над трудным модель размышляет. Нажми — FAST.",
            toast: "AUTO: отвечаю сразу, а над трудным думаю." },
    fast: { icon: "bolt", next: "smart", title: "FAST: быстрые ответы без размышлений. Нажми — SMART.",
            toast: "FAST: быстрые ответы без размышлений." },
    smart: { icon: "ai", next: "auto", title: "SMART: модель всегда размышляет перед ответом — вдумчивее, но медленнее. Нажми — AUTO.",
             toast: "SMART: модель будет размышлять — ответы вдумчивее, но медленнее." },
  };
  const modeOf = (p) => (p && p.settings && MODES[p.settings.mode] ? p.settings.mode : "fast");
  function showMode(p) {
    state.ollama = p || null;
    const on = !!(p && p.key && p.first);
    els.modeToggle.hidden = !on;
    if (!on) return;
    const mode = modeOf(p);
    const sm = p.settings && p.settings.smart_model;
    els.modeToggle.innerHTML = icon(MODES[mode].icon) + `<span>${mode.toUpperCase()}</span>`;
    els.modeToggle.dataset.mode = mode;
    els.modeToggle.title = MODES[mode].title + (sm && mode !== "fast" ? ` Для трудного — ${sm}.` : "");
  }

  async function setMode(mode) {
    const r = await postJSON("/api/ollama/settings", { mode });
    const p = (r.providers || []).find((x) => x.id === "ollama");
    showMode(p);
    for (const radio of document.querySelectorAll("#ollamaBox [name=mode]")) radio.checked = radio.value === mode;
    toast(MODES[mode].toast);
    return p;
  }

  // ---------- память ----------
  // Раздел «Память» (факты, граф, проверка, копии) — в features.js.

  // Поиск по разговорам в боковой панели
  let chatTimer = null;
  els.chatSearch.addEventListener("input", () => {
    clearTimeout(chatTimer);
    chatTimer = setTimeout(() => { if (els.chatSearch.value.trim()) searchChats(els.chatSearch.value); else loadChats(); }, 250);
  });
  async function searchChats(q) {
    let found;
    try { found = (await api("/api/search?q=" + encodeURIComponent(q))).chats; } catch { return; }
    els.chatList.innerHTML = "";
    if (!found.length) { els.chatList.innerHTML = `<div class="empty-state">${icon("search")}<span>Ничего не нашлось.</span></div>`; return; }
    for (const c of found) {
      const b = document.createElement("button");
      b.type = "button"; b.className = "chat-item found" + (c.id === state.chatId ? " active" : "");
      const t = document.createElement("span"); t.className = "t"; t.textContent = c.title || "Без названия";
      const sn = document.createElement("small"); sn.className = "muted snippet"; sn.textContent = c.snippet;
      b.append(t, sn);
      b.addEventListener("click", () => { openChat(c.id); showView("chat"); els.sidebar.classList.remove("open"); });
      els.chatList.append(b);
    }
  }

  function fillList(ul, items, label, remove, emptyText) {
    ul.innerHTML = "";
    if (!items.length) { const li = document.createElement("li"); li.className = "muted"; li.textContent = emptyText; ul.appendChild(li); return; }
    for (const it of items) {
      const li = document.createElement("li");
      const span = document.createElement("span");
      span.textContent = label(it);
      const del = document.createElement("button");
      del.type = "button"; del.className = "mini"; del.innerHTML = icon("trash"); del.title = "Удалить"; del.setAttribute("aria-label", "Удалить");
      del.addEventListener("click", async () => { await remove(it); li.remove(); });
      li.append(span, del);
      ul.appendChild(li);
    }
  }

  // ---------- мозг и ключи ----------
  const KEY_HELP = {
    claude: { how: "Зайди на сайт, войди, нажми «Create Key», скопируй ключ. Платно: нужно пополнить баланс. Можно и без ключа: войти командой ant auth login.", ph: "sk-ant-…", site: "console.anthropic.com" },
    gemini: { how: "Войди своим Google-аккаунтом, нажми «Create API key», скопируй ключ. Есть бесплатный лимит.", ph: "AIza…", site: "aistudio.google.com" },
    grok: { how: "Войди, открой «API Keys», нажми «Create API Key», скопируй ключ. Платно.", ph: "xai-…", site: "console.x.ai" },
  };

  function renderProviders(list) {
    els.providerList.innerHTML = "";
    for (const p of list) {
      const help = KEY_HELP[p.id] || { how: "", ph: "", site: p.key_page };
      const box = document.createElement("form");
      box.className = "provider";
      box.innerHTML = `
        <div class="provider-head"><b></b><span class="status"></span><span class="muted small model"></span></div>
        <div class="how"></div>
        <div class="key-row"><input type="password" autocomplete="off"><button class="btn primary" type="submit">Сохранить</button></div>
        <div class="key-msg"></div>`;
      box.querySelector("b").textContent = p.name;
      const status = box.querySelector(".status");
      status.textContent = p.key ? "подключён" : "нет ключа";
      status.classList.toggle("on", p.key);
      box.querySelector(".model").textContent = p.model ? `модель ${p.model}` : "";
      if (p.key && p.resting) {
        status.textContent = "недавно не ответил"; status.classList.remove("on");
        box.querySelector(".key-msg").textContent = p.resting;
      }
      const how = box.querySelector(".how");
      const link = document.createElement("a");
      link.href = p.key_page; link.target = "_blank"; link.rel = "noopener noreferrer"; link.textContent = help.site;
      how.append("Где взять ключ: ", link, ". " + help.how);
      const input = box.querySelector("input");
      input.placeholder = p.saved_key ? "ключ сохранён — вставь новый, чтобы заменить" : help.ph;
      input.setAttribute("aria-label", `Ключ ${p.name}`);
      if (p.saved_key) {
        const del = document.createElement("button");
        del.type = "button"; del.className = "del-key"; del.textContent = "удалить ключ";
        del.addEventListener("click", async () => {
          if (!(await ask(`Удалить ключ ${p.name}?`))) return;
          const r = await api(`/api/key/${p.id}`, { method: "DELETE" });
          applyProviders(r.providers);
        });
        box.querySelector(".provider-head").appendChild(del);
      }
      box.addEventListener("submit", async (e) => {
        e.preventDefault();
        const msg = box.querySelector(".key-msg");
        msg.textContent = "";
        try {
          const res = await fetch("/api/key", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ provider: p.id, key: input.value }) });
          const data = await res.json();
          if (!res.ok) throw new Error(data.detail || res.status);
          applyProviders(data.providers);
          toast(`Ключ ${p.name} сохранён.`);
        } catch (err) {
          msg.textContent = "Не получилось: " + err.message;
        }
      });
      els.providerList.appendChild(box);
    }
  }

  // ---------- своя нейросеть в Ollama ----------
  async function postJSON(path, body) {
    const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `ошибка ${res.status}`);
    return data;
  }

  const GB = (n) => (n / 2 ** 30).toFixed(1).replace(".", ",");
  const PARAMS = [
    ["num_ctx", "Контекст (num_ctx)", "сколько токенов модель держит в голове; больше — помнит дольше, но ест видеопамять"],
    ["num_predict", "Длина ответа FAST", "предел в токенах; -1 — без предела"],
    ["num_predict_smart", "Длина ответа SMART", "размышления тоже считаются в этот предел"],
    ["temperature", "Температура", "0 — строго и одинаково, 1 — свободнее"],
    ["top_p", "top_p", "пусто — значение самой модели"],
    ["keep_alive", "Держать в памяти", "после ответа: 10m, 1h, 30s; -1 — всегда, 0 — сразу выгружать"],
  ];

  function renderOllama(p) {
    els.ollamaBox.innerHTML = "";
    if (!p) return;
    const box = document.createElement("form");
    box.className = "provider ollama";
    box.innerHTML = `
      <div class="provider-head"><b>Ollama</b><span class="status"></span><span class="muted small model"></span></div>
      <div class="how">Нейросеть работает прямо на твоём компьютере: бесплатно, без ключей и без интернета.
        <ol>
          <li>Установи Ollama: <a href="https://ollama.com/download" target="_blank" rel="noopener noreferrer">ollama.com/download</a>.</li>
          <li>Скачай модель кнопкой ниже или командой <code></code>.</li>
          <li>Нажми «Найти модели», выбери свою и «Подключить».</li>
        </ol></div>
      <div class="recommend"></div>
      <div class="key-row"><input name="url" autocomplete="off" spellcheck="false" aria-label="Адрес Ollama">
        <button class="btn" type="button" data-act="find">Найти модели</button></div>
      <div class="key-row"><select name="model" aria-label="Модель Ollama"></select>
        <button class="btn primary" type="submit">Подключить</button></div>
      <div class="ollama-extra" hidden>
        <div class="mode-row" role="radiogroup" aria-label="Режим">
          <label class="mode-opt"><input type="radio" name="mode" value="auto"><span><b>AUTO</b><br><span class="muted small">сразу, но над трудным думает</span></span></label>
          <label class="mode-opt"><input type="radio" name="mode" value="fast"><span><b>FAST</b><br><span class="muted small">всегда быстро, без размышлений</span></span></label>
          <label class="mode-opt"><input type="radio" name="mode" value="smart"><span><b>SMART</b><br><span class="muted small">всегда размышляет, медленнее</span></span></label>
        </div>
        <label class="field"><span class="small muted">Модель для трудных вопросов: SMART и AUTO (необязательно — побольше)</span>
          <select name="smart" aria-label="Модель для SMART"></select></label>
        <div class="fit small muted"></div>
        <details class="params"><summary>Параметры модели</summary>
          <div class="param-grid"></div>
          <div class="key-row"><button class="btn" type="button" data-act="save">Сохранить параметры</button></div>
        </details>
        <div class="ollama-status small muted"></div>
        <div class="key-row"><button class="btn" type="button" data-act="load">Загрузить в память</button>
          <button class="btn ghost" type="button" data-act="unload">Выгрузить из памяти</button></div>
      </div>
      <details><summary>Ollama на другом сервере просит ключ</summary>
        <div class="key-row"><input name="key" type="password" autocomplete="off" aria-label="Ключ Ollama"></div></details>
      <div class="how small">Чтобы Джарвис на своей модели ставил напоминания, запоминал и открывал сайты и программы,
        модель должна уметь инструменты (tools): подойдут qwen3.5, qwen3, llama3.1, mistral-nemo, gpt-oss.
        Модель без инструментов тоже ответит, но только разговором.</div>
      <div class="key-msg"></div>`;
    const settings = p.settings || {};
    box.querySelector("ol code").textContent = `ollama pull ${p.recommended || "qwen3.5:4b-q4_K_M"}`;
    const status = box.querySelector(".status");
    status.textContent = p.key ? "подключена" : "не подключена";
    status.classList.toggle("on", p.key);
    box.querySelector(".model").textContent = p.model ? `модель ${p.model}` : "";
    const url = box.querySelector("[name=url]");
    url.value = p.url || "http://127.0.0.1:11434";
    url.placeholder = "http://127.0.0.1:11434";
    const key = box.querySelector("[name=key]");
    key.placeholder = p.saved_key ? "ключ сохранён — вставь новый, чтобы заменить" : "обычно не нужен";
    const select = box.querySelector("[name=model]");
    const smart = box.querySelector("[name=smart]");
    const msg = box.querySelector(".key-msg");
    const extra = box.querySelector(".ollama-extra");
    extra.hidden = !p.key;
    let installed = [];

    const option = (sel, value, text) => { const o = document.createElement("option"); o.value = value; o.textContent = text; sel.appendChild(o); };
    const fill = (models) => {
      installed = models || [];
      select.innerHTML = "";
      const list = [...new Set([...installed.map((m) => m.name), ...(p.model ? [p.model] : [])])];
      if (!list.length) option(select, "", "— моделей пока нет: нажми «Найти модели» —");
      for (const m of list) {
        const info = installed.find((x) => x.name === m);
        option(select, m, info && info.size ? `${m} · ${GB(info.size)} ГБ` : m);
      }
      if (p.model) select.value = p.model;
      smart.innerHTML = "";
      option(smart, "", "— та же модель, только с размышлениями —");
      for (const m of [...new Set([...list, ...(settings.smart_model ? [settings.smart_model] : [])])]) if (m !== p.model) option(smart, m, m);
      smart.value = settings.smart_model || "";
    };
    fill([]);
    const note = (text, ok = false) => { msg.textContent = text; msg.classList.toggle("ok", ok); };
    const saved = (r) => { Object.assign(settings, r.settings || {}); showMode((r.providers || []).find((x) => x.id === "ollama")); };

    // режим
    for (const r of box.querySelectorAll("[name=mode]")) {
      r.checked = (settings.mode || "fast") === r.value;
      r.addEventListener("change", () => setMode(r.value).catch((e) => note(e.message)));
    }
    smart.addEventListener("change", async () => {
      try { saved(await postJSON("/api/ollama/settings", { smart_model: smart.value })); note(smart.value ? `В SMART отвечает ${smart.value}.` : "В SMART отвечает основная модель.", true); refresh(true); }
      catch (e) { note(e.message); }
    });

    // параметры
    const grid = box.querySelector(".param-grid");
    for (const [name, label, hint] of PARAMS) {
      const f = document.createElement("label");
      f.className = "field";
      f.innerHTML = `<span class="small"></span><input name="p_${name}" autocomplete="off" spellcheck="false"><span class="muted small"></span>`;
      f.querySelector("span").textContent = label;
      f.querySelector("span.muted").textContent = hint;
      const v = settings[name];
      f.querySelector("input").value = v === null || v === undefined ? "" : String(v);
      grid.appendChild(f);
    }
    box.querySelector("[data-act=save]").addEventListener("click", async () => {
      const body = {};
      for (const [name] of PARAMS) body[name] = box.querySelector(`[name=p_${name}]`).value.trim();
      try { saved(await postJSON("/api/ollama/settings", body)); note("Параметры сохранены — действуют со следующего ответа.", true); refresh(true); }
      catch (e) { note("Не получилось: " + e.message); }
    });

    // память
    box.querySelector("[data-act=load]").addEventListener("click", async () => {
      try { await postJSON("/api/ollama/load", {}); note("Загружаю модель в память…", true); } catch (e) { note(e.message); }
    });
    box.querySelector("[data-act=unload]").addEventListener("click", async () => {
      try { await postJSON("/api/ollama/unload", {}); note("Модель выгружена: видеопамять свободна.", true); refresh(true); } catch (e) { note(e.message); }
    });

    const showState = (st) => {
      const lines = [];
      lines.push(`Ollama ${st.version}${st.version_ok ? "" : " — для моделей qwen3.5 нужна 0.30 или новее: обнови с ollama.com/download"}`);
      for (const m of st.loaded || []) {
        const where = m.gpu_percent >= 98 ? "целиком в видеокарте" : m.gpu_percent ? `${m.gpu_percent}% в видеокарте, остальное на процессоре` : "на процессоре";
        lines.push(`в памяти: ${m.name} — ${GB(m.size)} ГБ, ${where}`);
      }
      if (!(st.loaded || []).length) lines.push("сейчас ни одна модель не загружена");
      const hw = st.hardware || {};
      for (const g of hw.gpus || []) lines.push(`${g.name}: свободно ${GB(g.free)} из ${GB(g.total)} ГБ видеопамяти`);
      if (hw.ram) lines.push(`оперативная память: свободно ${GB(hw.ram.available)} из ${GB(hw.ram.total)} ГБ`);
      box.querySelector(".ollama-status").textContent = lines.join(" · ");
      const fits = st.fits || {};
      const sm = smart.value;
      box.querySelector(".fit").textContent = sm && fits[sm] ? `${sm}: ${fits[sm].message}` : "";
      renderRecommend(st);
    };

    // рекомендуемые модели и скачивание (только по кнопке)
    const renderRecommend = (st) => {
      const rec = box.querySelector(".recommend");
      rec.innerHTML = "";
      if (!st || !st.recommended) return;
      const head = document.createElement("div");
      head.className = "small";
      head.innerHTML = "<b>Для этого компьютера</b>";
      rec.appendChild(head);
      for (const r of st.recommended) {
        const row = document.createElement("div");
        row.className = "rec-row";
        const info = document.createElement("div");
        info.className = "small";
        const title = document.createElement("b");
        title.textContent = r.model;
        const what = r.role === "main" ? " — основная: быстрая и лёгкая, для видеокарты от 6 ГБ"
          : " — для SMART, необязательная: умнее, но медленнее; в видеокарту 8 ГБ целиком не помещается";
        const fit = document.createElement("div");
        fit.className = "muted";
        fit.textContent = r.fit ? r.fit.message : "";
        info.append(title, what, fit);
        const act = document.createElement("div");
        act.className = "rec-act";
        if (r.installed) {
          const done = document.createElement("span");
          done.className = "small"; done.textContent = "скачана";
          const use = document.createElement("button");
          use.type = "button"; use.className = "btn";
          if (r.role === "main") {
            use.textContent = p.model === r.model ? "подключена" : "Подключить";
            use.disabled = p.model === r.model;
            use.addEventListener("click", () => connect(r.model));
          } else {
            use.textContent = settings.smart_model === r.model ? "в SMART" : "Для SMART";
            use.disabled = settings.smart_model === r.model || !p.key;
            use.addEventListener("click", async () => {
              try {
                saved(await postJSON("/api/ollama/settings", { smart_model: r.model, mode: "smart" }));
                smart.value = r.model;
                for (const radio of box.querySelectorAll("[name=mode]")) radio.checked = radio.value === "smart";
                toast(`SMART: ${r.model}`);
                refresh(true);
              }
              catch (e) { note(e.message); }
            });
          }
          act.append(done, use);
        } else {
          const dl = document.createElement("button");
          dl.type = "button"; dl.className = "btn"; dl.textContent = "Скачать";
          dl.disabled = !st.version_ok;
          dl.title = st.version_ok ? "" : "Сначала обнови Ollama до 0.30 или новее";
          dl.addEventListener("click", () => pull(r.model, r.size, act));
          act.appendChild(dl);
        }
        row.append(info, act);
        rec.appendChild(row);
      }
    };

    const pull = async (model, size, place) => {
      if (!(await ask(`Скачать модель ${model}${size ? ` (≈${GB(size)} ГБ)` : ""}? Она займёт место на диске; скачивание может идти несколько минут.`))) return;
      place.innerHTML = "";
      const bar = document.createElement("progress");
      bar.max = 1; bar.value = 0;
      const label = document.createElement("span");
      label.className = "small muted"; label.textContent = "начинаю…";
      place.append(bar, label);
      try {
        const res = await fetch("/api/ollama/pull", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model, url: url.value }) });
        if (!res.ok) { const d = await res.json().catch(() => ({})); throw new Error(d.detail || `ошибка ${res.status}`); }
        let failed = "";
        await readSSE(res, (ev) => {
          if (ev.type === "progress") {
            if (ev.total) { bar.max = ev.total; bar.value = ev.completed; label.textContent = `${GB(ev.completed)} из ${GB(ev.total)} ГБ`; }
            else label.textContent = ev.status;
          } else if (ev.type === "error") failed = ev.message;
        });
        if (failed) throw new Error(failed);
        toast(`Модель ${model} скачана.`);
        if (!p.model && model === p.recommended) await connect(model);
        else refresh(false);
      } catch (e) {
        note("Не скачалась: " + e.message);
        refresh(true);
      }
    };

    const refresh = async (quiet) => {
      if (!quiet) note("Ищу Ollama…", true);
      try {
        const st = await postJSON("/api/ollama/state", { url: url.value, key: key.value });
        url.value = st.url;
        if (!st.ok) { if (!quiet || p.key) note(st.error); renderRecommend(null); return; }
        fill(st.models);
        showState(st);
        if (!quiet) {
          if (st.models.length) note(`Ollama ${st.version} на связи. Моделей: ${st.models.length}.`, true);
          else note(`Ollama на связи, но моделей нет. Скачай рекомендуемую кнопкой «Скачать» выше.`);
        }
      } catch (err) {
        if (!quiet || p.key) note(err.message);
      }
    };

    const connect = async (model) => {
      note("Подключаю…", true);
      try {
        const r = await postJSON("/api/ollama", { url: url.value, model, key: key.value });
        els.brainSelect.value = r.brain;
        applyProviders(r.providers);
        toast(`Теперь отвечает твоя нейросеть: ${model} в Ollama.`);
        postJSON("/api/ollama/load", {}).catch(() => {});
      } catch (err) { note("Не получилось: " + err.message); }
    };

    box.querySelector("[data-act=find]").addEventListener("click", () => refresh(false));
    if (p.key) {
      const off = document.createElement("button");
      off.type = "button"; off.className = "del-key"; off.textContent = "отключить";
      off.addEventListener("click", async () => {
        if (!(await ask("Отключить Ollama?"))) return;
        try {
          const r = await postJSON("/api/ollama", { url: url.value, model: "" });
          els.brainSelect.value = r.brain;
          applyProviders(r.providers);
          toast("Ollama отключена.");
        } catch (err) { note(err.message); }
      });
      box.querySelector(".provider-head").appendChild(off);
    }
    box.addEventListener("submit", (e) => {
      e.preventDefault();
      if (!select.value) { note("Сначала нажми «Найти модели» и выбери модель."); return; }
      connect(select.value);
    });
    els.ollamaBox.appendChild(box);
    refresh(true);
  }

  function applyProviders(list) {
    renderOllama(list.find((p) => p.id === "ollama"));
    showMode(list.find((p) => p.id === "ollama"));
    renderProviders(list.filter((p) => p.id !== "ollama"));
    updateBanner(list);
  }

  // Режим JARVIS MiniBrain или мозг сменились: метки в шапке, подсказка и FAST/SMART — под новый порядок.
  const refreshStatus = () => api("/api/status").then((st) => {
    applyStatus(st);
    updateBanner(st.providers || []);
    showMode((st.providers || []).find((p) => p.id === "ollama"));
  }).catch(() => {});
  els.miniChip.addEventListener("click", () => openSection("minibrain"));

  async function openSettings() {
    const st = await api("/api/status");
    els.brainSelect.value = st.brain || "auto";
    els.speedSelect.value = st.speed || "normal";
    applyStatus(st);
    applyProviders(st.providers || []);
    api("/api/websearch").then(renderSearch).catch(() => {});
    showDialog(els.settingsDialog);
  }

  // ---------- разделы ----------
  const DIALOGS = () => [...document.querySelectorAll("dialog")];
  // Разделы — панели рядом с полосой разделов (не модальные): между ними можно переключаться сразу.
  function showDialog(dlg) {
    for (const d of DIALOGS()) if (d !== dlg && d.open) d.close();
    dlg.classList.add("panel");
    if (!dlg.open) dlg.show();
    dlg.scrollTop = 0;
  }
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented) return;
    const open = DIALOGS().find((d) => d.open);
    if (open) { e.preventDefault(); open.close(); }
  });
  function markSection(name) {
    for (const b of document.querySelectorAll(".rail-btn")) b.classList.toggle("active", b.dataset.section === name);
  }
  // Главная панель и разговор — два вида основной части окна; разделы-панели открываются поверх.
  function showView(view) {
    if (view !== "home" && view !== "chat") return;
    const changed = state.view !== view;
    state.view = view;
    document.documentElement.dataset.view = view;
    if (!DIALOGS().some((d) => d.open)) markSection(view);
    if (changed) { if (core.refresh) core.refresh(); emit("view", view); }
  }
  const closeDialogs = () => { for (const d of DIALOGS()) if (d.open) d.close(); };
  const SECTIONS = {
    home: async () => { closeDialogs(); els.sidebar.classList.remove("open"); showView("home"); },
    chat: async () => { closeDialogs(); els.sidebar.classList.remove("open"); showView("chat"); els.input.focus(); },
    history: async () => {
      for (const d of DIALOGS()) if (d.open) d.close();
      const html = document.documentElement;
      if (window.matchMedia("(max-width: 760px)").matches) els.sidebar.classList.add("open");
      else if (state.view === "home") { showView("chat"); html.classList.remove("side-collapsed"); }   // на главной списка нет
      else html.classList.toggle("side-collapsed");
      if (!document.documentElement.classList.contains("side-collapsed")) els.chatSearch.focus();
      localStorage.setItem("altron.side", document.documentElement.classList.contains("side-collapsed") ? "hidden" : "shown");
    },
    tools: () => openTools(),
    ai: () => openSettings(),
    voice: () => openVoice(),
    monitor: () => openMonitor(),
    app: () => openAppSettings(),
    about: () => openAbout(),
  };
  async function openSection(name) {
    const fn = SECTIONS[name];
    if (!fn) return;
    markSection(name === "history" ? state.view : name);
    try { await fn(); } catch (e) { toast("Не удалось открыть раздел: " + e.message); markSection(state.view); }
  }
  function watchDialog(d) {
    if (d.dataset.watched) return;
    d.dataset.watched = "1";
    d.addEventListener("close", () => { if (!DIALOGS().some((x) => x.open)) { markSection(state.view); stopMonitor(); } });
  }
  DIALOGS().forEach(watchDialog);

  async function openVoice() {
    showDialog(els.voiceDialog);
    await loadVoice().catch((e) => { els.voiceBox.textContent = "Не удалось загрузить настройки голоса: " + e.message; });
  }

  async function openAppSettings() {
    const st = await api("/api/status");
    els.appVersion.textContent = `Джарвис ${st.version || ""}`;
    els.appFoot.hidden = !(st.app && st.app.can_quit);
    els.appNoWindow.hidden = !!(st.app && st.app.window);
    els.speakToggleBox.checked = state.speakOn;
    for (const id of ["zoomOut", "zoomIn", "zoomReset"]) $(id).parentElement.hidden = !state.desktop;
    els.zoomValue.textContent = Math.round((parseFloat(localStorage.getItem("altron.zoom")) || 1) * 100) + "%";
    showDialog(els.appDialog);
    await loadWindowSettings(st.app).catch(() => { els.windowBox.hidden = true; });
  }

  async function openTools() {
    showDialog(els.toolsDialog);
    const info = await api("/api/tools");
    const w = info.window_control;
    els.winctlBox.hidden = !w.supported || !w.allowed_by_config;
    els.winctlToggle.checked = w.enabled;
    els.toolList.innerHTML = "";
    for (const g of info.groups) {
      const items = info.tools.filter((t) => t.group === g);
      if (!items.length) continue;
      const box = document.createElement("section"); box.className = "tool-group";
      const h = document.createElement("h3"); h.textContent = g; box.appendChild(h);
      for (const t of items) {
        const row = document.createElement("div"); row.className = "tool-row" + (t.enabled ? "" : " off");
        const name = document.createElement("b"); name.textContent = t.label;
        const code = document.createElement("code"); code.textContent = t.name; name.appendChild(code);
        const tag = document.createElement("span"); tag.className = "tool-tag";
        tag.textContent = t.enabled ? (t.confirm ? "с подтверждением" : "включён") : "выключен";
        const desc = document.createElement("div"); desc.className = "muted small";
        desc.textContent = t.enabled ? t.description : `${t.description} — ${t.off_reason}.`;
        row.title = t.name;
        row.append(name, tag, desc);
        box.appendChild(row);
      }
      els.toolList.appendChild(box);
    }
    els.toolStats.textContent = info.stats.length
      ? info.stats.map((t) => `${t.name}: ${t.count}×, в среднем ${fmtMs(t.avg_ms)}`).join(" · ")
      : "С запуска Джарвиса инструменты ещё не запускались.";
  }

  async function openAbout() {
    const a = await api("/api/about");
    els.aboutName.textContent = a.name;
    els.aboutVersion.textContent = `версия ${a.version}${a.frozen ? " · Jarvis.exe" : ""}`;
    const rows = [["Python", a.python], ["Система", a.os], ["Папка Джарвиса", a.home], ["Настройки и ключи", a.config_dir],
                  ["Память (база)", `${a.database} · схема ${a.schema_version}`], ["Рабочая папка", a.workspace],
                  ["Окно", a.window ? "своё окно" : "браузер"], ["Трей", a.tray ? "есть" : "нет"]];
    els.aboutList.innerHTML = "";
    for (const [k, v] of rows) {
      const dt = document.createElement("dt"); dt.textContent = k;
      const dd = document.createElement("dd"); dd.textContent = v;
      els.aboutList.append(dt, dd);
    }
    showDialog(els.aboutDialog);
  }

  // ---------- мониторинг ПК ----------
  let monTimer = null;
  const fmtMs = (ms) => ms == null ? "—" : ms >= 1000 ? (ms / 1000).toFixed(1) + " с" : Math.round(ms) + " мс";
  function meter(label, pct, text) {
    const el = document.createElement("div"); el.className = "meter";
    const p = Math.max(0, Math.min(100, pct || 0));
    el.innerHTML = `<div class="meter-head"><span></span><b></b></div><div class="bar"><i></i></div>`;
    el.querySelector("span").textContent = label;
    el.querySelector("b").textContent = text;
    el.querySelector("i").style.width = p + "%";
    el.dataset.level = p > 90 ? "hot" : p > 70 ? "warm" : "ok";
    return el;
  }
  // История значений для мини-графиков: последние 40 замеров (≈ 1,5 минуты) на каждый показатель.
  const monHist = new Map();
  function pushHist(key, v) {
    const h = monHist.get(key) || [];
    h.push(Math.max(0, Math.min(100, v || 0)));
    if (h.length > 40) h.shift();
    monHist.set(key, h);
    return h;
  }
  function sparkSvg(h) {
    const n = 40, W = 100, H = 30;
    const pts = h.map((v, i) => [((n - h.length + i) / (n - 1)) * W, H - (v / 100) * (H - 2) - 1]);
    const line = pts.map((p) => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" ");
    const last = pts[pts.length - 1] || [W, H];
    const area = pts.length > 1 ? `M${pts[0][0].toFixed(1)},${H} L${line.replace(/ /g, " L")} L${last[0].toFixed(1)},${H} Z` : "";
    const grid = `<line class="grid" x1="0" x2="${W}" y1="${H / 2}" y2="${H / 2}"/>`;
    if (pts.length < 2) return grid;                    // линия появится со второго замера
    return grid + `<path class="area" d="${area}"/><polyline class="line" points="${line}"/>`;
  }
  // Показатель с графиком: обновляется на месте, без перестройки — полоска и линия плавно сдвигаются.
  function liveMeter(box, key, label, pct, text) {
    let el = box.querySelector(`.meter[data-key="${CSS.escape(key)}"]`);
    if (!el) {
      el = meter(label, pct, text);
      el.dataset.key = key;
      el.insertAdjacentHTML("beforeend", `<svg class="spark" viewBox="0 0 100 30" preserveAspectRatio="none" aria-hidden="true"></svg>`);
      box.appendChild(el);
    }
    const p = Math.max(0, Math.min(100, pct || 0));
    el.querySelector(".meter-head span").textContent = label;
    el.querySelector(".meter-head b").textContent = text;
    el.querySelector(".bar i").style.width = p + "%";
    el.dataset.level = p > 90 ? "hot" : p > 70 ? "warm" : "ok";
    el.dataset.seen = "1";
    el.querySelector(".spark").innerHTML = sparkSvg(pushHist(key, p));
    return el;
  }
  function corePerfLine() {
    const st = window.PlasmaCore && window.PlasmaCore.stats ? window.PlasmaCore.stats() : null;
    if (!st) return "";
    const eff = document.documentElement.dataset.perfEff || "quality";
    return `<span>Ядро: <b>${st.renderer === "webgl" ? "WebGL" : "Canvas 2D"}</b></span><span>Кадров: <b>${st.fps || 0}</b>/с</span>` +
      `<span>Кадр на процессоре: <b>${st.cpuMs} мс</b></span><span>Масштаб: <b>${Math.round(st.scale * 100)}%</b></span>` +
      `<span>Режим: <b>${eff === "economy" ? "экономный" : "качество"}</b></span>`;
  }
  function stopMonitor() { if (monTimer) { clearTimeout(monTimer); monTimer = null; } }
  async function refreshMonitor() {
    monTimer = null;
    if (!els.monitorDialog.open) return;
    try {
      const m = await api("/api/monitor");
      const grid = els.monGrid;
      for (const x of grid.querySelectorAll(":scope > :not(.meter)")) x.remove();
      for (const x of grid.querySelectorAll(".meter")) delete x.dataset.seen;
      if (m.cpu) liveMeter(grid, "cpu", "Процессор", m.cpu.percent, `${Math.round(m.cpu.percent)}% · ${m.cpu.threads} потоков`);
      if (m.ram) liveMeter(grid, "ram", "Оперативная память", m.ram.percent, `${GB(m.ram.used)} из ${GB(m.ram.total)} ГБ`);
      (m.gpus || []).forEach((g, i) => {
        liveMeter(grid, "vram" + i, `Видеопамять · ${g.name}`, g.total ? (g.used / g.total) * 100 : 0, `${GB(g.used)} из ${GB(g.total)} ГБ`);
        if (g.util != null) liveMeter(grid, "gpu" + i, "Загрузка видеокарты", g.util, `${Math.round(g.util)}%${g.temp != null ? ` · ${Math.round(g.temp)}°C` : ""}`);
      });
      for (const x of grid.querySelectorAll(".meter:not([data-seen])")) x.remove();
      if (!m.cpu && !m.ram) grid.insertAdjacentHTML("beforeend", "<p class='muted small'>Нет пакета psutil — процессор и память не видны.</p>");
      else if (!(m.gpus || []).length) grid.insertAdjacentHTML("beforeend", "<p class='muted small'>Видеокарта NVIDIA не найдена (нет nvidia-smi).</p>");
      if (m.altron_ram) grid.insertAdjacentHTML("beforeend", `<p class='muted small'>Сам Джарвис занимает ${Math.round(m.altron_ram / 2 ** 20)} МБ памяти.</p>`);
      const pl = corePerfLine();
      if (pl) grid.insertAdjacentHTML("beforeend", `<div class="perf-line" style="grid-column:1/-1">${pl}</div>`);
      els.monWarn.innerHTML = "";
      for (const w of m.warnings || []) { const d = document.createElement("div"); d.className = "warn-line"; d.innerHTML = icon("alert") + "<span></span>"; d.lastChild.textContent = w; els.monWarn.appendChild(d); }
      const loaded = (m.ollama || []).map((x) => `${x.name}: ${GB(x.size_vram || 0)} ГБ в видеокарте (${x.gpu_percent ?? 100}%)`);
      const mt = m.metrics || {};
      const last = mt.last;
      const lines = [
        m.model ? `Модель: ${m.model}${m.smart_model ? ` · SMART: ${m.smart_model}` : ""} · режим ${(m.mode || "fast").toUpperCase()} · num_ctx ${m.num_ctx}` : "Своя модель не подключена.",
        loaded.length ? `В памяти: ${loaded.join("; ")}` : "В памяти сейчас ни одной модели.",
        last ? `Последний ответ: первый токен через ${fmtMs(last.ttft_ms)}, ${last.tokens_per_s ?? "—"} ток/с, подсказка ${last.prompt_tokens ?? "—"} ток.` : "",
        mt.cloud_last ? `${BRAIN_NAMES[mt.cloud_last.brain] || "ИИ"} (${mt.cloud_last.model}): первые слова через ${fmtMs(mt.cloud_last.ttft_ms)}, весь ответ ${fmtMs(mt.cloud_last.total_ms)}, подсказка ${mt.cloud_last.prompt_tokens ?? "—"} ток.${mt.cloud_last.cached_tokens ? `, из кэша ${mt.cloud_last.cached_tokens}` : ""}` : "",
        mt.avg_tokens_per_s ? `В среднем: ${mt.avg_tokens_per_s} ток/с, первый токен через ${fmtMs(mt.avg_ttft_ms)}` : "",
        (mt.loads || []).length ? `Загрузка модели: ${mt.loads.map((l) => fmtMs(l.load_ms)).join(", ")}` : "",
      ].filter(Boolean);
      els.monModel.innerHTML = "";
      for (const l of lines) { const d = document.createElement("div"); d.textContent = l; els.monModel.appendChild(d); }
      els.monTools.textContent = (mt.tools || []).length
        ? mt.tools.map((t) => `${t.name}: ${t.count}×, ${fmtMs(t.avg_ms)} (макс. ${fmtMs(t.max_ms)})`).join(" · ")
        : "Инструменты ещё не запускались.";
    } catch (e) { els.monGrid.innerHTML = ""; els.monGrid.append(Object.assign(document.createElement("p"), { className: "error", textContent: "Нет данных: " + e.message })); }
    if (els.monitorDialog.open && !document.hidden) monTimer = setTimeout(refreshMonitor, 2500);
  }
  async function loadAdvice() {
    const a = await api("/api/monitor/advice");
    const r = a.recommended || {};
    els.monAdvice.innerHTML = "";
    const why = document.createElement("div"); why.className = "muted small"; why.textContent = r.why || ""; els.monAdvice.appendChild(why);
    const NAMES = { model: "Основная модель", smart_model: "Модель для SMART", num_ctx: "Окно контекста (num_ctx)",
                    keep_alive: "Держать в памяти", num_predict: "Длина ответа (num_predict)", temperature: "Температура" };
    const keys = Object.keys(a.differs || {});
    if (!keys.length) { why.textContent += (why.textContent ? ". " : "") + "Текущие настройки совпадают с советом."; return; }
    for (const k of keys) {
      const row = document.createElement("div"); row.className = "rec-row";
      const t = document.createElement("div");
      t.textContent = `${NAMES[k] || k}: сейчас ${a.current[k] === "" ? "—" : a.current[k]}, совет — ${a.differs[k]}`;
      const b = document.createElement("button"); b.type = "button"; b.className = "btn"; b.textContent = "Применить";
      b.addEventListener("click", async () => {
        b.disabled = true;
        try {
          const r2 = await postJSON("/api/ollama/settings", { [k]: a.differs[k] });
          const p = (r2.providers || []).find((x) => x.id === "ollama");
          if (p) showMode(p);
          toast("Сохранено. Модели не скачиваются: если её нет в Ollama, скачайте в «Настройки ИИ».");
          loadAdvice().catch(() => {});
        } catch (e) { b.disabled = false; toast("Не получилось: " + e.message); }
      });
      row.append(t, b);
      els.monAdvice.appendChild(row);
    }
  }
  async function openMonitor() {
    showDialog(els.monitorDialog);
    stopMonitor();
    await refreshMonitor();
    loadAdvice().catch((e) => { els.monAdvice.textContent = "Советы недоступны: " + e.message; });
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden && els.monitorDialog.open && !monTimer) refreshMonitor(); });

  // ---------- «Стоп» ----------
  async function stopAnswer() {
    stopSpeaking();
    state.pendingFollow = false;
    if (state.busy && state.busyChat) {
      try { await postJSON("/api/chat/stop", { chat_id: state.busyChat }); } catch (e) { toast("Не получилось остановить: " + e.message); }
    }
  }

  function updateBanner(providers) {
    if (providers.some((p) => p.key) || state.miniMode === "minibrain") { els.banner.hidden = true; els.banner.innerHTML = ""; return; }
    els.banner.hidden = false;
    els.banner.innerHTML = `<div class="key-form"><div>Известные команды Джарвис уже выполняет сам. Для вопросов и бесед нужен мозг: ключ Claude,
      Gemini или Grok или своя нейросеть в Ollama — бесплатно, прямо на этом компьютере.</div><div><button class="btn primary" type="button" id="bannerSettings">${icon("ai")} Подключить мозг</button></div></div>`;
    $("bannerSettings").addEventListener("click", () => openSection("ai"));
  }

  // ---------- производительность анимаций ----------
  // auto — «качество» на обычном ПК и «экономия», если ядро рисует процессор (нет WebGL) или ядер мало.
  // Экономия: 20 кадров/с у ядра, без размытия фона и тяжёлых теней (html[data-perf-eff]).
  const perfSelect = $("perfSelect"), perfNote = $("perfNote");
  function applyPerf(mode) {
    mode = ["auto", "quality", "economy"].includes(mode) ? mode : "auto";
    try { localStorage.setItem("altron.perf", mode); } catch {}
    const html = document.documentElement;
    html.dataset.perf = mode;
    let eff = mode, why = "";
    if (mode === "auto") {
      const st = window.PlasmaCore && window.PlasmaCore.stats ? window.PlasmaCore.stats() : null;
      const soft = st && st.renderer === "2d";
      const few = (navigator.hardwareConcurrency || 8) < 4;
      eff = soft || few ? "economy" : "quality";
      why = soft ? " Сейчас — экономия: WebGL недоступен, ядро рисует процессор." : few ? " Сейчас — экономия: у процессора мало ядер." : " Сейчас — полное качество.";
    }
    html.dataset.perfEff = eff;
    if (window.PlasmaCore && window.PlasmaCore.setFps) window.PlasmaCore.setFps(eff === "economy" ? 20 : 30);
    if (perfSelect) perfSelect.value = mode;
    if (perfNote) perfNote.textContent = (eff === "economy"
      ? "Ядро рисуется не чаще 20 кадров в секунду, без размытия фона и тяжёлых теней."
      : "Ядро рисует видеокарта не чаще 30 кадров в секунду и останавливается, когда окно свёрнуто.") + why;
  }
  if (perfSelect) perfSelect.addEventListener("change", () => { applyPerf(perfSelect.value); toast("Режим анимаций сохранён.", "ok"); });

  // ---------- горячие клавиши ----------
  const RAIL_KEYS = { Digit1: "home", Digit2: "chat", Digit3: "history", Digit4: "docs", Digit5: "memory",
                      Digit6: "vision", Digit7: "tools", Digit8: "ai", Digit9: "voice", Digit0: "monitor" };
  const HOTKEYS = [
    ["Разделы", [["Главная · Разговор · История", "Alt+1 · 2 · 3"], ["Документы · Память · Зрение", "Alt+4 · 5 · 6"],
                 ["Инструменты · Модели ИИ · Голос", "Alt+7 · 8 · 9"], ["Монитор системы · JARVIS MiniBrain", "Alt+0 · B"], ["Настройки", "Ctrl+,"]]],
    ["Разговор", [["Строка команды или поле ввода", "Ctrl+K"], ["Новый разговор", "Alt+N"], ["Отправить", "Enter"],
                  ["Новая строка", "Shift+Enter"], ["Остановить ответ и речь", "Esc"]]],
    ["Голос", [["Сказать одну фразу", "Alt+V"], ["Включить или выключить микрофон", "Alt+M"]]],
    ["Окно", [["Закрыть панель раздела", "Esc"], ["Масштаб в окне Джарвиса", "Ctrl+ + / − / 0"], ["Эта подсказка", "F1"]]],
  ];
  function showKeys() {
    const kb = (k) => k.split(/(\s·\s|\s\/\s)/).map((x) => /^\s[·/]\s$/.test(x) ? `<span class="muted">${x.trim()}</span>` : `<kbd>${esc(x)}</kbd>`).join("");
    const html = `<div class="keys">${HOTKEYS.map(([h, rows]) => `<h3>${h}</h3>` +
      rows.map(([t, k]) => `<span>${esc(t)}</span><span>${kb(k)}</span>`).join("")).join("")}</div>`;
    return modal({ title: "Горячие клавиши", html, ok: "Понятно", cancel: "", wide: true, iconName: "keyboard" });
  }
  const typing = (t) => t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
  document.addEventListener("keydown", (e) => {
    if (modalOpen || e.defaultPrevented || e.repeat) return;
    const k = e.code;
    if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
      if (RAIL_KEYS[k]) { e.preventDefault(); openSection(RAIL_KEYS[k]); return; }
      if (k === "KeyB") { e.preventDefault(); openSection("minibrain"); return; }
      if (k === "KeyN") { e.preventDefault(); els.newChat.click(); return; }
      if (k === "KeyM") { e.preventDefault(); if (!els.micToggle.disabled) els.micToggle.click(); return; }
      if (k === "KeyV") { e.preventDefault(); if (!els.pushToTalk.disabled) els.pushToTalk.click(); return; }
    }
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey) {
      if (k === "KeyK") {
        e.preventDefault();
        closeDialogs();
        const f = state.view === "home" ? $("quickInput") : els.input;
        if (f) { f.focus(); f.select && f.select(); }
        return;
      }
      if (k === "Comma") { e.preventDefault(); openSection("app"); return; }
    }
    if (e.key === "F1" || (e.key === "?" && !typing(e.target))) { e.preventDefault(); showKeys(); }
  });
  $("helpBtn").addEventListener("click", showKeys);

  // ---------- запуск ----------
  async function init() {
    try {
      const st = await api("/api/status");
      applyStatus(st);
      if (st.voice) state.voice = { ...state.voice, ...st.voice };
      if (st.voice_local) state.localVoice = st.voice_local;
      if (st.voice_engines) { state.engines = { ...state.engines, ...st.voice_engines }; pickVoice(); }
      applyVoiceMode();
      updateBanner(st.providers || []);
      showMode((st.providers || []).find((p) => p.id === "ollama"));
      if (st.ollama) onOllamaState({ ...st.ollama, state: st.ollama.state === "ready" ? "idle" : st.ollama.state });
    } catch {}
    els.speakToggle.setAttribute("aria-pressed", String(state.speakOn));
    if (localStorage.getItem("altron.side") === "hidden") document.documentElement.classList.add("side-collapsed");
    // В своём окне без распознавания речи кнопки микрофона не гасим: они предложат голосовой режим в браузере.
    if (!SR && !state.desktop && !usesLocalStt() && !canLocalStt()) { els.micToggle.disabled = true; els.pushToTalk.disabled = true; els.micToggle.title = "Распознавание речи недоступно в этом браузере"; }
    try { await openChat(state.chatId); } catch {}
    showView(state.view);
    listenEvents();
    refreshOrb();
    applyPerf(localStorage.getItem("altron.perf"));
    // «Авто» уточняется, когда ядра уже нарисовались и знают, есть ли WebGL.
    setTimeout(() => { if ((localStorage.getItem("altron.perf") || "auto") === "auto") applyPerf("auto"); }, 2500);
    setInterval(() => { refreshOrb(); checkDialogIdle(); }, 1000);
    emit("ready", {});
    document.body.dataset.ready = "1";  // проверка запуска Jarvis.exe ждёт эту отметку
  }

  function waitAnswer() {
    if (state.busy) toast("Джарвис ещё отвечает. Дождитесь ответа или нажмите «Стоп».");
    return state.busy;
  }
  els.composer.addEventListener("submit", (e) => {
    e.preventDefault();
    if (waitAnswer()) return;   // набранное остаётся в поле
    const t = els.input.value; els.input.value = ""; autosize(); send(t);
  });
  els.input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); els.composer.requestSubmit(); } });
  const autosize = () => { els.input.style.height = "auto"; els.input.style.height = Math.min(els.input.scrollHeight, 200) + "px"; };
  els.input.addEventListener("input", autosize);
  els.newChat.addEventListener("click", () => { openChat(null); showView("chat"); els.sidebar.classList.remove("open"); els.input.focus(); });
  els.micToggle.addEventListener("click", () => setMic(!state.micOn));
  els.pushToTalk.addEventListener("click", pushToTalk);
  function setSpeak(on) {
    state.speakOn = on;
    localStorage.setItem("altron.speak", state.speakOn ? "on" : "off");
    els.speakToggle.setAttribute("aria-pressed", String(state.speakOn));
    els.speakToggleBox.checked = state.speakOn;
    if (!state.speakOn) stopSpeaking();
  }
  els.speakToggle.addEventListener("click", () => setSpeak(!state.speakOn));
  els.speakToggleBox.addEventListener("change", () => setSpeak(els.speakToggleBox.checked));
  $("zoomOut").addEventListener("click", () => stepZoom(-1));
  $("zoomIn").addEventListener("click", () => stepZoom(1));
  $("zoomReset").addEventListener("click", () => stepZoom(0));
  els.stopBtn.addEventListener("click", stopAnswer);
  els.vdStop.addEventListener("click", stopMicNow);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.defaultPrevented && (state.busy || state.speaking) && !DIALOGS().some((d) => d.open)) { e.preventDefault(); stopAnswer(); }
  });
  for (const b of document.querySelectorAll(".rail-btn")) b.addEventListener("click", () => openSection(b.dataset.section));
  els.orb.addEventListener("click", stopSpeaking);
  // Лаборатория ядра: в браузере — в новой вкладке, в своём окне — на месте (там есть «← Джарвис»).
  $("openLab").addEventListener("click", (e) => {
    if (state.desktop) return;
    e.preventDefault();
    window.open("/lab", "_blank", "noopener");
  });
  els.toggleSide.addEventListener("click", () => els.sidebar.classList.toggle("open"));
  els.modeToggle.addEventListener("click", () => {
    setMode(MODES[modeOf(state.ollama)].next).catch((e) => toast("Не получилось: " + e.message));
  });
  els.quitApp.addEventListener("click", async () => {
    if (!(await ask("Выключить Джарвиса? Напоминания и Telegram-бот перестанут работать до следующего запуска."))) return;
    try { await postJSON("/api/app/quit", {}); toast("Выключаюсь…"); } catch (e) { toast("Не получилось: " + e.message); }
  });
  els.winctlToggle.addEventListener("change", async () => {
    try { await postJSON("/api/window-control", { enabled: els.winctlToggle.checked });
      toast(els.winctlToggle.checked ? "Джарвис может управлять окнами." : "Управление окнами выключено."); }
    catch (e) { toast("Не получилось: " + e.message); }
  });
  els.closeToTray.addEventListener("change", () => saveWindowSettings({ close_to_tray: els.closeToTray.checked }));
  els.widgetBox.addEventListener("change", () => saveWindowSettings({ widget: els.widgetBox.checked }));
  els.widgetSize.addEventListener("change", () => saveWindowSettings({ widget_size: els.widgetSize.value }));
  els.autostartBox.addEventListener("change", () => saveWindowSettings({ autostart: els.autostartBox.checked }));
  els.hotkeySave.addEventListener("click", () => saveWindowSettings({ hotkey: els.hotkeyInput.value }));
  els.brainSelect.addEventListener("change", async () => {
    try {
      await api("/api/settings", { method: "POST", body: JSON.stringify({ brain: els.brainSelect.value }) });
      toast(els.brainSelect.value === "auto" ? "Отвечает первый, кто подключён." : `Теперь отвечает ${BRAIN_NAMES[els.brainSelect.value]}.`);
      if (els.brainSelect.value === "ollama" && !(await api("/api/status")).providers.find((p) => p.id === "ollama").key) {
        toast("Ollama ещё не подключена: выбери модель в карточке Ollama ниже.");
      }
    } catch (e) { toast("Не получилось: " + e.message); }
  });
  els.speedSelect.addEventListener("change", async () => {
    try {
      const r = await api("/api/settings", { method: "POST", body: JSON.stringify({ speed: els.speedSelect.value }) });
      applyProviders(r.providers);
      toast({ auto: "Claude сам решает, когда отвечать быстро, а когда подумать.", fast: "Claude отвечает быстро.", normal: "Claude отвечает как обычно.", smart: "Claude думает вдумчивее." }[r.speed]);
    } catch (e) { toast("Не получилось: " + e.message); }
  });
  for (const h of document.querySelectorAll(".hint")) h.addEventListener("click", () => { if (!waitAnswer()) send(h.textContent); });

  // ---------- для разделов из features.js ----------
  // Главная панель, документы, память и зрение живут в features.js и пользуются этим же окном:
  // запросами к серверу, отправкой в разговор, голосом, ядром, панелями и подтверждениями.
  window.Jarvis = {
    api, postJSON, toast, esc, markdown, fmtTime, GB, meter, fillList,
    send, waitAnswer, say, stopSpeaking, pushToTalk, setMic, stopAnswer,
    openChat, loadChats, showView, showDialog, openSection, watchDialog, markSection,
    sections: SECTIONS, confirmKinds, on, emit, state, core, els, ask, askText, modal, icon, copyText, setTask,
    liveMeter, sparkSvg, pushHist, applyPerf,
    voiceMode, BRAIN_NAMES,
  };

  init();
})();
