/* Раздел «JARVIS MiniBrain»: режим работы, проверка фраз, датасет, обучение и версии своей нейросети.
 * Всё через window.Jarvis (app.js) и /api/minibrain*; настоящие цифры считает сервер (jarvis_brain/evaluator.py).
 */
(() => {
  "use strict";
  const J = window.Jarvis;
  if (!J || !J.ui) return;
  const $ = (id) => document.getElementById(id);
  const { el, btn, ibtn, del, patch, fmtDate, fail } = J.ui;
  const enc = encodeURIComponent;
  const dlg = $("miniDialog");
  const S = { tab: "mode", info: null, data: null, offset: 0 };
  const MODE_TEXT = {
    minibrain: "Только своя нейросеть. Выполняет известные команды, большие модели не вызываются. Работает без Ollama и интернета.",
    hybrid: "Известные команды выполняет MiniBrain, всё остальное — Ollama, а если её нет — подключённый мозг.",
    ollama: "Все запросы сразу идут в Ollama. MiniBrain не участвует.",
  };
  const SPLIT = { train: "обучение", validation: "проверка", test: "тест" };
  const pct = (x) => (100 * x).toFixed(1).replace(".", ",").replace(",0", "") + "%";
  const plural = (n, one, few, many) => n % 10 === 1 && n % 100 !== 11 ? one : n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14) ? few : many;
  const phrases = (n) => `${n} ${plural(n, "фраза", "фразы", "фраз")}`;
  const clear = (n, ...kids) => { n.innerHTML = ""; n.append(...kids.filter(Boolean)); return n; };
  const title = (name) => { const i = S.data && S.data.intents.find((x) => x.intent === name); return i ? i.title : name; };
  const post = (path, body = {}) => J.postJSON("/api/minibrain" + path, body);

  J.sections.minibrain = () => open();
  async function open(tab) {
    J.showDialog(dlg);
    J.markSection("minibrain");
    await loadData().catch(fail("Датасет не загрузился"));
    await switchTab(tab || S.tab);
  }
  async function switchTab(tab) {
    S.tab = tab;
    for (const b of $("miniTabs").children) { b.classList.toggle("active", b.dataset.tab === tab); b.setAttribute("aria-selected", String(b.dataset.tab === tab)); }
    for (const p of dlg.querySelectorAll("[data-pane]")) p.hidden = p.dataset.pane !== tab;
    try { await { mode: loadMode, data: loadExamples, train: loadTrain, versions: loadVersions }[tab](); } catch (e) { J.toast("Не загрузилось: " + e.message); }
  }
  for (const b of $("miniTabs").children) b.addEventListener("click", () => switchTab(b.dataset.tab));
  const visible = (tab) => dlg.open && S.tab === tab;

  async function loadData() {
    S.data = await J.api("/api/minibrain/dataset");
    const sel = $("miniIntent"), cur = sel.value;
    clear(sel, el("option", { value: "", text: "Все намерения" }), ...S.data.intents.map((i) => el("option", { value: i.intent, text: `${i.title} — ${i.total}` })));
    sel.value = S.data.intents.some((i) => i.intent === cur) ? cur : "";
  }
  const intentSelect = (value, first) => {
    const s = el("select", { "aria-label": "Намерение" }, first ? el("option", { value: "", text: first }) : null,
      S.data.intents.map((i) => el("option", { value: i.intent, text: i.title })));
    s.value = value || "";
    return s;
  };

  // ================= режим =================
  async function loadMode() {
    S.info = await J.api("/api/minibrain");
    drawMode();
    drawJournal(await J.api("/api/minibrain/journal"));
  }
  function drawMode() {
    const i = S.info;
    clear($("miniModes"), ...i.modes.map((m) => {
      const b = el("button", { type: "button", class: "mini-mode", role: "radio", "aria-checked": String(i.mode === m.id), onclick: () => setMode(m.id) },
        el("b", { text: m.title }), el("span", { text: MODE_TEXT[m.id] }));
      if (m.id === "ollama" && !i.ollama) b.append(el("span", { class: "mini-warn", text: "Ollama сейчас не подключена." }));
      return b;
    }));
    const st = $("miniState");
    if (!i.ready) { clear(st, el("span", { class: "mini-warn", text: "Нейросеть не работает: " + i.error })); return; }
    const t = (i.metrics || {}).test;
    clear(st, el("span", { text: `Модель: ${i.version === "base" ? "заводская" : i.version}` }), el("span", { text: `намерений: ${i.labels}` }),
      el("span", { text: `работает на: ${i.device === "cuda" ? "видеокарте" : "процессоре"}` }),
      t && t.n ? el("span", { text: `на тесте верно ${t.correct} из ${t.n} (${pct(t.accuracy)})` }) : null);
    const th = $("miniThreshold");
    const levels = [0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.98];
    if (i.threshold && !levels.includes(i.threshold)) levels.push(i.threshold);
    clear(th, el("option", { value: "", text: `подобран при обучении — ${pct(i.model_threshold)}` }),
      ...levels.sort().map((x) => el("option", { value: x, text: pct(x) })));
    th.value = i.threshold || "";
    $("miniHome").value = i.options.home_page;
    $("miniMusic").value = i.options.music;
  }
  async function setMode(mode) {
    if (S.info.mode === mode) return;
    try {
      S.info = await post("/mode", { mode });
      drawMode();
      J.toast(`Режим: ${S.info.modes.find((m) => m.id === mode).title}.`);
    } catch (e) { fail("Режим не сменился")(e); }
  }
  const save = (body) => post("/settings", body).then((r) => { S.info = r; drawMode(); J.toast("Сохранено."); }).catch(fail("Не сохранилось"));
  $("miniThreshold").addEventListener("change", (e) => save(e.target.value ? { threshold: Number(e.target.value) } : { auto_threshold: true }));
  $("miniHome").addEventListener("change", (e) => save({ home_page: e.target.value }));
  $("miniMusic").addEventListener("change", (e) => save({ music: e.target.value }));

  $("miniCheck").addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = $("miniPhrase").value.trim();
    if (!text) return;
    try { drawResult(await post("/check", { text })); } catch (err) { fail("Не проверилось")(err); }
  });
  function stepText(r) {
    if (!r.run) return `Не выполнит: ${r.reason}.`;
    const s = r.step || {};
    if (s.tool) return `Выполнит: ${s.tool} ${Object.entries(s.args).map(([k, v]) => `${k}: ${v}`).join(", ")}`.trim();
    if (s.handoff) return `Сама не справится: ${s.handoff}.`;
    return `Ответит: ${s.say}`;
  }
  function drawResult(r) {
    const right = intentSelect("", "Правильное намерение…");
    right.addEventListener("change", () => learn(r.text, right.value).then((ok) => { if (ok) right.disabled = true; }));
    clear($("miniResult"), el("div", { class: "mini-res" },
      el("b", { text: `${title(r.intent)} — ${pct(r.confidence)}` }),
      el("div", { class: "mini-top" }, r.top.flatMap((t) => {
        const bar = el("span", { class: "bar" }, el("i"));
        bar.firstChild.style.width = pct(t.confidence).replace(",", ".");
        return [el("span", { text: title(t.intent) }), bar, el("em", { text: pct(t.confidence) })];
      })),
      el("span", { text: stepText(r) }),
      el("span", { class: "muted small", text: `${r.intent} · порог ${pct(r.threshold)} · ${String(r.ms).replace(".", ",")} мс` }),
      el("div", { class: "mini-acts" }, el("span", { class: "muted small", text: "Поняла неверно?" }), right)));
  }
  // Исправление: фраза добавляется в датасет с правильным намерением и действует после обучения.
  async function learn(text, intent) {
    if (!intent) return false;
    try {
      const r = await post("/examples", { intent, texts: [text], correction: true });
      const n = r.added.length + r.moved.length;
      J.toast(n ? `Запомнила: «${text}» — ${title(intent)}. Подействует после обучения.` : "Такая фраза уже есть в датасете.");
      return true;
    } catch (e) { fail("Не добавилось")(e); return false; }
  }
  const HOW = { done: "выполнено", handoff: "передано большой модели", unknown: "не выполнено" };
  function drawJournal(items) {
    clear($("miniJournal"), ...(items.length ? items.map((j) => {
      const sel = intentSelect("", "Исправить…");
      sel.addEventListener("change", () => learn(j.text, sel.value).then((ok) => { if (ok) sel.disabled = true; }));
      return el("li", { class: "mini-row" }, el("span", { class: "fact-text", text: j.text }),
        el("span", { class: "cat-tag", text: `${j.title} ${pct(j.confidence)}`, title: j.intent }),
        el("span", { class: "mini-how", dataset: { kind: j.outcome }, text: HOW[j.outcome], title: j.detail || null }), sel);
    }) : [el("li", { class: "muted", text: "Пока пусто: скажите или напишите Джарвису что-нибудь." })]));
  }

  // ================= датасет =================
  async function loadExamples(more = false) {
    const intent = $("miniIntent").value, q = $("miniSearch").value.trim();
    S.offset = more ? S.offset + 100 : 0;
    const r = await J.api(`/api/minibrain/examples?intent=${enc(intent)}&q=${enc(q)}&offset=${S.offset}`);
    const ul = $("miniExamples");
    if (!more) { ul.innerHTML = ""; if (S.addFor !== intent) drawAdd(intent); }
    ul.querySelector(".mini-more")?.remove();
    for (const x of r.items) ul.append(exampleRow(x));
    if (!r.total) ul.append(el("li", { class: "muted", text: "Ничего не нашлось." }));
    const shown = S.offset + r.items.length;
    if (shown < r.total) ul.append(el("li", { class: "mini-more" }, btn(`Показать ещё (осталось ${r.total - shown})`, () => loadExamples(true), "btn ghost small-btn")));
    const i = S.data.intents.find((x) => x.intent === intent);
    clear($("miniExamplesInfo"), el("span", { text: phrases(r.total) }),
      i ? el("span", { text: `обучение ${i.train}, проверка ${i.validation}, тест ${i.test}` }) : null,
      i ? el("span", { text: i.intent }) : null, i && i.description ? el("span", { text: i.description }) : null);
  }
  function exampleRow(x) {
    const li = el("li", { class: "mini-row" });
    const draw = () => {
      clear(li, el("span", { class: "fact-text", text: x.text }), $("miniIntent").value ? null : el("span", { class: "cat-tag", text: title(x.intent) }),
        el("span", { class: "mini-how", text: (x.source === "base" ? "" : "своя · ") + (SPLIT[x.split] || x.split) }),
        ibtn("edit", edit, "", "Изменить"), ibtn("trash", remove, "", "Удалить из датасета"));
    };
    const edit = () => {
      const input = el("input", { value: x.text, class: "fact-edit", maxLength: 200, "aria-label": "Фраза" }), sel = intentSelect(x.intent);
      const keep = async () => {
        try { Object.assign(x, await patch("/api/minibrain/examples", { old: x.text, text: input.value, intent: sel.value })); draw(); } catch (e) { fail("Не сохранилось")(e); }
      };
      input.addEventListener("keydown", (e) => { if (e.key === "Enter") keep(); else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); draw(); } });
      clear(li, input, sel, ibtn("check", keep, "", "Сохранить"), ibtn("close", draw, "", "Отмена"));
      input.focus();
    };
    const remove = async () => {
      if (!(await J.ask(`Удалить из датасета: «${x.text}»?`))) return;
      try { await post("/examples/remove", { texts: [x.text] }); li.remove(); await loadData(); } catch (e) { fail("Не удалилось")(e); }
    };
    draw();
    return li;
  }
  function drawAdd(intent) {
    const box = $("miniAddBox"), i = S.data.intents.find((x) => x.intent === intent);
    const typed = box.querySelector("textarea")?.value || "";         // набранное не пропадает при смене намерения
    S.addFor = intent;
    if (!i) { clear(box, el("p", { class: "muted small", text: "Выберите намерение, чтобы добавить к нему фразы." })); return; }
    const area = el("textarea", { class: "voice-text", placeholder: "Каждый вариант фразы — с новой строки", "aria-label": "Новые фразы", rows: 3, value: typed });
    const add = btn("Добавить фразы", async () => {
      const texts = area.value.split("\n").map((t) => t.trim()).filter(Boolean);
      if (!texts.length) return;
      try { const r = await post("/examples", { intent, texts }); area.value = ""; reportAdd(r); await loadData(); await loadExamples(); } catch (e) { fail("Не добавилось")(e); }
    });
    clear(box, el("div", { class: "mini-form", style: "margin-top:12px" }, el("label", { class: "full" }, `Новые фразы: ${i.title}`, area)),
      el("div", { class: "mini-acts", style: "margin-top:8px" }, add, i.builtin ? null : btn("Удалить команду", async () => {
        if (!(await J.ask(`Удалить команду «${i.title}» и все её фразы?`))) return;
        try { await del(`/api/minibrain/intents/${enc(i.intent)}`); await loadData(); await loadExamples(); } catch (e) { fail("Не удалилось")(e); }
      }, "btn danger")));
  }
  function reportAdd(r) {
    const skipped = r.skipped.length ? `, пропущено (уже есть или пусто): ${r.skipped.length}` : "";
    J.toast(`Добавлено: ${r.added.length + r.moved.length}${skipped}. Подействует после обучения.`);
  }
  $("miniIntent").addEventListener("change", () => loadExamples().catch(fail("Не загрузилось")));
  let timer = null;
  $("miniSearch").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => loadExamples().catch(fail("Не нашлось")), 250); });

  // Новая команда: название, действие из разрешённых инструментов и варианты фразы.
  $("miniNew").addEventListener("click", () => {
    const box = $("miniNewBox");
    if (!box.hidden) { box.hidden = true; return; }
    const name = el("input", { maxLength: 40, placeholder: "OPEN_WORK_CHAT", autocomplete: "off" });
    const human = el("input", { maxLength: 80, placeholder: "Открыть рабочий чат" });
    const tool = el("select", {}, S.data.actions.map((a) => el("option", { value: a.tool, text: a.title })));
    const area = el("textarea", { class: "voice-text", placeholder: "открой рабочий чат\nзайди в чат с работой\nпокажи рабочий чат" });
    const fields = el("div", { class: "mini-form" });
    let inputs = {};
    const drawFields = () => {
      inputs = {};
      clear(fields, ...S.data.actions.find((a) => a.tool === tool.value).fields.map((f) => {
        const inp = f.options ? el("select", {}, f.required ? null : el("option", { value: "", text: "—" }), f.options.map((o) => el("option", { value: o.value, text: o.title })))
          : el("input", { type: f.type === "string" ? "text" : "number", min: f.type === "string" ? null : 1 });
        inputs[f.name] = [inp, f];
        return el("label", {}, f.label, inp);
      }));
    };
    tool.addEventListener("change", drawFields);
    drawFields();
    const create = btn("Создать команду", async () => {
      const args = {};
      for (const [k, [inp, f]] of Object.entries(inputs)) if (inp.value !== "") args[k] = f.type === "string" ? inp.value.trim() : Number(inp.value);
      try {
        const r = await post("/intents", { name: name.value, title: human.value, action: { tool: tool.value, args }, texts: area.value.split("\n").filter((t) => t.trim()) });
        box.hidden = true;
        await loadData();
        $("miniIntent").value = r.intent;
        await loadExamples();
        reportAdd(r);
      } catch (e) { fail("Команда не создана")(e); }
    }, "btn primary");
    box.hidden = false;
    clear(box, el("div", { class: "mini-box" },
      el("div", { class: "mini-form" }, el("label", {}, "Имя намерения (латиница)", name), el("label", {}, "Название по-русски", human), el("label", {}, "Что сделать", tool)),
      fields, el("div", { class: "mini-form" }, el("label", { class: "full" }, "Варианты фразы, каждый с новой строки: не меньше 3, лучше 10 и больше", area)),
      el("div", { class: "mini-acts" }, create, el("span", { class: "muted small", text: "Доступны только эти действия: команды системы и свой код запускать нельзя." }))));
    name.focus();
  });

  // ================= обучение =================
  const STAGE = { prepare: "Готовлю датасет…", train: "Учу", calibrate: "Подбираю порог…", evaluate: "Проверяю на тестовых фразах…", save: "Сохраняю версию…" };
  async function loadTrain() {
    S.info = await J.api("/api/minibrain");
    drawTrain(S.info.training.job);
    await loadQuality();
  }
  function drawTrain(job) {
    const box = $("miniTrain"), t = S.info.training;
    if (!t.available) { clear(box, el("p", { class: "mini-warn", text: t.reason })); return; }
    if (job.state === "running") {
      const p = el("progress", { max: job.epochs || 1, value: job.epoch || 0 });
      if (!job.epoch) p.removeAttribute("value");
      clear(box, el("div", { class: "mini-run" },
        el("span", { text: job.stage === "train" && job.epoch ? `Проход ${job.epoch} из ${job.epochs}` + (job.val_accuracy != null ? ` · на проверочной выборке верно ${pct(job.val_accuracy)}` : "") : STAGE[job.stage] || "Идёт обучение…" }),
        p, el("div", { class: "mini-acts" }, btn("Прервать", () => post("/train/cancel").catch(fail("Не прервалось")), "btn ghost"))));
      return;
    }
    const device = el("select", { "aria-label": "На чём учить" }, el("option", { value: "auto", text: "Видеокарта, если доступна" }), el("option", { value: "cpu", text: "Процессор" }),
      el("option", { value: "cuda", text: "Видеокарта (CUDA)" }));
    const start = btn("Обучить", async () => {
      try { drawTrain(await post("/train", { device: device.value })); } catch (e) { fail("Обучение не началось")(e); }
    }, "btn primary");
    let note = S.info.stale ? "В датасете есть изменения, которым нейросеть ещё не обучена." : "Датасет не менялся с прошлого обучения.";
    if (job.state === "error") note = "Обучение не удалось: " + job.error;
    if (job.state === "cancelled") note = "Обучение прервано, работает прежняя версия.";
    if (job.state === "done") {
      const r = job.result;
      note = `Версия ${r.version} готова за ${String(r.trained_on.seconds).replace(".", ",")} с (${r.trained_on.device === "cpu" ? "процессор" : r.trained_on.device}). ` + (r.activated ? "Она уже работает." :
        `Она хуже прежней на проверочной выборке (${pct(r.validation.new)} против ${pct(r.validation.old)}), поэтому работает прежняя. Включить её можно на вкладке «Версии».`);
    }
    clear(box, el("div", { class: "mini-run" }, el("span", { class: job.state === "error" ? "mini-warn" : "", text: note }), el("div", { class: "mini-acts" }, start, device)));
  }
  async function loadQuality() {
    const q = $("miniQuality");
    let r;
    try { r = await J.api("/api/minibrain/evaluation"); } catch (e) { clear(q, el("p", { class: "mini-warn", text: e.message })); return; }
    const rows = [["Проверочная выборка", r.validation, "по ней выбираются веса и порог"], ["Тестовая выборка", r.test, "в обучении не участвует"],
      ["Контрольный набор", r.control, "фразы, которых нет в датасете"]].filter((x) => x[1].n);
    const table = el("div", { class: "mini-scroll" }, el("table", { class: "mini-table" },
      el("tr", {}, ["Набор", "Верно", "Точность", "Команд выполнит", "Сделает не то"].map((t) => el("th", { text: t }))),
      rows.map(([n, s, why]) => el("tr", {}, el("td", {}, n, el("div", { class: "muted small", text: why })), el("td", { text: `${s.correct} из ${s.n}` }), el("td", { text: pct(s.accuracy) }),
        el("td", { text: `${s.commands_done} из ${s.commands}` }), el("td", { text: String(s.wrong_actions) })))));
    const errors = [...r.test.errors.map((e) => ({ ...e, set: "тест" })), ...r.control.errors.map((e) => ({ ...e, set: "контроль" }))].sort((a, b) => b.confidence - a.confidence);
    clear(q, table, el("p", { class: "muted small", text: "«Команд выполнит» — узнает с уверенностью выше порога; остальное в Hybrid Mode ответит большая модель. «Сделает не то» — уверенно примет фразу за другую команду." }),
      el("h3", { text: `Ошибки: ${errors.length}` }),
      errors.length ? el("div", { class: "mini-scroll" }, el("table", { class: "mini-table left" }, el("tr", {}, ["Фраза", "Должно быть", "Ответила", "Уверенность", "Набор"].map((t) => el("th", { text: t }))),
        errors.slice(0, 60).map((e) => el("tr", {}, el("td", { text: e.text }), el("td", { text: title(e.intent) }), el("td", { text: title(e.predicted) }), el("td", { text: pct(e.confidence) }), el("td", { text: e.set })))))
        : el("p", { class: "muted small", text: "Ошибок нет." }),
      errors.length > 60 ? el("p", { class: "muted small", text: `Показаны 60 самых уверенных. Все — командой: python training/evaluate.py --errors ${errors.length}` }) : null);
  }

  // ================= версии =================
  async function loadVersions() {
    const list = await J.api("/api/minibrain/versions");
    S.info = await J.api("/api/minibrain");
    $("miniRollback").disabled = !S.info.previous;
    clear($("miniVersions"), ...list.map((v) => {
      const t = (v.metrics || {}).test || {}, c = (v.metrics || {}).control || {};
      const info = [v.created ? fmtDate(v.created) : "", v.examples ? phrases(v.examples.total) : "", t.n ? `тест ${t.correct} из ${t.n} (${pct(t.accuracy)})` : "",
        c.n ? `контроль ${c.correct} из ${c.n} (${pct(c.accuracy)})` : ""].filter(Boolean).join(" · ");
      return el("li", { class: "mini-row" }, el("span", { class: "fact-text" }, el("b", { text: v.id === "base" ? "Заводская" : v.id }), el("div", { class: "muted small", text: info })),
        v.active ? el("span", { class: "cat-tag", text: "работает" }) : btn("Включить", () => use(v.id), "btn small-btn"),
        v.active || v.id === "base" ? null : ibtn("trash", async () => {
          if (!(await J.ask(`Удалить версию ${v.id}? Вернуть её будет нельзя.`))) return;
          try { await del(`/api/minibrain/versions/${enc(v.id)}`); await loadVersions(); } catch (e) { fail("Не удалилось")(e); }
        }, "", "Удалить версию"));
    }));
  }
  const use = (version) => post("/versions/activate", { version }).then(() => { J.toast(`Работает версия ${version === "base" ? "заводская" : version}.`); return loadVersions(); }).catch(fail("Не включилась"));
  $("miniRollback").addEventListener("click", () => post("/versions/rollback").then((r) => { J.toast(`Работает версия ${r.version === "base" ? "заводская" : r.version}.`); return loadVersions(); }).catch(fail("Не вернулась")));

  // ================= события сервера =================
  J.on("minibrain", (ev) => {
    if (ev.what === "training") {
      if (visible("train") && S.info) { S.info.training.job = ev.job; drawTrain(ev.job); }
      if (ev.job.state === "done") {
        J.toast(ev.job.result.activated ? `JARVIS MiniBrain обучен: работает версия ${ev.job.result.version}.` : `Версия ${ev.job.result.version} обучена, но хуже прежней: работает прежняя.`);
        if (visible("train")) loadTrain().catch(() => {});
        if (visible("versions")) loadVersions().catch(() => {});
      } else if (ev.job.state === "error") J.toast("Обучение JARVIS MiniBrain не удалось: " + ev.job.error);
    } else if (ev.what === "journal" && visible("mode")) J.api("/api/minibrain/journal").then(drawJournal).catch(() => {});
    else if (ev.what === "mode" && visible("mode")) loadMode().catch(() => {});
  });
})();
