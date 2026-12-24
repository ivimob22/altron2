#!/usr/bin/env node
// Проверка логики голоса 2.0 (altron/web/voice-logic.js) без браузера и микрофона:
//   node tests/web/voice_logic_check.js
// Запускается и из pytest (tests/test_voice.py), если есть node.
"use strict";

const path = require("path");
const VL = require(path.join(__dirname, "..", "..", "altron", "web", "voice-logic.js"));

const results = [];
function check(name, ok, detail = "") {
  results.push({ name, ok: !!ok });
  console.log(`${ok ? "✅" : "❌"} ${name}${detail ? " — " + detail : ""}`);
}

// Поток уровней громкости: [уровень, миллисекунды] → события VAD.
function feed(vad, frames, opts) {
  const out = [];
  for (const [level, ms] of frames) {
    const r = vad.step(level, ms, opts);
    if (r.event) out.push(r.event);
  }
  return out;
}
const repeat = (level, ms, n) => Array.from({ length: n }, () => [level, ms]);

// 1. Обычная фраза: тишина → речь → пауза дольше silenceMs → конец.
{
  const vad = VL.createVad({ threshold: 0.02, silenceMs: 600, adaptive: false });
  const ev = feed(vad, [...repeat(0.005, 50, 10), ...repeat(0.1, 50, 20), ...repeat(0.004, 50, 14)]);
  check("VAD: начало и конец фразы", ev.join(",") === "start,end", ev.join(","));
}

// 2. Короткий щелчок — не фраза.
{
  const vad = VL.createVad({ threshold: 0.02, silenceMs: 300, adaptive: false });
  const ev = feed(vad, [[0.3, 50], ...repeat(0.001, 50, 8)]);
  check("VAD: щелчок отброшен", ev.join(",") === "start,drop", ev.join(","));
}

// 3. Гистерезис: тихий конец слова (чуть ниже порога) не обрывает фразу.
{
  const vad = VL.createVad({ threshold: 0.02, silenceMs: 400, adaptive: false });
  const ev = feed(vad, [...repeat(0.08, 50, 6), ...repeat(0.016, 50, 12), ...repeat(0.08, 50, 4), ...repeat(0.002, 50, 10)]);
  check("VAD: тихое окончание слова не обрывает фразу", ev.join(",") === "start,end", ev.join(","));
}

// 4. Шумная комната: фоновый шум 0.03 выше порога 0.015 — с подстройкой это не речь, а голос 0.2 — речь.
{
  const plain = VL.createVad({ threshold: 0.015, silenceMs: 500, adaptive: false });
  const evPlain = feed(plain, repeat(0.03, 50, 40));
  const vad = VL.createVad({ threshold: 0.015, silenceMs: 500, adaptive: true });
  // шум нарастает постепенно (включили вентилятор) — порог успевает подняться
  const ramp = Array.from({ length: 60 }, (_, i) => [0.004 + (0.026 * i) / 60, 50]);
  const evNoise = feed(vad, [...ramp, ...repeat(0.03, 50, 60)]);
  const thr = vad.state.threshold;
  const evVoice = feed(vad, [...repeat(0.2, 50, 10), ...repeat(0.03, 50, 14)]);
  check("VAD без подстройки принимает шум за речь", evPlain[0] === "start");
  check("VAD с подстройкой: шум не речь, порог поднялся", evNoise.length === 0 && thr > 0.06, `порог ${thr.toFixed(3)}`);
  check("VAD с подстройкой: голос в шуме слышен", evVoice.join(",") === "start,end", evVoice.join(","));
}

// 5. Перебивание: эхо своей речи (0.04) не перебивает, голос человека (0.25) ≥ 250 мс — перебивает.
{
  const b = VL.createBargeIn({ ratio: 2.5, holdMs: 250, minLevel: 0.015 });
  let fired = false;
  for (let i = 0; i < 80; i++) fired = b.step(0.03 + 0.01 * Math.sin(i), 50) || fired;
  check("Перебивание: эхо собственной речи не срабатывает", !fired, `эхо ${b.state.echo.toFixed(3)}`);
  let at = -1;
  for (let i = 0; i < 10; i++) if (b.step(0.25, 50) && at < 0) at = i;
  check("Перебивание: голос громче эха через ~250 мс", at >= 3 && at <= 5, `кадр ${at}`);
  const b2 = VL.createBargeIn({ ratio: 2.5, holdMs: 250, minLevel: 0.015 });
  let shortFired = false;
  for (const lv of [0.01, 0.3, 0.3, 0.01, 0.01, 0.01, 0.01]) shortFired = b2.step(lv, 50) || shortFired;
  check("Перебивание: короткий стук не срабатывает", !shortFired);
}

