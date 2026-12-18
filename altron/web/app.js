/* Альтрон — окно чата: потоковые ответы, голос (распознавание и озвучка в браузере), напоминания. */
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
    voice: { wake_words: ["альтрон"], follow_up_seconds: 8, lang: "ru-RU" },
  };

  // ---------- сервер ----------
  async function api(path, opts = {}) {
    const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
    if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
    return res.json();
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
    els.empty.hidden = true;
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
    els.empty.hidden = false;
    if (core.refresh) core.refresh();
  }

  function setOrb(s) {
    for (const o of document.querySelectorAll(".orb")) o.dataset.state = s;
    core.setState(s);
    els.stateText.textContent = { idle: state.micOn ? "жду слова «Альтрон»" : "готов", listening: "слушаю", thinking: "думаю…", speaking: "говорю" }[s] || s;
  }

  function refreshOrb() {
    if (state.speaking) setOrb("speaking");
    else if (state.busy) setOrb("thinking");
    else if (Date.now() < state.followUntil) setOrb("listening");
    else setOrb("idle");
  }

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
    els.send.disabled = true;
    refreshOrb();
    addMessage("user", text, { ts: new Date().toISOString(), channel: viaVoice ? "voice" : "web" });
    const ans = addMessage("assistant", "");
    ans.bubble.classList.add("cursor");
    let full = "";
    let brain = "";
    let liveChip = null;
    const speaker = viaVoice && state.speakOn ? new SentenceSpeaker() : null;

    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, chat_id: state.chatId, voice: viaVoice }),
      });
      if (!res.ok || !res.body) throw new Error(`сервер ответил ${res.status}`);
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
          if (!data) continue;
          const ev = JSON.parse(data);
          if (ev.type === "chat") {
            if (state.chatId !== ev.id) { state.chatId = ev.id; localStorage.setItem("altron.chat", ev.id); }
          } else if (ev.type === "text") {
            if (liveChip) { liveChip.classList.remove("live"); liveChip = null; }
            full += ev.text;
            core.kick(0.06);
            ans.bubble.innerHTML = markdown(full);
            if (speaker) speaker.push(ev.text);
            scrollDown();
          } else if (ev.type === "tool") {
            if (liveChip) liveChip.classList.remove("live");
            liveChip = chip(ev.label, true);
            ans.tools.appendChild(liveChip);
            core.kick(0.35);
            scrollDown();
          } else if (ev.type === "done") {
            brain = ev.brain || "";
          } else if (ev.type === "error") {
            ans.wrap.insertBefore(errorBox(ev.message), ans.meta);
            if (speaker && !full) speaker.push("Не получилось. " + ev.message);
          }
        }
      }
    } catch (err) {
      ans.wrap.insertBefore(errorBox("Альтрон не отвечает: похоже, чёрное окно Altron закрыто. " +
        "Запусти Altron.exe снова и повтори сообщение."), ans.meta);
      els.offline.hidden = false;
    } finally {
      if (liveChip) liveChip.classList.remove("live");
      ans.bubble.classList.remove("cursor");
      if (!full && !ans.wrap.querySelector(".error")) ans.bubble.innerHTML = "<p class='muted'>(пустой ответ)</p>";
      ans.meta.textContent = [fmtTime(new Date().toISOString()), BRAIN_NAMES[brain] ? "· " + BRAIN_NAMES[brain] : ""].filter(Boolean).join(" ");
      if (speaker) speaker.end();
      state.busy = false;
      els.send.disabled = false;
      if (viaVoice) {
        // Можно продолжить без имени — но только когда Альтрон договорит.
        if (state.speaking || ("speechSynthesis" in window && (speechSynthesis.speaking || speechSynthesis.pending))) state.pendingFollow = true;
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
    const voices = speechSynthesis.getVoices().filter((v) => v.lang && v.lang.toLowerCase().startsWith(lang));
    ruVoice = voices.find((v) => /google|milena|yuri|svetlana|dmitry|natural/i.test(v.name)) || voices[0] || null;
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

  function say(text) {
    if (!state.speakOn || !("speechSynthesis" in window)) return;
    const clean = speakable(text);
    if (!clean) return;
    const u = new SpeechSynthesisUtterance(clean);
    u.lang = state.voice.lang || "ru-RU";
    if (ruVoice) u.voice = ruVoice;
    u.rate = 1.05;
    u.onboundary = () => core.kick(0.4);       // каждое слово — вспышка ядра
    u.onstart = () => { state.speaking = true; pauseListening(); refreshOrb(); };
    u.onend = u.onerror = () => {
      if (!speechSynthesis.speaking && !speechSynthesis.pending) {
        state.speaking = false;
        if (state.pendingFollow) { state.pendingFollow = false; openFollowUp(); }
        resumeListening();
        refreshOrb();
      }
    };
    speechSynthesis.speak(u);
  }

  function openFollowUp() { state.followUntil = Date.now() + state.voice.follow_up_seconds * 1000; }

  function stopSpeaking() {
    if ("speechSynthesis" in window) speechSynthesis.cancel();
    state.speaking = false;
    resumeListening();
    refreshOrb();
  }

  // Говорит ответ по предложениям, пока он ещё печатается.
  class SentenceSpeaker {
    constructor() { this.buf = ""; this.inCode = false; }
    push(chunk) {
      this.buf += chunk;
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

  // Сколько первых слов занимает обращение («Альтрон», «Эй, Альтрон»); -1 — обращения нет.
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
      if (w) dropped += w.split(" ").length;               // «Эй-Альтрон» — это два слова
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

  function startListening() {
    if (!SR) { toast("Этот браузер не умеет распознавать речь. Откройте Альтрона в Chrome, Edge или Safari."); return false; }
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
    rec.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        toast("Нет доступа к микрофону. Разрешите его в настройках браузера.");
        setMic(false);
      }
    };
    rec.onend = () => { if (state.micOn && !recPaused) setTimeout(() => { try { rec && rec.start(); } catch {} }, 300); };
    try { rec.start(); } catch {}
    return true;
  }

  function pauseListening() { if (rec && state.micOn) { recPaused = true; try { rec.abort(); } catch {} } }
  function resumeListening() { if (rec && state.micOn && recPaused) { recPaused = false; try { rec.start(); } catch {} } }

  function setMicLabel(on) {
    els.micToggle.querySelector(".mic-label").textContent = on ? " Микрофон вкл" : " Микрофон выкл";
    els.micToggle.setAttribute("aria-label", on ? "Микрофон включён" : "Микрофон выключен");
  }

  function setMic(on) {
    state.micOn = on;
    els.micToggle.setAttribute("aria-pressed", String(on));
    setMicLabel(on);
    if (on) {
      if (!startListening()) { state.micOn = false; els.micToggle.setAttribute("aria-pressed", "false"); setMicLabel(false); }
      askNotifications();
    } else if (rec) {
      const r = rec; rec = null; recPaused = false;
      try { r.abort(); } catch {}
      els.interim.textContent = "";
    }
    refreshOrb();
  }

  function pushToTalk() {
    if (!SR) { toast("Этот браузер не умеет распознавать речь. Откройте Альтрона в Chrome, Edge или Safari."); return; }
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
    // Постоянное соединение с Альтроном: оборвалось — значит, он выключен; браузер сам переподключится.
    let wasOffline = false;
    es.onerror = () => { if (es.readyState !== EventSource.OPEN) { els.offline.hidden = false; wasOffline = true; } };
    es.onopen = () => {
      els.offline.hidden = true;
      if (wasOffline) { wasOffline = false; api("/api/status").then((st) => updateBanner(st.providers || [])).catch(() => {}); }
    };
    es.onmessage = (m) => {
      let ev;
      try { ev = JSON.parse(m.data); } catch { return; }
      if (ev.type !== "reminder") return;
      toast(ev.message);
      say("Напоминаю: " + ev.text);
      if ("Notification" in window && Notification.permission === "granted" && document.hidden) {
        new Notification("Альтрон", { body: ev.message, icon: "/static/icon.svg" });
      }
    };
  }

  // ---------- память ----------
  async function openMemory() {
    const [profile, reminders, facts] = await Promise.all([api("/api/profile"), api("/api/reminders"), api("/api/memory")]);
    const labels = { name: "Имя", city: "Город", language: "Язык", address: "Обращение", about: "О себе" };
    const p = Object.entries(profile);
    els.profileView.textContent = p.length ? p.map(([k, v]) => `${labels[k] || k}: ${v}`).join(" · ") : "Пока пусто — Альтрон спросит при знакомстве.";
    fillList(els.reminderList, reminders, (r) => `${r.due.replace("T", " ").slice(0, 16)}${r.repeat !== "none" ? " 🔁" : ""} — ${r.text}`,
      (r) => api(`/api/reminders/${r.id}`, { method: "DELETE" }), "Напоминаний нет.");
    fillList(els.factList, facts, (f) => f.text, (f) => api(`/api/memory/${f.id}`, { method: "DELETE" }), "Память пока пуста.");
    if (!els.memoryDialog.open) els.memoryDialog.showModal();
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
          <li>Скачай модель: <code>ollama pull qwen3</code> — или создай свою: <code>ollama create altron -f Modelfile</code>.</li>
          <li>Нажми «Найти модели», выбери свою и «Подключить».</li>
        </ol></div>
      <div class="key-row"><input name="url" autocomplete="off" spellcheck="false" aria-label="Адрес Ollama">
        <button class="btn" type="button" data-act="find">Найти модели</button></div>
      <div class="key-row"><select name="model" aria-label="Модель Ollama"></select>
        <button class="btn primary" type="submit">Подключить</button></div>
      <details><summary>Ollama на другом сервере просит ключ</summary>
        <div class="key-row"><input name="key" type="password" autocomplete="off" aria-label="Ключ Ollama"></div></details>
      <div class="how small">Чтобы Альтрон на своей модели ставил напоминания, запоминал и открывал сайты и программы,
        модель должна уметь инструменты (tools): подойдут qwen3, llama3.1, qwen2.5, mistral-nemo, gpt-oss.
        Модель без инструментов тоже ответит, но только разговором.</div>
      <div class="key-msg"></div>`;
    const status = box.querySelector(".status");
    status.textContent = p.key ? "✅ подключена" : "не подключена";
    status.classList.toggle("on", p.key);
    box.querySelector(".model").textContent = p.model ? `модель ${p.model}` : "";
    const url = box.querySelector("[name=url]");
    url.value = p.url || "http://127.0.0.1:11434";
    url.placeholder = "http://127.0.0.1:11434";
    const key = box.querySelector("[name=key]");
    key.placeholder = p.saved_key ? "ключ сохранён — вставь новый, чтобы заменить" : "обычно не нужен";
    const select = box.querySelector("select");
    const msg = box.querySelector(".key-msg");
    const fill = (models) => {
      select.innerHTML = "";
      const list = [...new Set([...(models || []), ...(p.model ? [p.model] : [])])];
      if (!list.length) {
        const o = document.createElement("option");
        o.value = ""; o.textContent = "— моделей пока нет: нажми «Найти модели» —";
        select.appendChild(o);
      }
      for (const m of list) {
        const o = document.createElement("option");
        o.value = m; o.textContent = m;
        select.appendChild(o);
      }
      if (p.model) select.value = p.model;
    };
    fill([]);
    const note = (text, ok = false) => { msg.textContent = text; msg.classList.toggle("ok", ok); };
    const find = async (quiet) => {
      if (!quiet) note("Ищу Ollama…", true);
      try {
        const r = await postJSON("/api/ollama/models", { url: url.value, key: key.value });
        url.value = r.url;
        fill(r.models);
        if (r.models.length) note(`Ollama на связи. Моделей: ${r.models.length}.`, true);
        else note("Ollama на связи, но моделей нет. Скачай модель командой «ollama pull qwen3» и нажми «Найти модели» ещё раз.");
      } catch (err) {
        if (!quiet || p.key) note(err.message);
      }
    };
    box.querySelector("[data-act=find]").addEventListener("click", () => find(false));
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
    box.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!select.value) { note("Сначала нажми «Найти модели» и выбери модель."); return; }
      note("Подключаю…", true);
      try {
        const r = await postJSON("/api/ollama", { url: url.value, model: select.value, key: key.value });
        els.brainSelect.value = r.brain;
        applyProviders(r.providers);
        toast(`Теперь отвечает твоя нейросеть: ${select.value} в Ollama.`);
      } catch (err) { note("Не получилось: " + err.message); }
    });
    els.ollamaBox.appendChild(box);
    find(true);
  }

  function applyProviders(list) {
    renderOllama(list.find((p) => p.id === "ollama"));
    renderProviders(list.filter((p) => p.id !== "ollama"));
    updateBanner(list);
  }

  async function openSettings() {
    const st = await api("/api/status");
    els.brainSelect.value = st.brain || "auto";
    els.speedSelect.value = st.speed || "normal";
    applyProviders(st.providers || []);
    if (!els.settingsDialog.open) els.settingsDialog.showModal();
  }

  function updateBanner(providers) {
    if (providers.some((p) => p.key)) { els.banner.hidden = true; els.banner.innerHTML = ""; return; }
    els.banner.hidden = false;
    els.banner.innerHTML = `<div class="key-form"><div>Чтобы Альтрон заработал, нужен хотя бы один мозг: ключ Claude, Gemini или Grok
      или своя нейросеть в Ollama — бесплатно, прямо на этом компьютере.</div><div><button class="btn primary" type="button" id="bannerSettings">⚙️ Подключить мозг</button></div></div>`;
    $("bannerSettings").addEventListener("click", () => openSettings().catch((e) => toast("Не удалось открыть настройки: " + e.message)));
  }

  // ---------- запуск ----------
  async function init() {
    try {
      const st = await api("/api/status");
      els.assistantName.textContent = st.name || "Альтрон";
      if (st.voice) state.voice = { ...state.voice, ...st.voice };
      updateBanner(st.providers || []);
    } catch {}
    els.speakToggle.setAttribute("aria-pressed", String(state.speakOn));
    if (!SR) { els.micToggle.disabled = true; els.pushToTalk.disabled = true; els.micToggle.title = "Распознавание речи недоступно в этом браузере"; }
    await openChat(state.chatId);
    listenEvents();
    refreshOrb();
    setInterval(refreshOrb, 1000);
  }

  els.composer.addEventListener("submit", (e) => { e.preventDefault(); const t = els.input.value; els.input.value = ""; autosize(); send(t); });
  els.input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); els.composer.requestSubmit(); } });
  const autosize = () => { els.input.style.height = "auto"; els.input.style.height = Math.min(els.input.scrollHeight, 200) + "px"; };
  els.input.addEventListener("input", autosize);
  els.newChat.addEventListener("click", () => { openChat(null); els.sidebar.classList.remove("open"); els.input.focus(); });
  els.micToggle.addEventListener("click", () => setMic(!state.micOn));
  els.pushToTalk.addEventListener("click", pushToTalk);
  els.speakToggle.addEventListener("click", () => {
    state.speakOn = !state.speakOn;
    localStorage.setItem("altron.speak", state.speakOn ? "on" : "off");
    els.speakToggle.setAttribute("aria-pressed", String(state.speakOn));
    if (!state.speakOn) stopSpeaking();
  });
  els.orb.addEventListener("click", stopSpeaking);
  els.toggleSide.addEventListener("click", () => els.sidebar.classList.toggle("open"));
  els.openSettings.addEventListener("click", () => openSettings().catch((e) => toast("Не удалось открыть настройки: " + e.message)));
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
  els.openMemory.addEventListener("click", () => openMemory().catch((e) => toast("Не удалось открыть память: " + e.message)));
  for (const h of document.querySelectorAll(".hint")) h.addEventListener("click", () => send(h.textContent));

  init();
})();
