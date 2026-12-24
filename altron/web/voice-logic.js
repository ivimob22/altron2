/* Голос 2.0 — чистая логика без браузерных API (её проверяет node: tests/web/voice_logic_check.js).
 *
 * createVad    — где начинается и кончается фраза: порог по громкости с подстройкой под шум комнаты
 *                (в тихой комнате опускается — слышно и тихий микрофон, в шумной поднимается) и гистерезисом
 *                (начало — громче порога, конец — тише 0,7 порога), короткий щелчок — не фраза.
 * createBargeIn — перебивание: пока Джарвис говорит, микрофон слушает; голос заметно громче эха
 *                собственной речи держится ≥ holdMs — значит, человек перебивает.
 * address      — обращение по имени и просьба без него: «Джарвис, открой…», «Ну что, Джарвис, как дела?»,
 *                «Открой браузер, Джарвис», а перед командой — и плохо расслышанное имя («Джой, открой браузер»).
 * wakeWords    — имя в начале фразы: узнаётся и тогда, когда расслышано «джарвиз» или «жарвис».
 * isEcho       — браузерное распознавание услышало то, что Джарвис сам только что сказал.
 * guessLang    — язык текста по буквам (ru, uk, kk, en), как voice.guess_lang на сервере.
 */
(function (root) {
  "use strict";

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  function rms(data) {
    let sum = 0;
    for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
    return data.length ? Math.sqrt(sum / data.length) : 0;
  }

  // Определение фразы. step(level, ms) → { event: "start" | "end" | "drop" | null, loud, threshold, floor }.
  // threshold — чувствительность (ниже — чувствительнее); adaptive — порог по шуму комнаты: в тишине он ниже
  // заданного (до threshold · quietShare), чтобы слышать тихий микрофон, в шуме — выше.
  function createVad(opts = {}) {
    const o = { threshold: 0.015, silenceMs: 900, adaptive: true, minVoicedMs: 250, maxPhraseMs: 55000,
                floorRatio: 2.5, quietRatio: 4, quietShare: 0.15, ...opts };
    const s = { floor: o.threshold / 3, talking: false, silence: 0, voiced: 0, total: 0 };
    const thr = () => (o.adaptive ? Math.max(clamp(s.floor * o.quietRatio, o.threshold * o.quietShare, o.threshold),
                                             s.floor * o.floorRatio) : o.threshold);
    // Самое тихое за последние ≈3 с, пока идёт «фраза»: в речи всегда есть паузы, а ровный гул (вентилятор
    // включился сразу громче порога) пауз не имеет — тогда это шум, порог поднимается и «фраза» кончается.
    let low = [], bucket = { min: Infinity, ms: 0 };
    const quietest = (level, ms) => {
      bucket.min = Math.min(bucket.min, level); bucket.ms += ms;
      if (bucket.ms >= 500) { low.push(bucket.min); if (low.length > 6) low.shift(); bucket = { min: Infinity, ms: 0 }; }
      return low.length >= 6 ? Math.min(...low) : 0;
    };
    const forget = () => { low = []; bucket = { min: Infinity, ms: 0 }; };
    return {
      opts: o,
      get state() { return { ...s, threshold: thr() }; },
      reset() { s.talking = false; s.silence = 0; s.voiced = 0; s.total = 0; forget(); },
      // Фраза уже идёт (человек перебил Джарвиса): начать отсчёт с voicedMs звука.
      begin(voicedMs = 0) { s.talking = true; s.silence = 0; s.voiced = voicedMs; s.total = voicedMs; },
      // Пока Джарвис говорит, шум не меряем: в нём эхо его речи.
      step(level, ms, { measureFloor = true } = {}) {
        const t = thr();
        if (!s.talking) {
          if (level > t) {
            s.talking = true; s.silence = 0; s.voiced = ms; s.total = ms;
            return { event: "start", loud: true, threshold: t, floor: s.floor };
          }
          // фон комнаты: быстро вниз, медленно вверх — разговор рядом не «съедает» порог сразу
          if (o.adaptive && measureFloor) {
            const k = level < s.floor ? 0.2 : 0.02;
            s.floor = clamp(s.floor + (level - s.floor) * k, 0.0005, 0.2);
          }
          return { event: null, loud: false, threshold: t, floor: s.floor };
        }
        if (o.adaptive && measureFloor) s.floor = clamp(Math.max(s.floor, quietest(level, ms)), 0.0005, 0.2);
        const loud = level > thr() * 0.7;
        s.total += ms;
        if (loud) { s.voiced += ms; s.silence = 0; } else s.silence += ms;
        if (s.silence >= o.silenceMs || s.total >= o.maxPhraseMs) {
          const voiced = s.voiced;
          this.reset();
          return { event: voiced >= o.minVoicedMs ? "end" : "drop", loud, threshold: t, floor: s.floor, voiced };
        }
        return { event: null, loud, threshold: t, floor: s.floor };
      },
    };
  }

  // Перебивание во время речи Джарвиса. step(level, ms) → true, когда пора замолчать и слушать.
  // ratio — во сколько раз голос должен быть громче эха (настройка barge_ratio), minLevel — не тише порога VAD.
  function createBargeIn(opts = {}) {
    const o = { ratio: 2.5, holdMs: 250, minLevel: 0.015, ...opts };
    const s = { echo: o.minLevel / 2, held: 0 };
    return {
      opts: o,
      get state() { return { ...s }; },
      reset() { s.held = 0; },
      step(level, ms) {
        const need = Math.max(o.minLevel * 1.5, s.echo * o.ratio);
        if (level > need) {
          s.held += ms;
          if (s.held >= o.holdMs) { s.held = 0; return true; }
          return false;
        }
        s.held = Math.max(0, s.held - ms / 2);
        s.echo = clamp(s.echo + (level - s.echo) * (level > s.echo ? 0.15 : 0.05), 0.0005, 0.3);   // уровень эха
        return false;
      },
    };
  }

  const norm = (t) => String(t || "").toLowerCase().replace(/ё/g, "е").replace(/[^\p{L}\p{N}\s]+/gu, " ").replace(/\s+/g, " ").trim();

  // Услышанное — эхо сказанного Джарвисом? Большая доля слов совпадает со сказанным недавно.
  function isEcho(heard, spoken, share = 0.6) {
    const h = norm(heard).split(" ").filter((w) => w.length > 1);
    if (!h.length) return true;
    const said = new Set(norm(spoken).split(" "));
    if (!said.size) return false;
    const same = h.filter((w) => said.has(w)).length;
    return same / h.length >= share;
  }

  // Как слово звучит: буквы, которые распознавание путает в незнакомом имени, считаются одинаковыми.
  const sound = (w) => w.replace(/дж/g, "ж").replace(/з/g, "с").replace(/[еёэыйи]/g, "и").replace(/о/g, "а")
    .replace(/[ьъ]/g, "").replace(/(.)\1+/g, "$1");
  function distance(a, b) {              // сколько букв надо вставить, убрать или заменить
    let row = Array.from({ length: b.length + 1 }, (_, i) => i);
    for (let i = 1; i <= a.length; i++) {
      const next = [i];
      for (let j = 1; j <= b.length; j++) next[j] = Math.min(next[j - 1] + 1, row[j] + 1, row[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
      row = next;
    }
    return row[b.length];
  }
  function soundsLike(heard, name) {
    const h = sound(heard), n = sound(name);
    // Начало имени должно совпасть: иначе «сервис» — это «джервис». «Дж» слышится и как «д» или «ч».
    if (h[0] !== n[0] && !(name.startsWith("дж") && /^[дч]/.test(heard))) return false;
    return distance(h, n) <= (n.length >= 6 ? 1 : 0);   // короткое имя легко спутать с обычным словом
  }
  const FILLERS = new Set(["эй", "э", "ээ", "а", "ну", "так", "ок", "окей", "ok", "hey", "хей", "хэй", "слушай", "привет", "алло"]);
  // Сколько первых слов занимает обращение («Джарвис», «Эй, Джарвис»); -1 — обращения нет.
  // text и names — уже без знаков препинания и заглавных букв.
  function wakeWords(text, names) {
    const toks = text.split(" ").filter(Boolean);
    for (let skip = 0; skip <= 2 && skip < toks.length; skip++) {
      if (skip && !FILLERS.has(toks[skip - 1])) break;
      const words = (n) => (skip + n <= toks.length ? toks.slice(skip, skip + n).join(" ") : "");
      const size = (name) => name.split(" ").length;
      const exact = names.find((name) => words(size(name)) === name);
      if (exact) return skip + size(exact);
      // «Джарвиса», «Джарвису» — говорят о нём, а не с ним
      if (names.some((name) => words(size(name)).startsWith(name))) continue;
      const like = names.find((name) => words(size(name)) && soundsLike(words(size(name)), name));
      if (like) return skip + size(like);
      const split = names.find((name) => {               // имя, расслышанное в два слова: «джар вис»
        const two = words(size(name) + 1);
        return two && sound(two.replace(/ /g, "")) === sound(name.replace(/ /g, ""));
      });
      if (split) return skip + size(split) + 1;
    }
    return -1;
  }

  // Слово, с которого начинается просьба. После него и плохо расслышанное имя — обращение: «Джой, открой браузер».
  const COMMAND = new RegExp("^(?:(?:при)?откр(?:ой|ывай)|закр(?:ой|ывай)|запус(?:ти|кай)|включ(?:и|ай)|выключ(?:и|ай)|вруби|выруби|постав(?:ь|и)|" +
    "с?делай|сыграй|напомни|запомни|забудь|найди|поищи|покажи|скажи|подскажи|расскажи|объясни|переведи|напиши|запиши|создай|" +
    "удали|убери|добавь|прочитай|прочти|посчитай|сверни|разверни|останови|продолжи|переключи|проверь|посмотри|помоги|отправь|позвони|" +
    "выполни|установи|измени|сохрани|скачай|убавь|прибавь|увеличь|уменьши|громче|тише|погромче|потише|пауза|стоп|хватит|сколько|" +
    "какая|какой|какое|какие|кто|что|где|когда|почему|зачем|как|который|open|close|start|stop|play|show|what|how|find|set)$");
  // Настоящие имена и слова, похожие на «Джарвис», и то, как их пишет распознавание («Жарас» → «Жарст», «Жар»):
  // «Жарас, открой дверь» — это не ему.
  const NOT_NAME = /^(?:жар(?:а|ас|аст|асик|с|ст)?|женис|жорик|тарас|сервис|дарвин|дж[еиэ]нн?[иы]|джон|джек)$/;
  const POLITE = /^(?:ну что|ну как|доброе утро|добрый день|добрый вечер|будь добр|будь другом)(?= )/;
  // Имя расслышано плохо («Джой», «Чарльз», «Жалес»): начало похоже, отличий — не больше limit.
  function looksLike(heard, name, limit = 3) {
    if (heard.length < 3 || NOT_NAME.test(heard) || !/^[джчцшзт]/.test(heard)) return false;
    const n = sound(name);
    return n.length >= 6 && distance(sound(heard), n) <= limit;
  }

  // Обращение к Джарвису: просьба без имени ("" — только позвали) или null — говорят не с ним.
  // text — как расслышано, со знаками препинания, если они есть; names — нормализованные слова вызова.
  function address(text, names) {
    const src = String(text || "").toLowerCase().replace(/ё/g, "е"), original = String(text || "");
    const toks = [...src.matchAll(/[\p{L}\p{N}]+/gu)].map((m) => ({ w: m[0], from: m.index, to: m.index + m[0].length }));
    if (!toks.length || !names.length) return null;
    const line = toks.map((t) => t.w).join(" ");
    const tail = (n) => (n >= toks.length ? "" : original.slice(toks[n].from).trim());
    // 1. Имя в начале, перед ним — «эй», «слушай», «ну что», «доброе утро»…
    const n = wakeWords(line, names);
    if (n >= 0) return tail(n);
    const polite = POLITE.exec(line);
    if (polite) {
      const m = wakeWords(line.slice(polite[0].length + 1), names);
      if (m >= 0) return tail(m + 2) || original.slice(0, toks[1].to).trim();
    }
    // 2. Имя в середине или в конце, отделённое знаками: «Открой браузер, Джарвис», «Ну всё, Джарвис, спасибо».
    const marked = (a, b) => /[,.!?;:…—–]/.test(src.slice(a, b));
    for (let i = 1; i < toks.length; i++) {
      const t = toks[i], last = i === toks.length - 1;
      const exact = names.includes(t.w), asked = last && COMMAND.test(toks[0].w);
      const like = (x) => soundsLike(t.w, x) || (asked && looksLike(t.w, x));     // «Сделай потише, Джарльс»
      if (!exact && (names.some((x) => t.w.startsWith(x)) || !names.some(like))) continue;
      const before = marked(toks[i - 1].to, t.from), after = last || marked(t.to, toks[i + 1].from);
      // Распознавание браузера знаков не ставит: имя в самом конце просьбы — тоже обращение.
      if (!(before && after) && !(exact && asked)) continue;
      const head = original.slice(0, toks[i - 1].to).trim();
      return last ? head : `${head}, ${original.slice(toks[i + 1].from).trim()}`;
    }
    // 3. Одно слово, очень похожее на имя («Джалис.»), — позвали. «Завис» — не имя, а жалоба на компьютер.
    if (toks.length === 1 && /^[жчц]|^дж/.test(toks[0].w) && names.some((x) => looksLike(toks[0].w, x, 2))) return "";
    // 4. Имя расслышано плохо, но дальше — явная просьба.
    let k = 0;
    while (k < 2 && k < toks.length && FILLERS.has(toks[k].w)) k++;
    if (toks[k + 1] && COMMAND.test(toks[k + 1].w) && names.some((x) => looksLike(toks[k].w, x))) return tail(k + 1);
    return null;
  }

  // Из нескольких вариантов расслышанного (браузер даёт до пяти) — тот, где есть обращение; иначе первый.
  function pickHeard(variants, names) {
    const list = variants.filter((v) => String(v || "").trim());
    return list.find((v) => address(v, names) !== null) || list[0] || "";
  }

  // Как voice.guess_lang на сервере: больше половины букв кириллица — ru (kk, uk по особым буквам), латиница — en.
  function guessLang(text) {
    const letters = String(text || "").toLowerCase().match(/\p{L}/gu) || [];
    if (!letters.length) return "";
    const cyr = letters.filter((c) => (c >= "а" && c <= "я") || "ёіїєґәғқңөұүһ".includes(c)).length;
    if (cyr >= letters.length * 0.5) {
      if (letters.some((c) => "әғқңөұүһ".includes(c))) return "kk";
      if (letters.some((c) => "їєґ".includes(c))) return "uk";
      return "ru";
    }
    const lat = letters.filter((c) => c >= "a" && c <= "z").length;
    return lat >= letters.length * 0.5 ? "en" : "";
  }

  const BCP = { ru: "ru-RU", en: "en-US", uk: "uk-UA", kk: "kk-KZ" };
  const bcp47 = (lang) => BCP[lang] || "";

  const api = { rms, createVad, createBargeIn, wakeWords, address, pickHeard, isEcho, guessLang, bcp47, norm };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.VoiceLogic = api;
})(typeof window !== "undefined" ? window : globalThis);