// 6. Эхо для браузерного распознавания.
{
  const said = "Сегодня в Москве плюс пять, облачно, без осадков.";
  check("Эхо: своя фраза узнана", VL.isEcho("сегодня в москве плюс пять", said));
  check("Эхо: просьба человека — не эхо", !VL.isEcho("стоп расскажи лучше про завтра", said));
  check("Эхо: пустое — эхо (не реагировать)", VL.isEcho("   ", said));
}

// 7. Язык.
{
  const cases = [["Привет, как дела?", "ru"], ["What is the weather today?", "en"], ["Їжак і ґанок", "uk"],
    ["Сәлеметсіз бе", "kk"], ["123", ""], ["Открой, пожалуйста, Claude Code", "ru"]];
  const bad = cases.filter(([t, want]) => VL.guessLang(t) !== want).map(([t, want]) => `${t}: ${VL.guessLang(t)} ≠ ${want}`);
  check("Язык текста как на сервере", !bad.length, bad.join("; "));
  check("Коды языков для голоса", VL.bcp47("en") === "en-US" && VL.bcp47("ru") === "ru-RU" && VL.bcp47("xx") === "");
}

// 8. Имя узнаётся по звучанию: так «Джарвис» пишут настоящие распознаватели. Число — сколько слов занимает обращение.
{
  const names = ["джарвис", "джервис", "жарвис", "jarvis"];      // список по умолчанию из config.py
  const cases = [["джарвис открой браузер", 1], ["джарвиз запусти дискорд", 1], ["джавис", 1], ["джорвис открой браузер", 1],
    ["джаровис открой ютуб", 1], ["дарвис открой", 1], ["jarvis open", 1], ["эй джарвис сколько времени", 2], ["э э джарвис сколько времени", 3],
    ["привет джарвис", 2], ["джар вис открой", 2],
    // обычная речь рядом с микрофоном — не обращение
    ["сервис не работает", -1], ["джарвиса я вчера видел", -1], ["фильм про джарвис", -1], ["чарльз пришёл", -1], ["дарвин писал", -1],
    ["открой браузер", -1], ["", -1]];
  const bad = cases.filter(([t, want]) => VL.wakeWords(t, names) !== want).map(([t, want]) => `«${t}»: ${VL.wakeWords(t, names)} ≠ ${want}`);
  check("Имя «Джарвис» по звучанию, обычные слова — нет", !bad.length, bad.join("; "));
  check("Короткое имя — только точно по звучанию", VL.wakeWords("каша готова", ["кеша"]) === -1 && VL.wakeWords("кеша привет", ["кеша"]) === 1);
  check("Имя из двух слов", VL.wakeWords("мой друг открой почту", ["мой друг"]) === 2 && VL.wakeWords("мой дом", ["мой друг"]) === -1);
}

