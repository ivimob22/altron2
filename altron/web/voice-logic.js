/* Голос 2.0 — чистая логика без браузерных API (её проверяет node: tests/web/voice_logic_check.js).
 *
 * createVad    — где начинается и кончается фраза: порог по громкости с подстройкой под шум комнаты
 *                и гистерезисом (начало — громче порога, конец — тише 0,7 порога), короткий щелчок — не фраза.
 * createBargeIn — перебивание: пока Джарвис говорит, микрофон слушает; голос заметно громче эха
 *                собственной речи держится ≥ holdMs — значит, человек перебивает.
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
  // threshold — чувствительность (ниже — чувствительнее); adaptive — поднимать порог в шумной комнате.
  function createVad(opts = {}) {
    const o = { threshold: 0.015, silenceMs: 900, adaptive: true, minVoicedMs: 250, maxPhraseMs: 55000,
                floorRatio: 2.5, ...opts };
    const s = { floor: o.threshold / 3, talking: false, silence: 0, voiced: 0, total: 0 };
    const thr = () => (o.adaptive ? Math.max(o.threshold, s.floor * o.floorRatio) : o.threshold);
    return {
      opts: o,
      get state() { return { ...s, threshold: thr() }; },
      reset() { s.talking = false; s.silence = 0; s.voiced = 0; s.total = 0; },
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
        const loud = level > t * 0.7;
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

  const api = { rms, createVad, createBargeIn, isEcho, guessLang, bcp47, norm };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.VoiceLogic = api;
})(typeof window !== "undefined" ? window : globalThis);
