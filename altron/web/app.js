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
    stopBtn: $("stopBtn"), brainChip: $("brainChip"), ollamaChip: $("ollamaChip"), linkChip: $("linkChip"),
    voiceDialog: $("voiceDialog"), toolsDialog: $("toolsDialog"), monitorDialog: $("monitorDialog"),
    appDialog: $("appDialog"), aboutDialog: $("aboutDialog"), toolList: $("toolList"), toolStats: $("toolStats"),
    monGrid: $("monGrid"), monWarn: $("monWarn"), monModel: $("monModel"), monTools: $("monTools"), monAdvice: $("monAdvice"),
    speakToggleBox: $("speakToggleBox"), zoomValue: $("zoomValue"), appNoWindow: $("appNoWindow"),
    aboutList: $("aboutList"), aboutName: $("aboutName"), aboutVersion: $("aboutVersion"), emptyName: $("emptyName"),
  };
  const BRAIN_NAMES = { claude: "Claude", gemini: "Gemini", grok: "Grok", ollama: "Ollama" };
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
    // Голос на этом компьютере: движки распознавания и озвучки (⚙️ «Голос»)
    engines: { stt_engine: "browser", tts_engine: "browser", piper_voice: "", browser_voice: "", rate: 1, pitch: 1, volume: 1,
               stream_sentences: true, vad_silence_ms: 900, vad_threshold: 0.015 },
    // Своё окно Джарвиса (pywebview) — не браузер: ссылки, масштаб и голос там работают чуть иначе.
    desktop: !!window.pywebview,
    modelLoading: "",
    ollama: null,
    // Что сейчас делает ядро, пока идёт ответ: processing — отправка и подготовка, thinking — модель думает
    // и пишет, executing — выполняет команду (инструмент). errorUntil — сколько ещё показывать ошибку.
    phase: "processing",
    errorUntil: 0,
    transcribing: false,
    activeBrain: null,
    brainName: "",
  };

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
        out.push(`<pre><code>${esc(code.join("\n"))}</code></pre>`);
        continue;
      }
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

  // ---------- сообщения ----------
  function fmtTime(ts) {
    if (!ts) return "";
    const d = new Date(ts);
    return isNaN(d) ? "" : d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  }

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
    meta.textContent = [fmtTime(opts.ts), opts.channel === "voice" ? "🎙" : opts.channel === "telegram" ? "✈️" : "",
      BRAIN_NAMES[opts.brain] ? "· " + BRAIN_NAMES[opts.brain] : ""].filter(Boolean).join(" ");
    if (role === "assistant") wrap.appendChild(tools);
    wrap.appendChild(bubble);
    if (opts.error) wrap.appendChild(errorBox(opts.error));
    wrap.appendChild(meta);
    els.messages.appendChild(wrap);
    scrollDown();
    return { wrap, bubble, tools, meta };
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
    const idle = state.modelLoading ? "загружаю модель…" : state.micOn ? "жду слова «Джарвис»" : "готов";
    els.stateText.textContent = s === "idle" ? idle : STATE_TEXT[s] || s;
    els.stopBtn.hidden = !(state.busy || state.speaking);
  }

  function refreshOrb() {
    if (state.speaking) setOrb("speaking");
    else if (state.busy) setOrb(state.phase);
    else if (state.transcribing) setOrb("processing");
    else if (Date.now() < state.errorUntil) setOrb("error");
    else if (Date.now() < state.followUntil || ptt || (local.once && local.stream)) setOrb("listening");
    else setOrb("idle");
  }
  function showError() { state.errorUntil = Date.now() + 4000; refreshOrb(); }

  // ---------- разговоры ----------
  async function loadChats() {
    let chats = [];
    try { chats = await api("/api/chats"); } catch { return; }
    els.chatList.innerHTML = "";
    for (const c of chats) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "chat-item" + (c.id === state.chatId ? " active" : "");
      b.innerHTML = `<span class="t"></span><button class="del" type="button" title="Удалить" aria-label="Удалить">✕</button>`;
      b.querySelector(".t").textContent = c.title || "Без названия";
      b.addEventListener("click", (e) => {
        if (e.target.classList.contains("del")) return deleteChat(c.id);
        openChat(c.id);
        els.sidebar.classList.remove("open");
      });
      els.chatList.appendChild(b);
    }
  }

  async function openChat(id) {
    clearMessages();
    state.chatId = id;
    if (!id) { localStorage.removeItem("altron.chat"); loadChats(); return; }
    try {
      const chat = await api(`/api/chats/${encodeURIComponent(id)}`);
      localStorage.setItem("altron.chat", id);
      for (const m of chat.messages) addMessage(m.role, m.text, m);
    } catch {
      state.chatId = null;
      localStorage.removeItem("altron.chat");
    }
    loadChats();
  }

  async function deleteChat(id) {
    if (!confirm("Удалить этот разговор?")) return;
    await api(`/api/chats/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (id === state.chatId) openChat(null); else loadChats();
  }

  // ---------- отправка и потоковый ответ ----------
  async function send(text, viaVoice = false) {
    text = text.trim();
    if (!text || state.busy) return;
    state.busy = true;
    state.phase = "processing";
    els.send.disabled = true;
    refreshOrb();
    addMessage("user", text, { ts: new Date().toISOString(), channel: viaVoice ? "voice" : "web" });
    const ans = addMessage("assistant", "");
    ans.bubble.classList.add("cursor");
    let full = "";
    let brain = "";
    let liveChip = null;
    const speaker = viaVoice && state.speakOn ? new SentenceSpeaker(state.engines.stream_sentences !== false) : null;

    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, chat_id: state.chatId, voice: viaVoice }),
      });
      if (!res.ok || !res.body) throw new Error(`сервер ответил ${res.status}`);
      await readSSE(res, (ev) => {
          if (ev.type === "chat") {
            if (state.chatId !== ev.id) { state.chatId = ev.id; localStorage.setItem("altron.chat", ev.id); }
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
            ans.tools.appendChild(liveChip);
            if (!action) liveChip = null;
            state.phase = action ? "executing" : "thinking"; refreshOrb();
            core.kick(0.35);
            scrollDown();
          } else if (ev.type === "done") {
            brain = ev.brain || "";
            if (brain) setBrainChip(brain);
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
      ans.meta.textContent = [fmtTime(new Date().toISOString()), BRAIN_NAMES[brain] ? "· " + BRAIN_NAMES[brain] : ""].filter(Boolean).join(" ");
      if (speaker) speaker.end();
      state.busy = false;
      els.send.disabled = false;
      if (viaVoice) {
        // Можно продолжить без имени — но только когда Джарвис договорит.
        if (state.speaking || piper.playing || piper.queue.length ||
            ("speechSynthesis" in window && (speechSynthesis.speaking || speechSynthesis.pending))) state.pendingFollow = true;
        else openFollowUp();
      }
      refreshOrb();
      loadChats();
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

  // Начало и конец речи — общие для озвучки браузера и Piper: пока Джарвис говорит, микрофон
  // на паузе, чтобы он не слушал сам себя.
  function speechStarted() { state.speaking = true; pauseListening(); refreshOrb(); }
  function speechMaybeEnded() {
    const browserBusy = "speechSynthesis" in window && (speechSynthesis.speaking || speechSynthesis.pending);
    if (browserBusy || piper.playing || piper.queue.length) return;
    state.speaking = false;
    if (state.pendingFollow) { state.pendingFollow = false; openFollowUp(); }
    resumeListening();
    refreshOrb();
  }

  function sayBrowser(clean) {
    if (!("speechSynthesis" in window)) return;
    const u = new SpeechSynthesisUtterance(clean);
    u.lang = state.voice.lang || "ru-RU";
    if (ruVoice) u.voice = ruVoice;
    u.rate = 1.05 * (state.engines.rate || 1);
    u.pitch = state.engines.pitch || 1;
    u.volume = state.engines.volume ?? 1;
    u.onboundary = () => core.kick(0.4);       // каждое слово — вспышка ядра
    u.onstart = speechStarted;
    u.onend = u.onerror = speechMaybeEnded;
    speechSynthesis.speak(u);
  }

  // Piper: фразы озвучиваются на этом компьютере по очереди; следующая готовится, пока играет текущая.
  const piper = { queue: [], playing: null, warned: false, gen: 0 };
  function sayPiper(clean) {
    const gen = piper.gen;
    const job = { text: clean, audio: fetch("/api/voice/speak", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: clean }),
    }).then(async (r) => { if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status); return r.blob(); }) };
    piper.queue.push(job);
    if (!piper.playing && piper.queue.length === 1) playPiper(gen);
  }
  async function playPiper(gen) {
    const job = piper.queue[0];
    if (!job || gen !== piper.gen) return;
    speechStarted();
    let blob = null;
    try { blob = await job.audio; } catch (e) {
      if (!piper.warned) { piper.warned = true; toast("Piper не озвучил (" + e.message + ") — говорю голосом браузера."); }
    }
    if (gen !== piper.gen) return;
    piper.queue.shift();
    if (!blob) { sayBrowser(job.text); if (piper.queue.length) playPiper(gen); else speechMaybeEnded(); return; }
    const url = URL.createObjectURL(blob);
    const audio = new Audio(url);
    audio.volume = state.engines.volume ?? 1;
    // Высота голоса: сервер растянул фразу в pitch раз, здесь она играет в pitch раз быстрее без
    // сохранения высоты — длительность та же, голос ниже или выше.
    const pitch = state.engines.pitch || 1;
    if (pitch !== 1) { audio.preservesPitch = false; audio.webkitPreservesPitch = false; audio.playbackRate = pitch; }
    piper.playing = audio;
    const kick = setInterval(() => core.kick(0.25), 250);
    const next = () => {
      clearInterval(kick); URL.revokeObjectURL(url);
      if (piper.playing === audio) piper.playing = null;
      if (gen !== piper.gen) return;
      if (piper.queue.length) playPiper(gen); else speechMaybeEnded();
    };
    audio.onended = audio.onerror = next;
    audio.play().catch(next);
  }

  function say(text) {
    if (!state.speakOn) return;
    const clean = speakable(text);
    if (!clean) return;
    if (state.engines.tts_engine === "piper" && state.engines.piper_voice) sayPiper(clean);
    else sayBrowser(clean);
  }

  function openFollowUp() { state.followUntil = Date.now() + state.voice.follow_up_seconds * 1000; }

  function stopSpeaking() {
    if ("speechSynthesis" in window) speechSynthesis.cancel();
    piper.gen += 1; piper.queue = [];
    if (piper.playing) { try { piper.playing.pause(); } catch {} piper.playing = null; }
    state.speaking = false;
    resumeListening();
    refreshOrb();
  }

  // Говорит ответ по предложениям, пока он ещё печатается.
  class SentenceSpeaker {
    constructor(stream = true) { this.buf = ""; this.inCode = false; this.stream = stream; }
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
        say(sentence);
      }
    }
    end() { if (!this.inCode && this.buf.trim()) say(this.buf); this.buf = ""; }
  }

  // ---------- распознавание речи ----------
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  let rec = null;
  let recPaused = false;
  let ptt = null;

  const norm = (s) => s.toLowerCase().replace(/ё/g, "е").replace(/[.,!?;:«»"“”—–-]+/g, " ").replace(/\s+/g, " ").trim();
  const STOP_WORDS = new Set(["стоп", "хватит", "замолчи", "тихо", "stop"]);

  // Сколько первых слов занимает обращение («Джарвис», «Эй, Джарвис»); -1 — обращения нет.
  function wakeWords(text) {
    const t = norm(text);
    for (const w of state.voice.wake_words.map(norm)) {
      for (const prefix of ["", "эй ", "окей ", "ok ", "hey "]) {
        const key = prefix + w;
        if (t === key || t.startsWith(key + " ")) return key.split(" ").length;
      }
    }
    return -1;
  }

  function dropWords(original, n) {
    const toks = original.trim().split(/\s+/);
    let i = 0;
    for (let dropped = 0; i < toks.length && dropped < n; i++) {
      const w = norm(toks[i]);
      if (w) dropped += w.split(" ").length;               // «Эй-Джарвис» — это два слова
    }
    return toks.slice(i).join(" ").replace(/^[,.!?;:—–-]+\s*/, "").trim();
  }

  function onHeard(text) {
    const t = norm(text);
    if (!t) return;
    if (STOP_WORDS.has(t)) { stopSpeaking(); state.followUntil = 0; refreshOrb(); return; }
    const n = wakeWords(text);
    if (n >= 0) {
      const request = dropWords(text, n);
      if (!request) {                                   // позвали по имени — ждём просьбу
        openFollowUp();
        say("Слушаю.");
        refreshOrb();
        return;
      }
      state.followUntil = 0;
      send(request, true);
    } else if (Date.now() < state.followUntil) {        // продолжение разговора без имени
      state.followUntil = 0;
      send(text.trim(), true);
    }
  }

  // В своём окне (WebView2) браузерное распознавание речи Microsoft не поддерживает — тогда
  // предлагаем тот же Джарвис в Edge или Chrome: память, разговоры и настройки там общие.
  function voiceFallback(reason) {
    if (!state.desktop) return false;
    els.voiceBanner.innerHTML = "";
    const text = document.createElement("div");
    text.textContent = `🎙 ${reason} Говорить голосом можно в браузере Edge или Chrome — там тот же Джарвис, с той же памятью и разговорами. ` +
      "Или включите распознавание на этом компьютере (Whisper или sherpa-onnx) в ⚙️ «Голос» — оно работает и в окне.";
    const row = document.createElement("div");
    row.className = "key-row";
    const open = document.createElement("button");
    open.type = "button"; open.className = "btn primary"; open.textContent = "Открыть голосовой режим в браузере";
    open.addEventListener("click", () => { const a = desktopApi(); if (a) a.open_in_browser(); els.voiceBanner.hidden = true; });
    const close = document.createElement("button");
    close.type = "button"; close.className = "btn ghost"; close.textContent = "Закрыть";
    close.addEventListener("click", () => { els.voiceBanner.hidden = true; });
    row.append(open, close);
    els.voiceBanner.append(text, row);
    els.voiceBanner.hidden = false;
    return true;
  }

  // ---------- распознавание на этом компьютере (Whisper, sherpa-onnx) ----------
  // Микрофон пишется здесь же, конец фразы — по тишине; запись уходит только во внутренний сервер
  // Джарвиса (/api/voice/transcribe) и нигде не сохраняется. Пока Джарвис говорит, запись на паузе.
  const local = { stream: null, ctx: null, src: null, node: null, chunks: [], pre: [], talking: false,
                  silence: 0, voiced: 0, total: 0, paused: false, once: false, sending: false };
  const usesLocalStt = () => state.engines.stt_engine && state.engines.stt_engine !== "browser";

  async function startLocalListening(once = false) {
    if (local.stream) { local.once = local.once && once; return true; }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { toast("Это окно не даёт доступ к микрофону."); return false; }
    try {
      local.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
    } catch (e) {
      toast("Нет доступа к микрофону: " + (e.message || e.name) + ". Разрешите его, когда окно спросит.");
      return false;
    }
    local.once = once;
    local.ctx = new (window.AudioContext || window.webkitAudioContext)();
    local.src = local.ctx.createMediaStreamSource(local.stream);
    local.node = local.ctx.createScriptProcessor(4096, 1, 1);
    local.node.onaudioprocess = (e) => onLocalAudio(e.inputBuffer.getChannelData(0));
    local.src.connect(local.node);
    local.node.connect(local.ctx.destination);   // без этого обработчик не вызывается; на выходе тишина
    return true;
  }

  function onLocalAudio(data) {
    if (local.paused || state.speaking || local.sending) return;
    const ms = data.length / local.ctx.sampleRate * 1000;
    let sum = 0;
    for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
    const loud = Math.sqrt(sum / data.length) > (state.engines.vad_threshold || 0.015);
    const copy = new Float32Array(data);
    if (!local.talking) {
      local.pre.push(copy);                      // чуть звука до начала речи, чтобы не съесть первый слог
      if (local.pre.length > 2) local.pre.shift();
      if (!loud) return;
      local.talking = true; local.chunks = local.pre.slice(); local.pre = [];
      local.silence = 0; local.voiced = 0; local.total = 0;
    }
    local.chunks.push(copy);
    local.total += ms;
    if (loud) { local.voiced += ms; local.silence = 0; core.kick(0.15); els.interim.textContent = "🎙 …"; }
    else local.silence += ms;
    if (local.silence >= (state.engines.vad_silence_ms || 900) || local.total > 55000) finishPhrase();
  }

  async function finishPhrase() {
    const chunks = local.chunks, rate = local.ctx.sampleRate, voiced = local.voiced;
    local.talking = false; local.chunks = [];
    if (voiced < 250) { els.interim.textContent = ""; return; }   // щелчок или шум — не фраза
    local.sending = true;
    state.transcribing = true; refreshOrb();
    els.interim.textContent = "🎙 распознаю…";
    try {
      const res = await fetch("/api/voice/transcribe", { method: "POST", headers: { "Content-Type": "audio/wav" }, body: encodeWav(chunks, rate) });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `ошибка ${res.status}`);
      els.interim.textContent = "";
      if (local.once) { stopLocalListening(); els.pushToTalk.classList.remove("recording"); if (data.text) send(data.text, true); }
      else if (data.text) onHeard(data.text);
    } catch (e) {
      els.interim.textContent = "";
      toast("Не распознал: " + e.message);
      if (res409(e)) { setMic(false); stopLocalListening(); }
    } finally { local.sending = false; state.transcribing = false; refreshOrb(); }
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
    Object.assign(local, { stream: null, ctx: null, src: null, node: null, chunks: [], pre: [], talking: false, paused: false, once: false });
  }

  const NO_SR = "Этот браузер не умеет распознавать речь. Откройте Джарвиса в Chrome, Edge или Safari.";
  const SR_BROKEN = ["network", "service-not-allowed", "not-allowed", "language-not-supported", "audio-capture"];

  function startListening() {
    if (usesLocalStt()) {
      startLocalListening().then((ok) => { if (!ok && state.micOn) setMic(false); });
      return true;
    }
    if (!SR) { if (!voiceFallback("В этом окне нет распознавания речи.")) toast(NO_SR); return false; }
    rec = new SR();
    rec.lang = state.voice.lang || "ru-RU";
    rec.continuous = true;
    rec.interimResults = true;
    rec.onresult = (e) => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) { els.interim.textContent = ""; onHeard(r[0].transcript); }
        else interim += r[0].transcript;
      }
      if (interim) { els.interim.textContent = "🎙 " + interim; core.kick(0.15); }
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
      }
    };
    rec.onend = () => { if (state.micOn && !recPaused) setTimeout(() => { try { rec && rec.start(); } catch {} }, 300); };
    try { rec.start(); } catch {}
    if (state.desktop) {
      // Молчит и не сообщает об ошибке — значит, распознавание в окне не заработало.
      setTimeout(() => { if (state.micOn && !heardAudio && !recPaused) { voiceFallback("Микрофон в окне не включился."); setMic(false); } }, 6000);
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
    els.micToggle.querySelector(".mic-label").textContent = on ? " Микрофон вкл" : " Микрофон выкл";
    els.micToggle.setAttribute("aria-label", on ? "Микрофон включён" : "Микрофон выключен");
  }

  function reportMic() {
    // Значок в трее показывает, что микрофон слушает: скрытно он не включается.
    if (state.desktop) postJSON("/api/app/mic", { on: !!state.micOn }).catch(() => {});
  }

  function setMic(on) {
    state.micOn = on;
    els.micToggle.setAttribute("aria-pressed", String(on));
    setMicLabel(on);
    if (on) {
      if (!startListening()) { state.micOn = false; els.micToggle.setAttribute("aria-pressed", "false"); setMicLabel(false); }
      askNotifications();
    } else {
      if (rec) { const r = rec; rec = null; recPaused = false; try { r.abort(); } catch {} }
      if (local.stream && !local.once) stopLocalListening();
      els.interim.textContent = "";
    }
    reportMic();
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
    ptt.lang = state.voice.lang || "ru-RU";
    ptt.interimResults = true;
    els.pushToTalk.classList.add("recording");
    setOrb("listening");
    ptt.onresult = (e) => {
      const r = e.results[e.results.length - 1];
      if (r.isFinal) { els.interim.textContent = ""; send(r[0].transcript, true); }
      else { els.interim.textContent = "🎙 " + r[0].transcript; core.kick(0.15); }
    };
    ptt.onerror = (e) => { if (state.desktop && SR_BROKEN.includes(e.error)) voiceFallback("Распознавание речи в окне не работает или нет доступа к микрофону."); };
    ptt.onend = () => { ptt = null; els.pushToTalk.classList.remove("recording"); els.interim.textContent = ""; resumeListening(); refreshOrb(); };
    try { ptt.start(); } catch { ptt = null; }
  }

  // ---------- напоминания и уведомления ----------
  function toast(text) {
    const t = document.createElement("div");
    t.className = "toast";
    t.textContent = text;
    els.toasts.appendChild(t);
    setTimeout(() => t.remove(), 12000);
    t.addEventListener("click", () => t.remove());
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
      if (wasOffline) { wasOffline = false; api("/api/status").then((st) => { updateBanner(st.providers || []); applyStatus(st); }).catch(() => {}); }
    };
    es.onmessage = (m) => {
      let ev;
      try { ev = JSON.parse(m.data); } catch { return; }
      if (ev.type === "ollama") { onOllamaState(ev); return; }
      if (ev.type === "ui") { onTrayAction(ev.action); return; }
      if (ev.type === "confirm") { showConfirm(ev); return; }
      if (ev.type === "confirm_done") { const c = document.getElementById("confirm-" + ev.id); if (c) c.remove(); return; }
      if (ev.type !== "reminder") return;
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
  // Джарвис ждёт ответа человека; модель сама себе разрешить не может.
  function showConfirm(ev) {
    if (document.getElementById("confirm-" + ev.id)) return;
    const box = document.createElement("div");
    box.className = "confirm"; box.id = "confirm-" + ev.id; box.setAttribute("role", "alertdialog");
    const text = document.createElement("div"); text.className = "confirm-text"; text.textContent = "⚠️ " + ev.text;
    const left = document.createElement("div"); left.className = "muted small";
    const row = document.createElement("div"); row.className = "key-row";
    const answer = async (ok) => {
      box.remove();
      try { await postJSON("/api/confirm", { id: ev.id, ok }); } catch (e) { toast("Не дошло: " + e.message); }
    };
    const yes = document.createElement("button"); yes.type = "button"; yes.className = "btn primary"; yes.textContent = "Разрешить";
    const no = document.createElement("button"); no.type = "button"; no.className = "btn ghost"; no.textContent = "Отказать";
    yes.addEventListener("click", () => answer(true));
    no.addEventListener("click", () => answer(false));
    row.append(yes, no);
    box.append(text, left, row);
    els.confirms.append(box);
    let rest = ev.timeout || 90;
    const tick = () => { left.textContent = `Без ответа через ${rest} с — не выполню.`; if (rest-- <= 0 || !box.isConnected) { clearInterval(timer); box.remove(); } };
    const timer = setInterval(tick, 1000); tick();
    no.focus();
    say("Нужно ваше разрешение.");
  }

  // ---------- окно и трей ----------
  async function loadWindowSettings(app) {
    els.windowBox.hidden = !(app && app.window);
    if (els.windowBox.hidden) return;
    const st = await api("/api/app/settings");
    renderWindowSettings(st);
  }

  function renderWindowSettings(st) {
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

  // ---------- ⚙️ Поиск в интернете ----------
  function renderSearch(info) {
    const box = els.searchBox;
    box.innerHTML = "";
    for (const sv of info.services) {
      const form = document.createElement("form");
      form.className = "provider";
      const head = document.createElement("div"); head.className = "provider-head";
      const b = document.createElement("b"); b.textContent = sv.name;
      const st = document.createElement("span"); st.className = "status";
      st.textContent = sv.key ? (info.service === sv.id ? "✅ подключён" : "ключ есть") : "нет ключа";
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

  // ---------- ⚙️ Голос ----------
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
    const note = (text, cls = "muted small") => { const p = document.createElement("p"); p.className = cls; p.textContent = text; box.append(p); return p; };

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
      if (info.whisper_advice.warning) note("⚠️ " + info.whisper_advice.warning, "warn small");
      if (!av.whisper.downloaded.includes(s.whisper_model)) {
        const b = document.createElement("button"); b.type = "button"; b.className = "btn";
        b.textContent = `⬇ Скачать модель ${s.whisper_model} (${WHISPER_MB[s.whisper_model]} МБ)`;
        b.addEventListener("click", async () => {
          if (!confirm(`Скачать модель Whisper «${s.whisper_model}» (≈${WHISPER_MB[s.whisper_model]} МБ) с huggingface.co?`)) return;
          b.disabled = true; b.textContent = "Скачиваю… (может занять несколько минут)";
          try { await postJSON("/api/voice/whisper/download", { model: s.whisper_model }); toast("Модель скачана."); loadVoice(); }
          catch (e) { toast("Не скачалась: " + e.message); b.disabled = false; b.textContent = "⬇ Повторить скачивание"; }
        });
        box.append(b);
      }
    }
    if (s.stt_engine === "sherpa") {
      const models = av.sherpa.models;
      row("Модель sherpa-onnx", select("sherpa_model", [["", models.length ? "— выберите —" : "— нет моделей —"], ...models.map((m) => [m, m])], s.sherpa_model));
      note(`Модели sherpa-onnx (папка с encoder, decoder, joiner и tokens.txt) положите в ${av.sherpa.folder}.`);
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
          b.textContent = `⬇ ${c.about} (${c.mb} МБ)`;
          b.addEventListener("click", async () => {
            if (!confirm(`Скачать голос Piper «${c.about}» (≈${c.mb} МБ) с huggingface.co?`)) return;
            b.disabled = true; b.textContent = "Скачиваю…";
            try {
              await postJSON("/api/voice/piper/download", { voice: c.name });
              if (!s.piper_voice) await postJSON("/api/voice/settings", { piper_voice: c.name + ".onnx" });
              toast("Голос скачан."); loadVoice();
            } catch (e) { toast("Не скачался: " + e.message); b.disabled = false; b.textContent = `⬇ Повторить: ${c.about}`; }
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
    const range = (name, min, max, step, value) => {
      const el = document.createElement("input"); el.type = "range"; el.min = min; el.max = max; el.step = step; el.value = value; el.dataset.name = name; return el;
    };
    row("Скорость речи", range("rate", 0.5, 2, 0.05, s.rate), `${s.rate}×`);
    row("Высота голоса", range("pitch", 0.5, 1.5, 0.05, s.pitch ?? 1),
        `${s.pitch ?? 1}× — меньше 1 ниже и глуше, больше 1 выше`);
    row("Громкость", range("volume", 0, 1, 0.05, s.volume), `${Math.round(s.volume * 100)}%`);
    if (s.stt_engine !== "browser") row("Пауза — конец фразы, мс", range("vad_silence_ms", 300, 3000, 100, s.vad_silence_ms), `${s.vad_silence_ms} мс`);
    const stream = document.createElement("input"); stream.type = "checkbox"; stream.checked = s.stream_sentences; stream.dataset.name = "stream_sentences";
    row("Говорить по предложениям, пока ответ печатается", stream);

    // Английские слова в русской речи: распознавание пишет «клод код» — словарь превращает в «Claude Code».
    const fixes = document.createElement("textarea"); fixes.dataset.name = "fixes"; fixes.rows = 6; fixes.value = s.fixes || "";
    fixes.className = "voice-text"; fixes.spellcheck = false;
    row("Словарь: что слышится = что имелось в виду", fixes,
        "По строке на замену, например «дискорд = Discord». Работает для всего, что сказано голосом.");
    if (s.stt_engine === "whisper") {
      const hot = document.createElement("input"); hot.type = "text"; hot.dataset.name = "hotwords"; hot.value = s.hotwords || "";
      hot.placeholder = "Claude Code, Discord, Python"; hot.className = "voice-text";
      row("Подсказать Whisper слова", hot, "Через запятую: имена, названия, термины — Whisper будет писать их правильно.");
    }

    const test = document.createElement("button"); test.type = "button"; test.className = "btn"; test.textContent = "🔊 Проверить голос";
    test.addEventListener("click", () => { const was = state.speakOn; state.speakOn = true; say("Привет! Я Джарвис. Так звучит мой голос."); state.speakOn = was; });
    box.append(test);
    note("🔒 " + info.privacy);

    for (const el of box.querySelectorAll("[data-name]")) {
      el.addEventListener("change", async () => {
        const value = el.type === "checkbox" ? el.checked : el.value;
        try { await postJSON("/api/voice/settings", { [el.dataset.name]: value }); await loadVoice(); pickVoice(); }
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
  function applyStatus(st) {
    state.providers = st.providers || [];
    setBrainChip(st.active || null);
    const name = st.name || "Джарвис";
    els.assistantName.textContent = name;
    if (els.emptyName) els.emptyName.textContent = name;
    if (st.ollama) setOllamaChip(st.ollama.state, st.ollama.message);
  }

  // ---------- режим своей модели: FAST / SMART ----------
  function showMode(p) {
    state.ollama = p || null;
    const on = !!(p && p.key && p.first);
    els.modeToggle.hidden = !on;
    if (!on) return;
    const smart = (p.settings && p.settings.mode) === "smart";
    const sm = p.settings && p.settings.smart_model;
    els.modeToggle.textContent = smart ? "🧠 SMART" : "⚡ FAST";
    els.modeToggle.setAttribute("aria-pressed", String(smart));
    els.modeToggle.title = smart
      ? `SMART: модель размышляет перед ответом${sm ? ` (${sm})` : ""} — вдумчивее, но медленнее. Нажми — FAST.`
      : "FAST: быстрые ответы без размышлений. Нажми — SMART.";
  }

  async function setMode(mode) {
    const r = await postJSON("/api/ollama/settings", { mode });
    const p = (r.providers || []).find((x) => x.id === "ollama");
    showMode(p);
    for (const radio of document.querySelectorAll("#ollamaBox [name=mode]")) radio.checked = radio.value === mode;
    toast(mode === "smart" ? "SMART: модель будет размышлять — ответы вдумчивее, но медленнее." : "FAST: быстрые ответы без размышлений.");
    return p;
  }

  // ---------- память ----------
  async function openMemory() {
    const [profile, reminders, facts] = await Promise.all([api("/api/profile"), api("/api/reminders"), api("/api/memory")]);
    const labels = { name: "Имя", city: "Город", language: "Язык", address: "Обращение", about: "О себе" };
    const p = Object.entries(profile);
    els.profileView.textContent = p.length ? p.map(([k, v]) => `${labels[k] || k}: ${v}`).join(" · ") : "Пока пусто — Джарвис спросит при знакомстве.";
    fillList(els.reminderList, reminders, (r) => `${r.due.replace("T", " ").slice(0, 16)}${r.repeat !== "none" ? " 🔁" : ""} — ${r.text}`,
      (r) => api(`/api/reminders/${r.id}`, { method: "DELETE" }), "Напоминаний нет.");
    renderFacts(facts);
    showDialog(els.memoryDialog);
  }

  // Факты: ★ важное, правка по щелчку, удаление.
  function renderFacts(facts) {
    const ul = els.factList;
    ul.innerHTML = "";
    if (!facts.length) { const li = document.createElement("li"); li.className = "muted"; li.textContent = els.factSearch.value ? "Ничего не нашлось." : "Память пока пуста."; ul.append(li); return; }
    for (const f of facts) {
      const li = document.createElement("li");
      const star = document.createElement("button");
      star.type = "button"; star.className = "star" + (f.important ? " on" : "");
      star.textContent = f.important ? "★" : "☆"; star.title = f.important ? "Важное — снять отметку" : "Отметить как важное";
      star.addEventListener("click", async () => {
        try { const nf = await api(`/api/memory/${f.id}`, { method: "PATCH", body: JSON.stringify({ important: !f.important }) });
          Object.assign(f, nf); star.className = "star" + (f.important ? " on" : ""); star.textContent = f.important ? "★" : "☆"; }
        catch (e) { toast("Не получилось: " + e.message); }
      });
      const span = document.createElement("span");
      span.className = "fact-text"; span.textContent = f.text; span.title = "Нажмите, чтобы исправить"; span.tabIndex = 0;
      const edit = () => {
        const input = document.createElement("input");
        input.value = f.text; input.className = "fact-edit"; input.maxLength = 2000;
        span.replaceWith(input); input.focus();
        let done = false;
        const save = async (keep) => {
          if (done) return; done = true;
          const text = input.value.trim();
          if (keep && text && text !== f.text) {
            try { Object.assign(f, await api(`/api/memory/${f.id}`, { method: "PATCH", body: JSON.stringify({ text }) })); }
            catch (e) { toast("Не сохранилось: " + e.message); }
          }
          span.textContent = f.text; input.replaceWith(span);
        };
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") save(true); else if (e.key === "Escape") save(false); });
        input.addEventListener("blur", () => save(true));
      };
      span.addEventListener("click", edit);
      span.addEventListener("keydown", (e) => { if (e.key === "Enter") edit(); });
      const del = document.createElement("button");
      del.type = "button"; del.textContent = "✕"; del.title = "Забыть";
      del.addEventListener("click", async () => { if (!confirm(`Забыть: «${f.text}»?`)) return; await api(`/api/memory/${f.id}`, { method: "DELETE" }); li.remove(); });
      li.append(star, span, del);
      ul.append(li);
    }
  }

  let factTimer = null;
  els.factSearch.addEventListener("input", () => {
    clearTimeout(factTimer);
    factTimer = setTimeout(async () => { try { renderFacts(await api("/api/memory?q=" + encodeURIComponent(els.factSearch.value))); } catch {} }, 250);
  });
  els.factAdd.addEventListener("click", async () => {
    const text = prompt("Что запомнить? Одной фразой, например: «Хозяин не ест острое».");
    if (!text || !text.trim()) return;
    try { await postJSON("/api/memory", { text }); els.factSearch.value = ""; renderFacts(await api("/api/memory")); }
    catch (e) { toast("Не получилось: " + e.message); }
  });
  els.memBackup.addEventListener("click", async () => {
    try { const r = await postJSON("/api/memory/backup", {}); toast("Копия базы сохранена: " + r.path); }
    catch (e) { toast("Не получилось: " + e.message); }
  });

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
    if (!found.length) { const d = document.createElement("div"); d.className = "muted small pad"; d.textContent = "Ничего не нашлось."; els.chatList.append(d); return; }
    for (const c of found) {
      const b = document.createElement("button");
      b.type = "button"; b.className = "chat-item found" + (c.id === state.chatId ? " active" : "");
      const t = document.createElement("span"); t.className = "t"; t.textContent = c.title || "Без названия";
      const sn = document.createElement("small"); sn.className = "muted snippet"; sn.textContent = c.snippet;
      b.append(t, sn);
      b.addEventListener("click", () => { openChat(c.id); els.sidebar.classList.remove("open"); });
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
      del.type = "button"; del.textContent = "✕"; del.title = "Удалить";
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
      status.textContent = p.key ? "✅ подключён" : "нет ключа";
      status.classList.toggle("on", p.key);
      box.querySelector(".model").textContent = p.model ? `модель ${p.model}` : "";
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
          if (!confirm(`Удалить ключ ${p.name}?`)) return;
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
          <label class="mode-opt"><input type="radio" name="mode" value="fast"><span><b>⚡ FAST</b><br><span class="muted small">быстро, без размышлений</span></span></label>
          <label class="mode-opt"><input type="radio" name="mode" value="smart"><span><b>🧠 SMART</b><br><span class="muted small">размышляет, вдумчивее и медленнее</span></span></label>
        </div>
        <label class="field"><span class="small muted">Модель для SMART (необязательно — побольше, для сложных вопросов)</span>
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
    status.textContent = p.key ? "✅ подключена" : "не подключена";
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
          done.className = "small"; done.textContent = "✅ скачана";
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
      if (!confirm(`Скачать модель ${model}${size ? ` (≈${GB(size)} ГБ)` : ""}? Она займёт место на диске; скачивание может идти несколько минут.`)) return;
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
        if (!confirm("Отключить Ollama?")) return;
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

  async function openSettings() {
    const st = await api("/api/status");
    els.brainSelect.value = st.brain || "auto";
    els.speedSelect.value = st.speed || "normal";
    applyProviders(st.providers || []);
    applyStatus(st);
    api("/api/websearch").then(renderSearch).catch(() => {});
    showDialog(els.settingsDialog);
  }

  // ---------- разделы ----------
  const DIALOGS = () => [els.memoryDialog, els.settingsDialog, els.voiceDialog, els.toolsDialog, els.monitorDialog,
                         els.appDialog, els.aboutDialog];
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
  const SECTIONS = {
    home: async () => { for (const d of DIALOGS()) if (d.open) d.close(); els.sidebar.classList.remove("open"); els.input.focus(); },
    history: async () => {
      for (const d of DIALOGS()) if (d.open) d.close();
      if (window.matchMedia("(max-width: 760px)").matches) els.sidebar.classList.add("open");
      else document.documentElement.classList.toggle("side-collapsed");
      if (!document.documentElement.classList.contains("side-collapsed")) els.chatSearch.focus();
      localStorage.setItem("altron.side", document.documentElement.classList.contains("side-collapsed") ? "hidden" : "shown");
    },
    memory: () => openMemory(),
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
    markSection(name === "history" ? "home" : name);
    try { await fn(); } catch (e) { toast("Не удалось открыть раздел: " + e.message); markSection("home"); }
  }
  for (const d of DIALOGS()) d.addEventListener("close", () => { if (!DIALOGS().some((x) => x.open)) { markSection("home"); stopMonitor(); } });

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
  function stopMonitor() { if (monTimer) { clearTimeout(monTimer); monTimer = null; } }
  async function refreshMonitor() {
    monTimer = null;
    if (!els.monitorDialog.open) return;
    try {
      const m = await api("/api/monitor");
      els.monGrid.innerHTML = "";
      if (m.cpu) els.monGrid.appendChild(meter("Процессор", m.cpu.percent, `${Math.round(m.cpu.percent)}% · ${m.cpu.threads} потоков`));
      if (m.ram) els.monGrid.appendChild(meter("Оперативная память", m.ram.percent, `${GB(m.ram.used)} из ${GB(m.ram.total)} ГБ`));
      for (const g of m.gpus || []) {
        els.monGrid.appendChild(meter(`Видеопамять · ${g.name}`, g.total ? (g.used / g.total) * 100 : 0, `${GB(g.used)} из ${GB(g.total)} ГБ`));
        if (g.util != null) els.monGrid.appendChild(meter("Загрузка видеокарты", g.util, `${Math.round(g.util)}%`));
      }
      if (!m.cpu && !m.ram) els.monGrid.innerHTML = "<p class='muted small'>Нет пакета psutil — процессор и память не видны.</p>";
      else if (!(m.gpus || []).length) els.monGrid.insertAdjacentHTML("beforeend", "<p class='muted small'>Видеокарта NVIDIA не найдена (нет nvidia-smi).</p>");
      if (m.altron_ram) els.monGrid.insertAdjacentHTML("beforeend", `<p class='muted small'>Сам Джарвис занимает ${Math.round(m.altron_ram / 2 ** 20)} МБ памяти.</p>`);
      els.monWarn.innerHTML = "";
      for (const w of m.warnings || []) { const d = document.createElement("div"); d.className = "warn-line"; d.textContent = "⚠ " + w; els.monWarn.appendChild(d); }
      const loaded = (m.ollama || []).map((x) => `${x.name}: ${GB(x.size_vram || 0)} ГБ в видеокарте (${x.gpu_percent ?? 100}%)`);
      const mt = m.metrics || {};
      const last = mt.last;
      const lines = [
        m.model ? `Модель: ${m.model}${m.smart_model ? ` · SMART: ${m.smart_model}` : ""} · режим ${(m.mode || "fast").toUpperCase()} · num_ctx ${m.num_ctx}` : "Своя модель не подключена.",
        loaded.length ? `В памяти: ${loaded.join("; ")}` : "В памяти сейчас ни одной модели.",
        last ? `Последний ответ: первый токен через ${fmtMs(last.ttft_ms)}, ${last.tokens_per_s ?? "—"} ток/с, подсказка ${last.prompt_tokens ?? "—"} ток.` : "",
        mt.avg_tokens_per_s ? `В среднем: ${mt.avg_tokens_per_s} ток/с, первый токен через ${fmtMs(mt.avg_ttft_ms)}` : "",
        (mt.loads || []).length ? `Загрузка модели: ${mt.loads.map((l) => fmtMs(l.load_ms)).join(", ")}` : "",
      ].filter(Boolean);
      els.monModel.innerHTML = "";
      for (const l of lines) { const d = document.createElement("div"); d.textContent = l; els.monModel.appendChild(d); }
      els.monTools.textContent = (mt.tools || []).length
        ? mt.tools.map((t) => `${t.name}: ${t.count}×, ${fmtMs(t.avg_ms)} (макс. ${fmtMs(t.max_ms)})`).join(" · ")
        : "Инструменты ещё не запускались.";
    } catch (e) { els.monGrid.textContent = "Нет данных: " + e.message; }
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
    if (state.busy && state.chatId) {
      try { await postJSON("/api/chat/stop", { chat_id: state.chatId }); } catch (e) { toast("Не получилось остановить: " + e.message); }
    }
  }

  function updateBanner(providers) {
    if (providers.some((p) => p.key)) { els.banner.hidden = true; els.banner.innerHTML = ""; return; }
    els.banner.hidden = false;
    els.banner.innerHTML = `<div class="key-form"><div>Чтобы Джарвис заработал, нужен хотя бы один мозг: ключ Claude, Gemini или Grok
      или своя нейросеть в Ollama — бесплатно, прямо на этом компьютере.</div><div><button class="btn primary" type="button" id="bannerSettings">⚙️ Подключить мозг</button></div></div>`;
    $("bannerSettings").addEventListener("click", () => openSection("ai"));
  }

  // ---------- запуск ----------
  async function init() {
    try {
      const st = await api("/api/status");
      applyStatus(st);
      if (st.voice) state.voice = { ...state.voice, ...st.voice };
      if (st.voice_engines) { state.engines = { ...state.engines, ...st.voice_engines }; pickVoice(); }
      updateBanner(st.providers || []);
      showMode((st.providers || []).find((p) => p.id === "ollama"));
      if (st.ollama) onOllamaState({ ...st.ollama, state: st.ollama.state === "ready" ? "idle" : st.ollama.state });
    } catch {}
    els.speakToggle.setAttribute("aria-pressed", String(state.speakOn));
    if (localStorage.getItem("altron.side") === "hidden") document.documentElement.classList.add("side-collapsed");
    // В своём окне без распознавания речи кнопки микрофона не гасим: они предложат голосовой режим в браузере.
    if (!SR && !state.desktop && !usesLocalStt()) { els.micToggle.disabled = true; els.pushToTalk.disabled = true; els.micToggle.title = "Распознавание речи недоступно в этом браузере"; }
    try { await openChat(state.chatId); } catch {}
    listenEvents();
    refreshOrb();
    setInterval(refreshOrb, 1000);
    document.body.dataset.ready = "1";  // проверка запуска Jarvis.exe ждёт эту отметку
  }

  els.composer.addEventListener("submit", (e) => { e.preventDefault(); const t = els.input.value; els.input.value = ""; autosize(); send(t); });
  els.input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); els.composer.requestSubmit(); } });
  const autosize = () => { els.input.style.height = "auto"; els.input.style.height = Math.min(els.input.scrollHeight, 200) + "px"; };
  els.input.addEventListener("input", autosize);
  els.newChat.addEventListener("click", () => { openChat(null); els.sidebar.classList.remove("open"); els.input.focus(); });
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
    const smart = state.ollama && state.ollama.settings && state.ollama.settings.mode === "smart";
    setMode(smart ? "fast" : "smart").catch((e) => toast("Не получилось: " + e.message));
  });
  els.quitApp.addEventListener("click", async () => {
    if (!confirm("Выключить Джарвиса? Напоминания и Telegram-бот перестанут работать до следующего запуска.")) return;
    try { await postJSON("/api/app/quit", {}); toast("Выключаюсь…"); } catch (e) { toast("Не получилось: " + e.message); }
  });
  els.winctlToggle.addEventListener("change", async () => {
    try { await postJSON("/api/window-control", { enabled: els.winctlToggle.checked });
      toast(els.winctlToggle.checked ? "Джарвис может управлять окнами." : "Управление окнами выключено."); }
    catch (e) { toast("Не получилось: " + e.message); }
  });
  els.closeToTray.addEventListener("change", () => saveWindowSettings({ close_to_tray: els.closeToTray.checked }));
  els.autostartBox.addEventListener("change", () => saveWindowSettings({ autostart: els.autostartBox.checked }));
  els.hotkeySave.addEventListener("click", () => saveWindowSettings({ hotkey: els.hotkeyInput.value }));
  els.brainSelect.addEventListener("change", async () => {
    try {
      await api("/api/settings", { method: "POST", body: JSON.stringify({ brain: els.brainSelect.value }) });
      toast(els.brainSelect.value === "auto" ? "Отвечает первый, у кого есть ключ." : `Теперь отвечает ${BRAIN_NAMES[els.brainSelect.value]}.`);
      if (els.brainSelect.value === "ollama" && !(await api("/api/status")).providers.find((p) => p.id === "ollama").key) {
        toast("Ollama ещё не подключена: выбери модель в карточке Ollama ниже.");
      }
    } catch (e) { toast("Не получилось: " + e.message); }
  });
  els.speedSelect.addEventListener("change", async () => {
    try {
      const r = await api("/api/settings", { method: "POST", body: JSON.stringify({ speed: els.speedSelect.value }) });
      applyProviders(r.providers);
      toast({ fast: "Claude отвечает быстро.", normal: "Claude отвечает как обычно.", smart: "Claude думает вдумчивее." }[r.speed]);
    } catch (e) { toast("Не получилось: " + e.message); }
  });
  for (const h of document.querySelectorAll(".hint")) h.addEventListener("click", () => send(h.textContent));

  init();
})();