// 9. Обращение целиком: что останется просьбой. Слева — то, что действительно пишут GigaAM, Vosk и браузер.
{
  const names = ["джарвис", "джервис", "жарвис", "jarvis"];
  const cases = [
    ["Джарвис, открой браузер.", "открой браузер."], ["Эй, Джарвис, включи музыку.", "включи музыку."], ["Джарвис!", ""],
    ["Эй-Джарвис, открой почту", "открой почту"], ["Привет, Джарвис", ""],
    ["Ну что, Джарвис, как дела?", "как дела?"], ["ну что джарвис как дела", "как дела"], ["Доброе утро, Джарвис!", "Доброе утро"],
    ["Открой браузер, Джарвис.", "Открой браузер"], ["открой браузер джарвис", "открой браузер"], ["Открой браузер, Жарис.", "Открой браузер"],
    ["Всё, Джарвис, спасибо.", "Всё, спасибо."],
    // имя расслышано плохо, но дальше явная просьба
    ["Джой, открой браузер.", "открой браузер."], ["Чарльз, открой YouTube.", "открой YouTube."], ["Жалес, сделай погромче", "сделай погромче"],
    ["Эй, Джас, какая завтра погода?", "какая завтра погода?"], ["Джалис.", ""], ["Делай потише, Джарльс.", "Делай потише"],
    // не ему
    ["Сервис не работает.", null], ["Сервис, открой дверь", null], ["Я вчера видел Джарвиса в кино.", null], ["Фильм про Джарвис смотрели?", null],
    ["Чарльз пришёл домой.", null], ["Жарас, открой дверь.", null], ["Жарст, открой окно", null], ["Джинни, закрой дверь.", null], ["Открой окно, Жарас.", null], ["Закрой дверь, Женя.", null], ["Женя, закрой окно.", null], ["Даша, включи свет.", null],
    ["Джон, открой окно.", null], ["Жаль, что ты не пришёл.", null], ["Завис.", null], ["Час.", null], ["Открой браузер.", null], ["Давай включи музыку", null], ["", null],
  ];
  const bad = cases.filter(([t, want]) => VL.address(t, names) !== want).map(([t, want]) => `«${t}»: ${JSON.stringify(VL.address(t, names))} ≠ ${JSON.stringify(want)}`);
  check("Обращение: просьба без имени, чужие фразы — нет", !bad.length, bad.join("; "));
  check("Своё короткое имя: похожие слова — не имя", VL.address("Маша, открой дверь", ["кеша"]) === null && VL.address("Кеша, открой дверь", ["кеша"]) === "открой дверь");
  check("Варианты распознавания: берётся тот, где есть имя",
    VL.pickHeard(["сервис открой браузер", "джарвис открой браузер"], names) === "джарвис открой браузер" &&
    VL.pickHeard(["мама пришла", "мама пришло"], names) === "мама пришла" && VL.pickHeard([], names) === "");
}

// 10. Тихий микрофон: голос тише обычного порога слышен в тихой комнате; без подстройки — порог как задан.
{
  const speech = [...repeat(0.001, 64, 60), ...repeat(0.008, 64, 15), ...repeat(0.001, 64, 20)];
  const ev = feed(VL.createVad({ threshold: 0.015, silenceMs: 900, adaptive: true }), speech);
  const fixed = feed(VL.createVad({ threshold: 0.015, silenceMs: 900, adaptive: false }), speech);
  check("VAD: тихий голос в тихой комнате слышен", ev.join(",") === "start,end" && !fixed.length, `${ev.join(",")} / ${fixed.join(",")}`);
}

// 11. Ровный гул громче порога с первой секунды: «фраза» должна кончиться сама, а голос поверх гула — быть слышен.
{
  const hum = (n) => Array.from({ length: n }, (_, i) => [0.03 + 0.003 * Math.sin(i * 1.7), 64]);
  const vad = VL.createVad({ threshold: 0.015, silenceMs: 900, adaptive: true });
  const first = feed(vad, hum(120)), idle = !vad.state.talking;
  const ev = feed(vad, [...repeat(0.2, 64, 15), ...hum(25)]);
  check("VAD: гул не держит фразу открытой", idle && first.length === 2, first.join(","));
  check("VAD: после гула голос слышен", ev.join(",") === "start,end", ev.join(","));
  // длинная речь с обычными паузами между словами — не гул
  const talk = Array.from({ length: 300 }, (_, i) => [i % 12 < 9 ? 0.1 : 0.006, 64]);
  const long = feed(VL.createVad({ threshold: 0.015, silenceMs: 900, adaptive: true }), talk);
  check("VAD: длинная речь не обрывается", long.join(",") === "start", long.join(","));
}

// 12. Громкость кадра.
check("RMS", Math.abs(VL.rms(new Float32Array([0.5, -0.5, 0.5, -0.5])) - 0.5) < 1e-6);

const failed = results.filter((r) => !r.ok);
console.log(`\nИтого: ${results.length - failed.length}/${results.length} пройдено`);
process.exit(failed.length ? 1 : 0);
