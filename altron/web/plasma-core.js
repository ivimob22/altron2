/* PlasmaCore — «лицо» Джарвиса: живое голубое плазменное ядро с золотыми искрами (Variant A).
 *
 * Всё рисуется процедурно, без картинок и видео. Шейдер WebGL для каждой точки считает завихрённый шум
 * (fbm с искажением координат) на поверхности невидимой сферы — на ближней и дальней стороне, как в
 * полупрозрачном облаке, — и превращает его в светящиеся нити. Толще всего слой у края, поэтому середина
 * тёмная, а плазма собирается в кольцо. Шумовая таблица 256×256 считается при запуске из постоянного
 * зерна. Без WebGL (выключен, нет видеокарты, потерян контекст) то же ядро рисуется на canvas 2D
 * в малом разрешении.
 *
 * Состояния: idle, listening, processing, thinking, executing, speaking, error. Каждое — набор параметров
 * образа; при смене состояния все параметры плавно перетекают к новым (~0,7 с), поэтому переходы без рывков.
 * kick() — всплеск энергии: слово в озвучке, громкость голоса, новый кусок ответа.
 * Палитра (тема Джарвис или «Альтрон») при смене плавно перетекает; в «ошибке» трещины — цвета danger.
 *
 * Все ядра страницы рисует один цикл анимации и один контекст WebGL: каждое ядро рисуется в общий холст
 * и копируется в свой canvas. Скрытые ядра не рисуются, свёрнутое окно останавливает цикл, частота — 30
 * кадров в секунду (лаборатория может включить 60), а если кадры не успевают, разрешение снижается само.
 */
(() => {
  "use strict";

  const TAU = Math.PI * 2;
  const STORE_KEY = "altron.plasma";
  const MAX_PARTICLES = 1200;
  const DEFAULTS = Object.freeze({ density: 0.6, speed: 0.5, glow: 0.55, turbulence: 0.5, particles: 0.35, size: 0.6 });
  const reduced = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  // ---------- образы состояний ----------
  // ring — внутренний радиус светящегося слоя (больше — темнее середина), fil — резкость нитей,
  // freq — мелкость узора, fill — насколько плазма заполняет весь диск, ribbon — лента «S» (слушает),
  // wave — волна речи, crack — трещины, glitch — сбой, rim — кромка сферы, flare — горизонтальная вспышка,
  // pulse — кольцо-импульс (выполняет команду), gas — мягкий дым, dens — яркость плазмы, speed — скорость
  // течения, spin — вращение сферы, energy — базовая энергия, spread — разлёт частиц, pbright — их яркость.
  const LOOK_KEYS = ["ring", "fil", "freq", "fill", "ribbon", "wave", "crack", "glitch", "rim", "flare", "pulse",
    "gas", "dens", "speed", "spin", "energy", "spread", "pbright"];
  const L = Object.fromEntries(LOOK_KEYS.map((k, i) => [k, i]));
  const BASE = { ring: 0.8, fil: 2.4, freq: 1.5, fill: 0, ribbon: 0, wave: 0, crack: 0, glitch: 0, rim: 0.12,
    flare: 0, pulse: 0, gas: 0.6, dens: 1, speed: 1, spin: 1, energy: 0.3, spread: 0.12, pbright: 1 };
  const look = (o) => Float32Array.from(LOOK_KEYS, (k) => (k in o ? o[k] : BASE[k]));
  const LOOKS = {
    idle:       look({ ring: 0.8, fil: 3.0, freq: 1.3, gas: 0.45, dens: 0.9, speed: 0.55, spin: 0.55, energy: 0.28 }),
    listening:  look({ ring: 0.74, fil: 3.0, freq: 1.35, fill: 0.05, ribbon: 1, rim: 0.3, dens: 0.72, speed: 1.0,
                       spin: 0.8, energy: 0.5, spread: 0.02, pbright: 1.2 }),
    processing: look({ ring: 0.6, fil: 3.6, freq: 1.85, fill: 0.35, ribbon: 0.35, rim: 0.2, dens: 1.0, speed: 1.45,
                       spin: 1.7, energy: 0.6, gas: 0.45 }),
    thinking:   look({ ring: 0.45, fil: 4.6, freq: 2.35, fill: 0.85, rim: 0.18, gas: 0.4, dens: 1.2, speed: 1.55,
                       spin: 1.25, energy: 0.72, spread: 0.06, pbright: 1.3 }),
    executing:  look({ ring: 0.5, fil: 4.0, freq: 2.1, fill: 0.55, pulse: 1, rim: 0.25, gas: 0.4, dens: 1.05,
                       speed: 1.8, spin: 2.1, energy: 0.72, pbright: 1.3 }),
    speaking:   look({ ring: 0.76, fil: 3.0, freq: 1.4, fill: 0.05, wave: 1, flare: 1, rim: 0.32, dens: 0.72,
                       speed: 1.0, spin: 0.75, energy: 0.55, spread: 0.22 }),
    error:      look({ ring: 0.62, fil: 3.8, freq: 1.75, fill: 0.2, crack: 1, glitch: 1, rim: 0.22, flare: 0.3,
                       gas: 0.3, dens: 0.68, speed: 0.45, spin: 0.22, energy: 0.38, spread: 0.05, pbright: 0.6 }),
  };
  const STATES = Object.keys(LOOKS);

  // ---------- шумовая таблица ----------
  // R(x, y) = G(x + 37, y + 17): одна выборка текстуры даёт два соседних слоя объёмного шума.
  // B и A — независимые случайные числа (сбой, трещины, дизеринг).
  function makeNoise(seed) {
    let s = seed >>> 0 || 1;
    const rnd = () => { s ^= s << 13; s >>>= 0; s ^= s >>> 17; s ^= s << 5; s >>>= 0; return s / 4294967296; };
    const N = 256;
    const g = new Uint8Array(N * N), b = new Uint8Array(N * N), a = new Uint8Array(N * N);
    for (let i = 0; i < N * N; i++) { g[i] = (rnd() * 256) | 0; b[i] = (rnd() * 256) | 0; a[i] = (rnd() * 256) | 0; }
    const rgba = new Uint8Array(N * N * 4);
    const R = new Float32Array(N * N), G = new Float32Array(N * N), B = new Float32Array(N * N), A = new Float32Array(N * N);
    for (let y = 0; y < N; y++) {
      for (let x = 0; x < N; x++) {
        const i = y * N + x;
        const j = ((y + 17) & 255) * N + ((x + 37) & 255);
        rgba[i * 4] = g[j]; rgba[i * 4 + 1] = g[i]; rgba[i * 4 + 2] = b[i]; rgba[i * 4 + 3] = a[i];
        R[i] = g[j] / 255; G[i] = g[i] / 255; B[i] = b[i] / 255; A[i] = a[i] / 255;
      }
    }
    return { rgba, R, G, B, A };
  }
  const NOISE = makeNoise(0x41a7c3);

  // Тот же шум на JS — для рисования без WebGL. Совпадает с noise() в шейдере.
  function noise3(x, y, z) {
    const ix = Math.floor(x), iy = Math.floor(y), iz = Math.floor(z);
    let fx = x - ix, fy = y - iy, fz = z - iz;
    fx = fx * fx * (3 - 2 * fx); fy = fy * fy * (3 - 2 * fy); fz = fz * fz * (3 - 2 * fz);
    const ux = (ix + 37 * iz) & 255, uy = (iy + 17 * iz) & 255;
    const ux1 = (ux + 1) & 255, uy1 = (uy + 1) & 255;
    const i00 = uy * 256 + ux, i10 = uy * 256 + ux1, i01 = uy1 * 256 + ux, i11 = uy1 * 256 + ux1;
    const { R, G } = NOISE;
    const g0 = G[i00] + (G[i10] - G[i00]) * fx, g1 = G[i01] + (G[i11] - G[i01]) * fx;
    const r0 = R[i00] + (R[i10] - R[i00]) * fx, r1 = R[i01] + (R[i11] - R[i01]) * fx;
    const gv = g0 + (g1 - g0) * fy, rv = r0 + (r1 - r0) * fy;
    return gv + (rv - gv) * fz;
  }
  function fbm(x, y, z, oct) {
    let s = 0, a = 0.5, n = 0;
    for (let i = 0; i < oct; i++) {
      s += a * noise3(x, y, z); n += a;
      x = x * 2.03 + 19.1; y = y * 2.03 + 7.3; z = z * 2.03 + 3.7; a *= 0.5;
    }
    return s / n;
  }
  const hashB = (x, y) => NOISE.B[((y & 255) << 8) | (x & 255)];

  // ---------- шейдеры ----------
  const VS_QUAD = `
attribute vec2 aPos;
void main() { gl_Position = vec4(aPos, 0.0, 1.0); }`;

  const FS_PLASMA = `
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform sampler2D uNoise;
uniform vec2 uRes;      // размер области, пикселей
uniform float uRadius;  // радиус сферы в долях половины меньшей стороны
uniform mat3 uRot;      // поворот сферы
uniform vec4 uPhase;    // x течение, y завихрения, z волна речи, w поворот ленты (все — углы 0..2π)
uniform vec4 uA;        // ring, fil, freq, fill
uniform vec4 uB;        // ribbon, wave, crack, glitch
uniform vec4 uC;        // rim, flare, pulse, gas
uniform vec4 uU;        // плотность, свечение, турбулентность, энергия
uniform vec4 uM;        // фаза импульса 0..1, зерно сбоя, мерцание, число октав
uniform vec3 uCol1;     // цвет плазмы
uniform vec3 uCol2;     // цвет самых ярких мест
uniform vec3 uCol3;     // цвет ореола
uniform vec4 uDanger;   // цвет ошибки и его доля (0 — нет ошибки): красные трещины и лёгкий оттенок

float tex1(vec2 c) { return texture2D(uNoise, (mod(c, 256.0) + 0.5) / 256.0).b; }
vec2 tex2(vec2 c) { return texture2D(uNoise, (mod(c, 256.0) + 0.5) / 256.0).ba; }

float noise(vec3 x) {
  vec3 i = floor(x);
  vec3 f = fract(x);
  f = f * f * (3.0 - 2.0 * f);
  vec2 uv = mod(i.xy + vec2(37.0, 17.0) * i.z, 256.0) + f.xy;
  vec2 rg = texture2D(uNoise, (uv + 0.5) / 256.0).yx;
  return mix(rg.x, rg.y, f.z);
}

float fbm(vec3 p, float oct) {
  float s = 0.0, a = 0.5, n = 0.0;
  for (int i = 0; i < 5; i++) {
    if (float(i) >= oct) break;
    s += a * noise(p);
    n += a;
    p = p * 2.03 + vec3(19.1, 7.3, 3.7);
    a *= 0.5;
  }
  return s / n;
}

float fbm3(vec3 p) {
  return (noise(p) * 0.5 + noise(p * 2.03 + vec3(19.1, 7.3, 3.7)) * 0.25
        + noise(p * 4.12 + vec3(3.2, 41.0, 8.1)) * 0.125) / 0.875;
}

// Плазма в точке сферы: n — плавный шум, f — нити (гребни шума после искажения координат).
void field(vec3 s, out float n, out float f) {
  vec3 q = s * uA.z;
  vec3 dw = vec3(cos(uPhase.y), sin(uPhase.y), 0.5 * cos(2.0 * uPhase.y)) * 3.0;
  float w1 = fbm3(q + dw);
  float w2 = fbm3(q.zxy - dw + vec3(5.2, 1.3, 2.8));
  q += vec3(w1 - 0.5, w2 - 0.5, w1 - w2) * (uU.z * 2.6);
  vec3 df = vec3(sin(uPhase.x), cos(uPhase.x), 0.5 * sin(2.0 * uPhase.x)) * 4.0;
  n = fbm(q + df, uM.w);
  float rid = clamp(1.0 - abs(n - 0.5) * 6.5, 0.0, 1.0);
  f = pow(rid, uA.y);
}

// Трещины: расстояние до границы ячеек Вороного (≈0 на границе).
float crack(vec2 x) {
  vec2 n = floor(x);
  vec2 f = fract(x);
  float d1 = 8.0, d2 = 8.0;
  for (int j = -1; j <= 1; j++) {
    for (int i = -1; i <= 1; i++) {
      vec2 g = vec2(float(i), float(j));
      vec2 o = tex2(n + g + vec2(91.0, 53.0));
      vec2 r = g + o - f;
      float d = dot(r, r);
      if (d < d1) { d2 = d1; d1 = d; } else if (d < d2) { d2 = d; }
    }
  }
  return sqrt(d2) - sqrt(d1);
}

void main() {
  float unit = 0.5 * min(uRes.x, uRes.y) * uRadius;   // пикселей на радиус сферы
  vec2 frag = gl_FragCoord.xy;
  float glitch = uB.w;
  float row = 0.0, shifted = 0.0, bh = 1.0;
  if (glitch > 0.01) {                                   // сбой: часть горизонтальных полос сдвигается
    bh = max(2.0, unit * 0.045);
    row = floor(frag.y / bh);
    shifted = step(1.0 - 0.13 * glitch, tex1(vec2(row, uM.y)));
    frag.x += shifted * (tex1(vec2(row + 13.0, uM.y + 7.0)) - 0.5) * unit * 0.25 * glitch;
  }
  vec2 p = (frag - 0.5 * uRes) / unit;
  float r = length(p);
  float energy = uU.w;
  float dens = uU.x;
  float I = 0.0;
  float nf = 0.5, ff = 0.0;
  float Ic = 0.0;                                        // доля трещин — их цвет красный

  if (r < 1.0) {
    float z = sqrt(1.0 - r * r);
    float nb, fb;
    field(uRot * vec3(p, z), nf, ff);
    field(uRot * vec3(p, -z), nb, fb);
    // длина пути луча через светящийся слой между радиусами ring и 1: у края — толще, в середине — тонко
    float a = uA.x;
    float shell = (z - sqrt(max(a * a - r * r, 0.0))) / sqrt(max(1.0 - a * a, 0.01));
    float disc = smoothstep(1.0, 0.7, r) * 0.85;
    float w = mix(shell, disc, uA.w);
    float gas = smoothstep(0.45, 0.8, nf) + 0.5 * smoothstep(0.45, 0.8, nb);
    I += w * dens * ((ff + 0.55 * fb) * 1.35 + gas * uC.w * 0.45);

    if (uB.x > 0.01) {                                   // слушает: лента «S» через середину
      float c = cos(uPhase.w), s = sin(uPhase.w);
      vec2 q = vec2(c * p.x - s * p.y, s * p.x + c * p.y);
      float amp = 0.4 + 0.12 * energy;
      float bend = (nf - 0.5) * 0.6 * (0.4 + uU.z);
      float d1 = q.y - amp * sin(q.x * 3.1416) + bend;
      float d2 = q.y + amp * 0.55 * sin(q.x * 3.1416 + 0.9) - bend;
      float wid = 0.085 + 0.05 * energy;
      float rib = exp(-d1 * d1 / (wid * wid)) + 0.45 * exp(-d2 * d2 / (wid * wid * 1.8));
      I += uB.x * rib * smoothstep(1.0, 0.72, r) * (0.75 + 0.8 * ff) * 1.6;
    }
    if (uB.y > 0.01) {                                   // говорит: волна через экватор, размах — от голоса
      float env = 1.0 - smoothstep(0.45, 1.0, abs(p.x));
      float A = 0.05 + 0.3 * energy;
      float y0 = (A * sin(p.x * 4.0 - uPhase.z) + 0.35 * A * sin(p.x * 9.0 + 2.0 * uPhase.z)) * env;
      float d = p.y - y0 + (nf - 0.5) * 0.12;
      float wid = 0.045 + 0.05 * energy;
      float wv = exp(-d * d / (wid * wid)) + 0.35 * exp(-(p.y + y0 * 0.6) * (p.y + y0 * 0.6) / (wid * wid * 3.0));
      I += uB.y * wv * smoothstep(1.0, 0.8, r) * (0.8 + 0.6 * ff) * 1.8;
    }
    if (uB.z > 0.01) {                                   // ошибка: трещины по сфере
      vec2 cu = p * (1.0 + 0.7 * (1.0 - z)) * 1.05 + vec2(3.1, 7.7) + (vec2(nf, nb) - 0.5) * 0.35;
      float cd = crack(cu);
      float px = 1.6 / unit;
      float line = smoothstep(px * 2.0, 0.0, cd);
      Ic = uB.z * (line * 1.05 + exp(-cd * 12.0) * 0.25) * smoothstep(1.0, 0.9, r) * (0.35 + nf);
      I += Ic;
    }
    // кромка невидимой сферы — неровная, как край облака
    I += uC.x * exp(-(r - 0.975) * (r - 0.975) / 0.0009) * (0.3 + 0.9 * ff);
  }

  if (r > 0.8 && r < 2.0) {                              // дымные нити за границей сферы — клочьями
    vec3 o = uRot * vec3(p * 1.25, 0.6);
    vec3 off = vec3(cos(uPhase.y), sin(uPhase.y), sin(uPhase.x)) * 2.0;
    float wn = fbm(o * uA.z + off, min(uM.w, 4.0));
    float wr = clamp(1.0 - abs(wn - 0.5) * 7.0, 0.0, 1.0);
    float clump = smoothstep(0.42, 0.62, noise(o * 0.9 - off + 11.0));
    float fall = exp(-max(r - 0.97, 0.0) * (7.5 - 3.5 * uU.z)) * smoothstep(0.8, 0.98, r);
    I += wr * wr * wr * fall * clump * dens * (0.5 + 0.7 * uU.z);
  }
  if (uC.z > 0.01) {                                     // выполняет команду: кольцо расходится от центра
    float rp = uM.x * 1.5;
    I += uC.z * exp(-(r - rp) * (r - rp) / 0.002) * (1.0 - uM.x) * (0.4 + nf) * 0.9;
  }
  float lines = 0.0;                                     // горизонтальные линии: им можно до краёв холста
  if (uC.y > 0.01) {                                     // горизонтальная вспышка по экватору
    float th = max(1.4 / unit, 0.006);
    float fl = exp(-abs(p.y) / th) * exp(-abs(p.x) * 0.75) * smoothstep(0.55, 1.0, abs(p.x));
    lines += uC.y * (0.3 + energy) * fl * 1.5;
  }
  if (glitch > 0.01) {                                   // тонкие горизонтальные полосы сбоя
    float edge = step(fract(frag.y / bh), 1.2 / bh);
    lines += glitch * shifted * edge * smoothstep(2.0, 0.9, abs(p.x)) * 0.6 * tex1(vec2(row + 5.0, uM.y));
  }

  // мягкий ореол
  float H = uU.y * (0.5 * exp(-max(r - 1.0, 0.0) * 2.8) * smoothstep(0.2, 1.0, r)
                    + 0.1 * (1.0 - smoothstep(0.0, 1.0, r))) * (0.6 + 0.6 * energy);

  // Без обрезанных краёв: круглое (плазма, клочья, ореол) гаснет по кругу, вписанному в холст, —
  // иначе ореол на квадратном холсте выглядит квадратом; горизонтальные линии — у краёв холста.
  vec2 e = min(gl_FragCoord.xy, uRes - gl_FragCoord.xy) / (0.5 * min(uRes.x, uRes.y));
  float rc = length(gl_FragCoord.xy - 0.5 * uRes) / (0.5 * min(uRes.x, uRes.y));
  float disk = 1.0 - smoothstep(0.7, 1.0, rc);
  I = (I * disk + lines * smoothstep(0.0, 0.22, min(e.x, e.y))) * uM.z;
  Ic *= disk * uM.z;
  H *= disk * uM.z;

  // цвета палитры (Джарвис: голубая плазма, золотистые самые яркие места, синий ореол)
  vec3 c1 = mix(uCol1, uDanger.rgb, uDanger.a * 0.22);
  vec3 col = c1 * max(I - Ic, 0.0) + uDanger.rgb * Ic * 1.25
           + uCol2 * max(I - 0.8, 0.0) * max(I - 0.8, 0.0) * 0.6
           + mix(uCol3, uDanger.rgb * 0.45, uDanger.a * 0.3) * H;
  col = 1.0 - exp(-col * 1.4);
  col = max(col + (tex1(floor(gl_FragCoord.xy)) - 0.5) / 255.0 * step(0.004, I + H), 0.0);  // без полос в ореоле
  gl_FragColor = vec4(col, max(col.r, max(col.g, col.b)));
}`;

  const VS_PART = `
attribute vec4 aSeed;   // xyz — направление (единичный вектор), w — случайное 0..1
attribute vec2 aRnd;    // ещё два случайных 0..1
uniform mat3 uRot;
uniform vec2 uRes;
uniform float uRadius;
uniform vec4 uP;        // x фаза движения, y фаза мерцания (углы), z размер точки, w энергия
uniform vec4 uP2;       // x разлёт, y яркость
uniform vec3 uSpark;    // цвет искр
varying float vA;
void main() {
  float k = 1.0 + floor(aSeed.w * 3.0);          // целое число оборотов за цикл фазы — движение без скачков
  float ang = uP.x * k + aRnd.x * 6.2832;
  float c = cos(ang), s = sin(ang);
  vec3 d = vec3(c * aSeed.x + s * aSeed.z, aSeed.y, -s * aSeed.x + c * aSeed.z);
  float life = 0.5 + 0.5 * sin(uP.y * (1.0 + floor(aRnd.y * 4.0)) + aRnd.y * 40.0);
  float rad = 0.6 + 0.4 * aRnd.y + uP2.x * (0.3 + 0.7 * aRnd.x) * life;
  vec3 v = uRot * (d * rad);
  float unit = 0.5 * min(uRes.x, uRes.y) * uRadius;
  gl_Position = vec4(v.xy * unit / (0.5 * uRes), 0.0, 1.0);
  float depth = v.z * 0.5 + 0.5;
  gl_PointSize = uP.z * (0.55 + 0.75 * depth) * (0.6 + 0.8 * aRnd.x);
  vA = life * life * (0.2 + 0.8 * depth) * uP2.y * (0.6 + 0.6 * uP.w) * exp(-max(rad - 1.0, 0.0) * 3.0);
}`;

  const FS_PART = `
precision mediump float;
uniform vec3 uSpark;
varying float vA;
void main() {
  vec2 d = gl_PointCoord - 0.5;
  float a = exp(-dot(d, d) * 18.0) * vA;
  gl_FragColor = vec4(uSpark * a, a);   // искры (у Джарвиса — золотые)
}`;

  // ---------- общие настройки ----------
  function loadParams() {
    const out = { ...DEFAULTS };
    try {
      const saved = JSON.parse(localStorage.getItem(STORE_KEY) || "null");
      if (saved && typeof saved === "object") {
        for (const k of Object.keys(DEFAULTS)) {
          if (typeof saved[k] === "number" && Number.isFinite(saved[k])) out[k] = clamp(saved[k], 0, 1);
        }
      }
    } catch { /* повреждённые настройки — берём обычные */ }
    return out;
  }

  const shared = { state: "idle", impulse: 0, params: loadParams(), renderer: "auto", fps: 30, adaptive: true, scale: 1,
                   palette: "jarvis" };
  // Палитры ядра: plasma — плазма, hot — самые яркие места, halo — ореол, spark — искры.
  // Джарвис — голубое ядро с золотыми искрами (по умолчанию); «Альтрон» — красное на графите.
  // danger — цвет трещин в состоянии «ошибка» (у Джарвиса красный, у «Альтрона» раскалённо-оранжевый).
  const PALETTES = {
    jarvis: { plasma: [0.05, 0.5, 1.0], hot: [0.95, 0.75, 0.35], halo: [0.0, 0.14, 0.6], spark: [1.0, 0.72, 0.18],
              danger: [1.0, 0.14, 0.2] },
    altron: { plasma: [1.0, 0.1, 0.07], hot: [1.0, 0.78, 0.55], halo: [0.5, 0.0, 0.03], spark: [1.0, 0.36, 0.2],
              danger: [1.0, 0.62, 0.3] },
  };
  const PAL_KEYS = ["plasma", "hot", "halo", "spark", "danger"];
  // Текущие цвета: при смене темы они плавно перетекают к новой палитре (~0,6 с), а не прыгают.
  const copyPal = (p) => Object.fromEntries(PAL_KEYS.map((k) => [k, p[k].slice()]));
  shared.col = copyPal(PALETTES.jarvis);
  const pal = () => shared.col;
  function blendPalette(k) {
    const target = PALETTES[shared.palette] || PALETTES.jarvis;
    let left = 0;
    for (const key of PAL_KEYS) {
      const c = shared.col[key], t = target[key];
      for (let i = 0; i < 3; i++) { c[i] += (t[i] - c[i]) * k; left = Math.max(left, Math.abs(t[i] - c[i])); }
    }
    if (left < 0.002) shared.col = copyPal(target);
  }
  const speedMul = (s) => Math.pow(2, (s - 0.5) * 3);           // 0 → ×0,35; 0,5 → ×1; 1 → ×2,8
  const cores = [];

  // Частицы: одни и те же для всех ядер.
  const PARTICLES = (() => {
    let s = 0x2f6e2b1;
    const rnd = () => { s ^= s << 13; s >>>= 0; s ^= s >>> 17; s ^= s << 5; s >>>= 0; return s / 4294967296; };
    const data = new Float32Array(MAX_PARTICLES * 6);
    for (let i = 0; i < MAX_PARTICLES; i++) {
      const y = rnd() * 2 - 1, t = rnd() * TAU, r = Math.sqrt(1 - y * y);
      data.set([Math.cos(t) * r, y, Math.sin(t) * r, rnd(), rnd(), rnd()], i * 6);
    }
    return data;
  })();

  // ---------- WebGL: у каждого видимого ядра свой холст ----------
  // Кадр рисуется прямо в canvas ядра — без копирования через процессор. Контекст создаётся, когда ядро
  // впервые видно, и отдаётся, если ядро долго скрыто: живых контекстов столько же, сколько видимых ядер.
  let glLive = 0;
  const GL_ATTRS = { alpha: true, premultipliedAlpha: true, antialias: false, depth: false, stencil: false,
    preserveDrawingBuffer: false, powerPreference: "default" };

  function getGL(canvas, caveat) {
    const attrs = { ...GL_ATTRS, failIfMajorPerformanceCaveat: caveat };
    return canvas.getContext("webgl", attrs) || canvas.getContext("experimental-webgl", attrs);
  }

  // Почему нет WebGL: выключен совсем или есть только программный (без видеокарты) — для лаборатории.
  function whyNoGL() {
    const c = document.createElement("canvas");
    const gl = getGL(c, false);
    if (!gl) return "WebGL выключен или недоступен";
    const ext = gl.getExtension("WEBGL_lose_context");
    if (ext) ext.loseContext();
    return "WebGL только программный, без видеокарты";
  }

  class GLRenderer {
    constructor(canvas, force, onLost) {
      const gl = getGL(canvas, !force);
      if (!gl) throw new Error(whyNoGL());
      this.canvas = canvas;
      this.gl = gl;
      this.lost = false;
      this.objects = 0;
      this.onLost = (e) => { e.preventDefault(); this.lost = true; onLost(); };
      canvas.addEventListener("webglcontextlost", this.onLost, false);
      try { this.init(); } catch (err) { this.destroy(); throw err; }
      glLive++;
    }

    compile(vs, fs, attribs) {
      const { gl } = this;
      const make = (type, src) => {
        const sh = gl.createShader(type);
        gl.shaderSource(sh, src);
        gl.compileShader(sh);
        if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS) && !gl.isContextLost()) {
          const log = gl.getShaderInfoLog(sh);
          gl.deleteShader(sh);
          throw new Error("шейдер не собрался: " + log);
        }
        return sh;
      };
      const v = make(gl.VERTEX_SHADER, vs), f = make(gl.FRAGMENT_SHADER, fs);
      const prog = gl.createProgram();
      gl.attachShader(prog, v); gl.attachShader(prog, f);
      attribs.forEach((name, i) => gl.bindAttribLocation(prog, i, name));
      gl.linkProgram(prog);
      gl.deleteShader(v); gl.deleteShader(f);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS) && !gl.isContextLost()) {
        const log = gl.getProgramInfoLog(prog);
        gl.deleteProgram(prog);
        throw new Error("программа не собралась: " + log);
      }
      this.objects++;
      const n = gl.getProgramParameter(prog, gl.ACTIVE_UNIFORMS) || 0;
      const u = {};
      for (let i = 0; i < n; i++) {
        const info = gl.getActiveUniform(prog, i);
        u[info.name] = gl.getUniformLocation(prog, info.name);
      }
      return { prog, u };
    }

    init() {
      const { gl } = this;
      this.plasma = this.compile(VS_QUAD, FS_PLASMA, ["aPos"]);
      this.parts = this.compile(VS_PART, FS_PART, ["aSeed", "aRnd"]);
      this.quad = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, this.quad);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);  // один треугольник на весь кадр
      this.seeds = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, this.seeds);
      gl.bufferData(gl.ARRAY_BUFFER, PARTICLES, gl.STATIC_DRAW);
      this.tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, this.tex);
      gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
      gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 256, 256, 0, gl.RGBA, gl.UNSIGNED_BYTE, NOISE.rgba);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.REPEAT);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.REPEAT);
      this.objects += 3;
      const range = gl.getParameter(gl.ALIASED_POINT_SIZE_RANGE);
      this.maxPoint = range ? range[1] : 32;
      const hp = gl.getShaderPrecisionFormat && gl.getShaderPrecisionFormat(gl.FRAGMENT_SHADER, gl.HIGH_FLOAT);
      this.precision = hp && hp.precision > 0 ? "highp" : "mediump";
      gl.disable(gl.DEPTH_TEST);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, this.tex);
    }

    render(core) {
      const { gl } = this;
      const { w, h } = core;
      gl.viewport(0, 0, w, h);
      gl.disable(gl.BLEND);

      const P = shared.params, cur = core.cur, ph = core.ph;
      const u = this.plasma.u;
      gl.useProgram(this.plasma.prog);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.quad);
      gl.enableVertexAttribArray(0);
      gl.disableVertexAttribArray(1);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      gl.uniform1i(u.uNoise, 0);
      gl.uniform2f(u.uRes, w, h);
      gl.uniform1f(u.uRadius, core.radius);
      gl.uniformMatrix3fv(u.uRot, false, core.rot);
      gl.uniform4f(u.uPhase, ph.flow, ph.warp, ph.wave, ph.ribbon);
      gl.uniform4f(u.uA, cur[L.ring], cur[L.fil], cur[L.freq], cur[L.fill]);
      gl.uniform4f(u.uB, cur[L.ribbon], cur[L.wave], cur[L.crack], cur[L.glitch]);
      gl.uniform4f(u.uC, cur[L.rim], cur[L.flare], cur[L.pulse], cur[L.gas]);
      gl.uniform4f(u.uU, core.density(), core.glow(), core.turbulence(), core.energy);
      gl.uniform4f(u.uM, ph.pulse, core.seed, core.flicker, core.octaves);
      const pc = pal();
      gl.uniform3f(u.uCol1, pc.plasma[0], pc.plasma[1], pc.plasma[2]);
      gl.uniform3f(u.uCol2, pc.hot[0], pc.hot[1], pc.hot[2]);
      gl.uniform3f(u.uCol3, pc.halo[0], pc.halo[1], pc.halo[2]);
      gl.uniform4f(u.uDanger, pc.danger[0], pc.danger[1], pc.danger[2], cur[L.crack]);
      gl.drawArrays(gl.TRIANGLES, 0, 3);

      const n = core.particleCount();
      if (n > 0) {
        const v = this.parts.u;
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.ONE, gl.ONE);
        gl.useProgram(this.parts.prog);
        gl.bindBuffer(gl.ARRAY_BUFFER, this.seeds);
        gl.enableVertexAttribArray(1);
        gl.vertexAttribPointer(0, 4, gl.FLOAT, false, 24, 0);
        gl.vertexAttribPointer(1, 2, gl.FLOAT, false, 24, 16);
        gl.uniformMatrix3fv(v.uRot, false, core.rot);
        gl.uniform2f(v.uRes, w, h);
        gl.uniform1f(v.uRadius, core.radius);
        gl.uniform4f(v.uP, ph.part, ph.flick, Math.min(this.maxPoint, core.pointSize()), core.energy);
        gl.uniform4f(v.uP2, core.spread(), cur[L.pbright] * core.flicker, 0, 0);
        const S = pal().spark;
        gl.uniform3f(v.uSpark, S[0], S[1], S[2]);
        gl.drawArrays(gl.POINTS, 0, n);
      }
    }

    destroy() {
      const { gl, canvas } = this;
      canvas.removeEventListener("webglcontextlost", this.onLost);
      if (!gl.isContextLost()) {
        if (this.plasma) gl.deleteProgram(this.plasma.prog);
        if (this.parts) gl.deleteProgram(this.parts.prog);
        if (this.quad) gl.deleteBuffer(this.quad);
        if (this.seeds) gl.deleteBuffer(this.seeds);
        if (this.tex) gl.deleteTexture(this.tex);
        const ext = gl.getExtension("WEBGL_lose_context");
        if (ext) ext.loseContext();                         // видеопамять отдаётся сразу, а не при сборке мусора
      }
      if (this.objects) glLive--;
      this.objects = 0;
    }
  }

  // ---------- canvas 2D: то же ядро без WebGL ----------
  let sprite = null, spritePalette = "";
  function particleSprite() {
    const key = pal().spark.map((v) => Math.round(v * 24)).join(",");   // новый спрайт — только когда цвет заметно сменился
    if (sprite && spritePalette === key) return sprite;
    spritePalette = key;
    sprite = document.createElement("canvas");
    sprite.width = sprite.height = 32;
    const c = sprite.getContext("2d");
    const g = c.createRadialGradient(16, 16, 0, 16, 16, 16);
    const [sr, sg, sb] = pal().spark.map((v) => Math.round(v * 255));
    const lift = (v, k) => Math.min(255, Math.round(v + (255 - v) * k));
    g.addColorStop(0, `rgba(${lift(sr, 0.3)},${lift(sg, 0.3)},${lift(sb, 0.3)},1)`);
    g.addColorStop(0.35, `rgba(${sr},${sg},${sb},0.45)`); g.addColorStop(1, `rgba(${sr},${sg},${sb},0)`);
    c.fillStyle = g;
    c.fillRect(0, 0, 32, 32);
    return sprite;
  }

  function smooth(a, b, x) { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); }

  function crack2d(x, y) {
    const nx = Math.floor(x), ny = Math.floor(y), fx = x - nx, fy = y - ny;
    let d1 = 8, d2 = 8;
    for (let j = -1; j <= 1; j++) {
      for (let i = -1; i <= 1; i++) {
        const idx = (((ny + j + 53) & 255) << 8) | ((nx + i + 91) & 255);
        const rx = i + NOISE.B[idx] - fx, ry = j + NOISE.A[idx] - fy;
        const d = rx * rx + ry * ry;
        if (d < d1) { d2 = d1; d1 = d; } else if (d < d2) d2 = d;
      }
    }
    return Math.sqrt(d2) - Math.sqrt(d1);
  }

  // Плазма в точке сферы для canvas 2D (как field() в шейдере, но с меньшим числом октав).
  // Результат — в fieldN и fieldF, чтобы не создавать объекты на каждую точку.
  let fieldN = 0, fieldF = 0;
  function field2d(m, sx, sy, sz, freq, turb, filPow, dw, df) {
    const x = m[0] * sx + m[3] * sy + m[6] * sz, y = m[1] * sx + m[4] * sy + m[7] * sz, z = m[2] * sx + m[5] * sy + m[8] * sz;
    let qx = x * freq, qy = y * freq, qz = z * freq;
    const w1 = fbm(qx + dw[0], qy + dw[1], qz + dw[2], 2);
    const w2 = fbm(qz - dw[0] + 5.2, qx - dw[1] + 1.3, qy - dw[2] + 2.8, 2);
    const k = turb * 2.6;
    qx += (w1 - 0.5) * k; qy += (w2 - 0.5) * k; qz += (w1 - w2) * k;
    fieldN = fbm(qx + df[0], qy + df[1], qz + df[2], 3);
    fieldF = Math.pow(clamp(1 - Math.abs(fieldN - 0.5) * 6.5, 0, 1), filPow);
  }

  function render2d(core) {
    const cur = core.cur, ph = core.ph;
    const { w, h } = core;
    // считаем в малом разрешении и растягиваем: плазма мягкая, а процессору так в десятки раз легче
    const budget = core.small ? 1200 : core.quality === "low" ? 4000 : core.quality === "medium" ? 3600 : 12000;
    const k = Math.min(1, Math.sqrt(budget / (w * h)));
    const bw = Math.max(16, Math.round(w * k)), bh = Math.max(16, Math.round(h * k));
    let buf = core.buf2d;
    if (!buf || buf.w !== bw || buf.h !== bh) {
      const c = document.createElement("canvas");
      c.width = bw; c.height = bh;
      const cx = c.getContext("2d");
      buf = core.buf2d = { w: bw, h: bh, canvas: c, ctx: cx, img: cx.createImageData(bw, bh) };
    }
    const px = buf.img.data;
    const unit = 0.5 * Math.min(bw, bh) * core.radius;
    const m = core.rot;
    const dens = core.density(), glow = core.glow(), turb = core.turbulence(), energy = core.energy;
    const freq = cur[L.freq], ring = cur[L.ring], fill = cur[L.fill], filPow = cur[L.fil];
    const ribbon = cur[L.ribbon], wave = cur[L.wave], crk = cur[L.crack], glitch = cur[L.glitch];
    const rim = cur[L.rim], flare = cur[L.flare], pulse = cur[L.pulse], gasK = cur[L.gas];
    const dw = [Math.cos(ph.warp) * 3, Math.sin(ph.warp) * 3, 1.5 * Math.cos(2 * ph.warp)];
    const df = [Math.sin(ph.flow) * 4, Math.cos(ph.flow) * 4, 2 * Math.sin(2 * ph.flow)];
    const rc = Math.cos(ph.ribbon), rs = Math.sin(ph.ribbon);
    const ring2 = ring * ring, ringN = Math.sqrt(Math.max(1 - ring2, 0.01));
    const minSide = Math.min(bw, bh);
    const bandH = Math.max(1, unit * 0.045);
    const P = pal(), C2 = P.hot, D = P.danger;
    const dA = crk;                                       // доля цвета ошибки — как в шейдере
    const C1 = [0, 1, 2].map((i) => P.plasma[i] + (D[i] - P.plasma[i]) * dA * 0.22);
    const C3 = [0, 1, 2].map((i) => P.halo[i] + (D[i] * 0.45 - P.halo[i]) * dA * 0.3);
    for (let y = 0; y < bh; y++) {
      let shift = 0;
      if (glitch > 0.01) {
        const row = Math.floor((bh - y) / bandH);
        if (hashB(row, core.seed) > 1 - 0.13 * glitch) shift = (hashB(row + 13, core.seed + 7) - 0.5) * 0.25 * glitch;
      }
      const py = (bh / 2 - y - 0.5) / unit;
      const ey = Math.min(y + 0.5, bh - y - 0.5) / (0.5 * minSide);
      for (let x = 0; x < bw; x++) {
        const p0x = (x + 0.5 - bw / 2) / unit + shift;
        const r = Math.hypot(p0x, py);
        let I = 0, nf = 0.5, ff = 0, Ic = 0;
        if (r < 1) {
          const z = Math.sqrt(1 - r * r);
          field2d(m, p0x, py, -z, freq, turb, filPow, dw, df);
          const nb = fieldN, fb = fieldF;
          field2d(m, p0x, py, z, freq, turb, filPow, dw, df);
          nf = fieldN; ff = fieldF;
          const shell = (z - Math.sqrt(Math.max(ring2 - r * r, 0))) / ringN;
          const wgt = shell + ((1 - smooth(0.7, 1, r)) * 0.85 - shell) * fill;
          const gas = smooth(0.45, 0.8, nf) + 0.5 * smooth(0.45, 0.8, nb);
          I += wgt * dens * ((ff + 0.55 * fb) * 1.35 + gas * gasK * 0.45);
          if (ribbon > 0.01) {
            const qx = rc * p0x - rs * py, qy = rs * p0x + rc * py;
            const amp = 0.4 + 0.12 * energy, bend = (nf - 0.5) * 0.6 * (0.4 + turb);
            const d1 = qy - amp * Math.sin(qx * Math.PI) + bend, d2 = qy + amp * 0.55 * Math.sin(qx * Math.PI + 0.9) - bend;
            const wid = 0.085 + 0.05 * energy;
            const rib = Math.exp(-d1 * d1 / (wid * wid)) + 0.45 * Math.exp(-d2 * d2 / (wid * wid * 1.8));
            I += ribbon * rib * (1 - smooth(0.72, 1, r)) * (0.75 + 0.8 * ff) * 1.6;
          }
          if (wave > 0.01) {
            const env = 1 - smooth(0.45, 1, Math.abs(p0x));
            const A = 0.05 + 0.3 * energy;
            const y0 = (A * Math.sin(p0x * 4 - ph.wave) + 0.35 * A * Math.sin(p0x * 9 + 2 * ph.wave)) * env;
            const d = py - y0 + (nf - 0.5) * 0.12, wid = 0.045 + 0.05 * energy, d3 = py + y0 * 0.6;
            const wv = Math.exp(-d * d / (wid * wid)) + 0.35 * Math.exp(-d3 * d3 / (wid * wid * 3));
            I += wave * wv * (1 - smooth(0.8, 1, r)) * (0.8 + 0.6 * ff) * 1.8;
          }
          if (crk > 0.01) {
            const s = (1 + 0.7 * (1 - z)) * 1.05;
            const cd = crack2d(p0x * s + 3.1 + (nf - 0.5) * 0.35, py * s + 7.7 + (nb - 0.5) * 0.35);
            const line = 1 - smooth(0, (1.6 / unit) * 2, cd);
            Ic = crk * (line * 1.05 + Math.exp(-cd * 12) * 0.25) * (1 - smooth(0.9, 1, r)) * (0.35 + nf);
            I += Ic;
          }
          const dr = r - 0.975;
          I += rim * Math.exp(-dr * dr / 0.0009) * (0.3 + 0.9 * ff);
        }
        if (r > 0.8 && r < 2) {
          const wx = p0x * 1.25, wy = py * 1.25, wz = 0.6;
          const ox = m[0] * wx + m[3] * wy + m[6] * wz, oy = m[1] * wx + m[4] * wy + m[7] * wz, oz = m[2] * wx + m[5] * wy + m[8] * wz;
          const offx = Math.cos(ph.warp) * 2, offy = Math.sin(ph.warp) * 2, offz = Math.sin(ph.flow) * 2;
          const wn = fbm(ox * freq + offx, oy * freq + offy, oz * freq + offz, 2);
          const wr = clamp(1 - Math.abs(wn - 0.5) * 7, 0, 1);
          const clump = smooth(0.42, 0.62, noise3(ox * 0.9 - offx + 11, oy * 0.9 - offy + 11, oz * 0.9 - offz + 11));
          const fall = Math.exp(-Math.max(r - 0.97, 0) * (7.5 - 3.5 * turb)) * smooth(0.8, 0.98, r);
          I += wr * wr * wr * fall * clump * dens * (0.5 + 0.7 * turb);
        }
        if (pulse > 0.01) { const d = r - ph.pulse * 1.5; I += pulse * Math.exp(-d * d / 0.002) * (1 - ph.pulse) * (0.4 + nf) * 0.9; }
        let lines = 0;
        if (flare > 0.01) {
          const th = Math.max(1.4 / unit, 0.006);
          lines = flare * (0.3 + energy) * Math.exp(-Math.abs(py) / th) * Math.exp(-Math.abs(p0x) * 0.75) * smooth(0.55, 1, Math.abs(p0x)) * 1.5;
        }
        let H = glow * (0.5 * Math.exp(-Math.max(r - 1, 0) * 2.8) * smooth(0.2, 1, r) + 0.1 * (1 - smooth(0, 1, r))) * (0.6 + 0.6 * energy);
        const ex = Math.min(x + 0.5, bw - x - 0.5) / (0.5 * minSide);
        const rcan = Math.hypot(x + 0.5 - bw / 2, y + 0.5 - bh / 2) / (0.5 * minSide);
        const disk = 1 - smooth(0.7, 1, rcan);
        I = (I * disk + lines * smooth(0, 0.22, Math.min(ex, ey))) * core.flicker;
        Ic *= disk * core.flicker;
        H *= disk * core.flicker;
        // Буфер 2D грубее, трещины в нём шире — красной в них меньше, чтобы ошибка не заливала ядро.
        const IcR = Ic * 0.7;
        const hot = Math.max(I - 0.8, 0) ** 2 * 0.6, Ib = Math.max(I - IcR, 0), Id = IcR * 1.25;
        const cr = 1 - Math.exp(-(C1[0] * Ib + D[0] * Id + C2[0] * hot + C3[0] * H) * 1.4);   // те же цвета, что в шейдере
        const cg = 1 - Math.exp(-(C1[1] * Ib + D[1] * Id + C2[1] * hot + C3[1] * H) * 1.4);
        const cb = 1 - Math.exp(-(C1[2] * Ib + D[2] * Id + C2[2] * hot + C3[2] * H) * 1.4);
        const o = (y * bw + x) * 4;
        px[o] = cr * 255; px[o + 1] = cg * 255; px[o + 2] = cb * 255; px[o + 3] = Math.max(cr, cg, cb) * 255;
      }
    }
    buf.ctx.putImageData(buf.img, 0, 0);
    const ctx = core.ctx;
    ctx.globalCompositeOperation = "copy";
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(buf.canvas, 0, 0, w, h);
    // частицы — те же, что в шейдере частиц
    const n = Math.min(core.particleCount(), 260);
    if (n > 0) {
      const spr = particleSprite();
      const U = 0.5 * Math.min(w, h) * core.radius;
      const size = core.pointSize() * 1.6;
      const spread = core.spread(), bright = cur[L.pbright] * core.flicker * (0.6 + 0.6 * energy);
      ctx.globalCompositeOperation = "lighter";
      for (let i = 0; i < n; i++) {
        const o = i * 6;
        const ang = ph.part * (1 + Math.floor(PARTICLES[o + 3] * 3)) + PARTICLES[o + 4] * TAU;
        const c = Math.cos(ang), s = Math.sin(ang);
        const dx = c * PARTICLES[o] + s * PARTICLES[o + 2], dy = PARTICLES[o + 1], dz = -s * PARTICLES[o] + c * PARTICLES[o + 2];
        const life = 0.5 + 0.5 * Math.sin(ph.flick * (1 + Math.floor(PARTICLES[o + 5] * 4)) + PARTICLES[o + 5] * 40);
        const rad = 0.6 + 0.4 * PARTICLES[o + 5] + spread * (0.3 + 0.7 * PARTICLES[o + 4]) * life;
        const vx = (m[0] * dx + m[3] * dy + m[6] * dz) * rad, vy = (m[1] * dx + m[4] * dy + m[7] * dz) * rad;
        const vz = (m[2] * dx + m[5] * dy + m[8] * dz) * rad;
        const depth = vz * 0.5 + 0.5;
        const a = life * life * (0.2 + 0.8 * depth) * bright * Math.exp(-Math.max(rad - 1, 0) * 3);
        if (a < 0.02) continue;
        const sz = size * (0.55 + 0.75 * depth) * (0.6 + 0.8 * PARTICLES[o + 4]);
        ctx.globalAlpha = Math.min(1, a);
        ctx.drawImage(spr, w / 2 + vx * U - sz / 2, h / 2 - vy * U - sz / 2, sz, sz);
      }
      ctx.globalAlpha = 1;
    }
    ctx.globalCompositeOperation = "source-over";
  }

  // ---------- одно ядро ----------
  let glError = "";                     // почему WebGL не взялся — тогда все ядра рисуются на canvas 2D
  const LOST_RETRY_MS = 3000;

  class Core {
    constructor(host, opts = {}) {
      this.host = host;
      this.own = LOOKS[opts.state] ? opts.state : null;   // своё состояние (витрина в лаборатории) или общее
      this.quality = opts.quality || host.dataset.quality || "high";
      this.impulse = 0;
      if (getComputedStyle(host).position === "static") host.style.position = "relative";
      this.canvas = null;
      this.mode = "";                    // "webgl", "2d" или "" — холста ещё (или уже) нет
      this.glr = null;
      this.ctx = null;
      this.buf2d = null;
      this.lostAt = 0;
      this.losses = 0;
      this.hiddenSince = 0;
      this.cur = Float32Array.from(LOOKS[this.stateName]);
      this.energy = this.cur[L.energy];
      this.clock = 0;
      this.ph = { flow: 0.6, warp: 2.1, wave: 0, ribbon: 0.4, spin: 0.9, part: 0, flick: 0, pulse: 0 };
      this.seed = 0;
      this.flicker = 1;
      this.glitchT = 0;
      this.rot = new Float32Array(9);
      this.w = this.h = 0;
      this.css = 0;
      this.updateRot();
      this.resize();
    }

    get stateName() { return this.own || shared.state; }
    get small() { return this.css < 90; }
    get radius() {
      const r = 0.38 + 0.42 * shared.params.size;
      return clamp(this.small ? r + 0.14 : r, 0.25, 0.9);
    }
    get octaves() { return this.small ? 3 : this.quality === "low" ? 4 : 5; }
    density() { return (0.35 + 1.3 * shared.params.density) * this.cur[L.dens]; }
    glow() { return (this.small ? 0.6 : 1) * 1.7 * shared.params.glow; }
    turbulence() { return 0.15 + 1.1 * shared.params.turbulence; }

    visible() { return this.host.isConnected && this.host.getClientRects().length > 0; }

    resize() {
      const cw = this.host.clientWidth || 40, ch = this.host.clientHeight || cw;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      let s = dpr * shared.scale * (this.quality === "low" ? 0.5 : this.quality === "medium" ? 0.75 : 1);
      const maxPx = this.quality === "low" ? 250000 : this.quality === "medium" ? 400000 : 1500000;
      if (cw * ch * s * s > maxPx) s = Math.sqrt(maxPx / (cw * ch));
      this.w = Math.max(16, Math.round(cw * s));
      this.h = Math.max(16, Math.round(ch * s));
      this.css = Math.min(cw, ch);
      // холст по умолчанию 300×150: без явного размера ядро сплющится
      if (this.canvas && (this.canvas.width !== this.w || this.canvas.height !== this.h)) {
        this.canvas.width = this.w;
        this.canvas.height = this.h;
      }
    }

    particleCount() {
      const k = this.small ? 0.12 : this.quality === "low" ? 0.4 : this.quality === "medium" ? 0.6 : 1;
      return Math.round(shared.params.particles * MAX_PARTICLES * k);
    }
    pointSize() { return Math.max(1.5, 0.5 * Math.min(this.w, this.h) * this.radius * 0.022) * (0.85 + 0.35 * this.energy); }
    spread() { return this.cur[L.spread] + this.energy * 0.25 * this.cur[L.wave]; }

    updateRot() {
      const a = this.ph.spin, b = 0.42 + 0.14 * Math.sin(this.ph.flow), c = 0.2;
      const ca = Math.cos(a), sa = Math.sin(a), cb = Math.cos(b), sb = Math.sin(b), cc = Math.cos(c), sc = Math.sin(c);
      // M = Rz(c) · Rx(b) · Ry(a); в WebGL матрица передаётся по столбцам
      const m00 = cc * ca - sc * sb * sa, m01 = -sc * cb, m02 = cc * sa + sc * sb * ca;
      const m10 = sc * ca + cc * sb * sa, m11 = cc * cb, m12 = sc * sa - cc * sb * ca;
      const m20 = cb * -sa, m21 = sb, m22 = cb * ca;
      const r = this.rot;
      r[0] = m00; r[1] = m10; r[2] = m20; r[3] = m01; r[4] = m11; r[5] = m21; r[6] = m02; r[7] = m12; r[8] = m22;
    }

    step(dt) {
      const target = LOOKS[this.stateName] || LOOKS.idle;
      const cur = this.cur;
      const k = 1 - Math.exp(-dt * 3.2);                    // плавное перетекание к новому состоянию
      for (let i = 0; i < cur.length; i++) cur[i] += (target[i] - cur[i]) * k;
      const t = (this.clock = (this.clock + dt) % 3600);
      const imp = this.own ? this.impulse : shared.impulse;
      let e = cur[L.energy] + imp * 0.9;
      e += Math.sin(t * 1.4) * 0.05;                                                    // дыхание
      e += cur[L.wave] * Math.abs(Math.sin(t * 9.3) * Math.sin(t * 3.1 + 1)) * 0.28;    // слоги речи
      e += cur[L.fill] * Math.sin(t * 5.2) * 0.05;                                      // мысль пульсирует
      this.energy += (clamp(e, 0, 1.6) - this.energy) * (1 - Math.exp(-dt * 9));
      const spd = speedMul(shared.params.speed) * cur[L.speed];
      const ph = this.ph;
      ph.flow = (ph.flow + dt * 0.075 * spd) % TAU;
      ph.warp = (ph.warp + dt * 0.055 * spd) % TAU;
      ph.wave = (ph.wave + dt * (2 + 3.5 * this.energy) * Math.min(spd, 1.6)) % TAU;
      ph.ribbon = (ph.ribbon + dt * 0.3 * spd) % TAU;
      ph.spin = (ph.spin + dt * 0.1 * spd * cur[L.spin]) % TAU;
      ph.part = (ph.part + dt * 0.12 * spd * (0.5 + cur[L.spin])) % TAU;
      ph.flick = (ph.flick + dt * 1.1) % TAU;
      ph.pulse = (ph.pulse + dt * 0.75 * Math.min(spd, 2)) % 1;
      const g = cur[L.glitch];
      if (g > 0.01) {                                       // сбой: рывками меняется рисунок полос и яркость
        this.glitchT -= dt;
        if (this.glitchT <= 0) {
          this.seed = (Math.random() * 256) | 0;
          this.glitchT = 0.05 + Math.random() * 0.25;
          this.flicker = 1 - g * (Math.random() < 0.25 ? 0.25 + Math.random() * 0.4 : Math.random() * 0.08);
        }
      } else {
        this.flicker = 1;
      }
      this.updateRot();
    }

    // Холст нужного вида: WebGL, если можно, иначе canvas 2D. Сменить вид у готового холста нельзя —
    // поэтому холст заменяется новым.
    surface() {
      const now = performance.now();
      const wantGL = shared.renderer !== "2d" && !glError && (!this.lostAt || (now - this.lostAt > LOST_RETRY_MS && this.losses < 3));
      if (wantGL && this.mode !== "webgl") {
        const c = this.makeCanvas();
        try {
          this.glr = new GLRenderer(c, shared.renderer === "webgl", () => { this.lostAt = performance.now(); this.losses++; });
          this.swap(c, "webgl");
          this.lostAt = 0;
          return;
        } catch (err) {
          glError = (err && err.message) || "WebGL недоступен";
          console.info("PlasmaCore: рисую без WebGL —", glError);
        }
      }
      if (this.mode === "webgl" && this.glr && !this.glr.lost) return;
      if (this.mode !== "2d") {
        const c = this.makeCanvas();
        this.ctx = c.getContext("2d");
        this.swap(c, "2d");
      }
    }

    makeCanvas() {
      const c = document.createElement("canvas");
      c.className = "plasma-canvas";
      c.setAttribute("aria-hidden", "true");
      c.style.cssText = "position:absolute;inset:0;width:100%;height:100%;display:block;pointer-events:none";
      c.width = this.w;
      c.height = this.h;
      return c;
    }

    swap(canvas, mode) {
      if (mode !== "webgl" && this.glr) { this.glr.destroy(); this.glr = null; }
      if (mode !== "2d") { this.ctx = null; this.buf2d = null; }
      if (this.canvas) this.canvas.replaceWith(canvas); else this.host.appendChild(canvas);
      this.canvas = canvas;
      this.mode = mode;
    }

    draw() {
      this.surface();
      if (this.mode === "webgl") {
        try { this.glr.render(this); return; } catch (err) {
          glError = (err && err.message) || "ошибка WebGL";
          console.warn("PlasmaCore: WebGL дал ошибку, рисую на canvas 2D —", glError);
          this.surface();
        }
      }
      render2d(this);
    }

    // Холст и контекст отдаются, пока ядро скрыто долго (или ядро убрано со страницы).
    release() {
      if (this.glr) { this.glr.destroy(); this.glr = null; }
      if (this.canvas) { this.canvas.remove(); this.canvas.width = this.canvas.height = 0; }
      this.canvas = null;
      this.ctx = null;
      this.buf2d = null;
      this.mode = "";
    }
  }

  // ---------- цикл анимации ----------
  const RELEASE_HIDDEN_MS = 30000;
  const perf = { frames: 0, since: 0, fps: 0, cpu: 0, slow: 0, fast: 0 };
  let last = 0;
  let raf = 0;
  function frame(now) {
    raf = 0;
    if (document.hidden || !cores.length) return;           // окно свёрнуто или ядер нет: цикл стоит
    raf = requestAnimationFrame(frame);
    if (now - last < 1000 / shared.fps - 2) return;          // экран 60–144 Гц — рисуем не чаще shared.fps
    const dt = Math.min(0.1, (now - last) / 1000);
    last = now;
    const t0 = performance.now();
    shared.impulse *= Math.exp(-dt * 3.5);
    blendPalette(1 - Math.exp(-dt * 5));
    for (const core of cores) {
      core.impulse *= Math.exp(-dt * 3.5);
      if (!core.visible()) {
        if (!core.hiddenSince) core.hiddenSince = now;
        else if (core.mode && now - core.hiddenSince > RELEASE_HIDDEN_MS) core.release();
        continue;
      }
      core.hiddenSince = 0;
      core.resize();
      core.step(dt);
      core.draw();
    }
    const cpu = performance.now() - t0;
    perf.cpu = perf.cpu ? perf.cpu * 0.9 + cpu * 0.1 : cpu;
    perf.frames++;
    if (now - perf.since >= 1000) {
      perf.fps = (perf.frames * 1000) / (now - perf.since);
      perf.frames = 0;
      perf.since = now;
      adapt();
    }
  }
  // Если кадры не успевают, разрешение плавно снижается (до половины), а когда запас есть — возвращается.
  function adapt() {
    if (!shared.adaptive) { shared.scale = 1; return; }
    const target = shared.fps;
    if (perf.fps < target * 0.8) {
      perf.fast = 0;
      if (++perf.slow >= 2) { shared.scale = Math.max(0.5, shared.scale * 0.85); perf.slow = 0; }
    } else if (perf.fps > target * 0.95) {
      perf.slow = 0;
      if (++perf.fast >= 5 && shared.scale < 1) { shared.scale = Math.min(1, shared.scale * 1.1); perf.fast = 0; }
    }
  }
  function start() {
    if (reduced || raf || document.hidden || !cores.length) return;
    last = performance.now();
    perf.since = last;
    perf.frames = 0;
    raf = requestAnimationFrame(frame);
  }

  // Без анимации (система просит меньше движения): один кадр на каждое изменение.
  function redrawStill() {
    if (!reduced) return;
    blendPalette(1);
    for (const core of cores) {
      if (!core.visible()) continue;
      core.resize();
      for (let i = 0; i < 30; i++) core.step(0.05);
      core.draw();
    }
  }

  // ---------- что видит остальная страница ----------
  const api = {
    attach(host, opts) { const core = new Core(host, opts); cores.push(core); redrawStill(); start(); return core; },
    detach(core) {
      const i = cores.indexOf(core);
      if (i >= 0) { cores.splice(i, 1); core.release(); }
    },
    setState(state) {
      if (LOOKS[state] && state !== shared.state) { shared.state = state; redrawStill(); }
    },
    get state() { return shared.state; },
    states: STATES,
    kick(amount = 0.4) { shared.impulse = Math.min(1, shared.impulse + amount); },
    configure(params = {}) {
      for (const k of Object.keys(DEFAULTS)) {
        if (typeof params[k] === "number" && Number.isFinite(params[k])) shared.params[k] = clamp(params[k], 0, 1);
      }
      redrawStill();
    },
    get params() { return { ...shared.params }; },
    // Палитра ядра: "jarvis" (голубая, по умолчанию) или "altron" (красная) — тема главной панели.
    // instant — сразу, без перетекания цветов (первая отрисовка страницы).
    setPalette(name, opts = {}) {
      if (!PALETTES[name]) return;
      if (name !== shared.palette) shared.palette = name;
      if (opts.instant) shared.col = copyPal(PALETTES[name]);
      redrawStill();
    },
    get palette() { return shared.palette; },
    palettes: Object.keys(PALETTES),
    defaults: DEFAULTS,
    save() { try { localStorage.setItem(STORE_KEY, JSON.stringify(shared.params)); return true; } catch { return false; } },
    setRenderer(mode) {
      if (!["auto", "webgl", "2d"].includes(mode)) return;
      shared.renderer = mode;
      glError = "";
      for (const core of cores) { core.lostAt = 0; core.losses = 0; if (core.mode) core.release(); }
      redrawStill();
    },
    setFps(fps) { shared.fps = clamp(Number(fps) || 30, 10, 120); },
    setAdaptive(on) { shared.adaptive = !!on; if (!on) shared.scale = 1; },
    refresh: redrawStill,
    // Снимок внутреннего состояния ядер — для проверок в лаборатории и автотестов.
    inspect() {
      return cores.map((c) => ({
        state: c.stateName, own: !!c.own, mode: c.mode, w: c.w, h: c.h, visible: c.visible(),
        energy: c.energy, look: Object.fromEntries(LOOK_KEYS.map((k, i) => [k, c.cur[i]])), phase: { ...c.ph },
      }));
    },
    looks: Object.fromEntries(STATES.map((s) => [s, Object.fromEntries(LOOK_KEYS.map((k, i) => [k, LOOKS[s][i]]))])),
    stats() {
      const shown = cores.filter((c) => c.visible());
      const main = shown.reduce((a, c) => (!a || c.w * c.h > a.w * a.h ? c : a), null);
      const gls = cores.filter((c) => c.glr);
      return {
        renderer: main && main.mode ? main.mode : shared.renderer === "2d" || glError ? "2d" : "webgl",
        reason: shared.renderer === "2d" ? "выбран canvas 2D" : glError,
        precision: gls.length ? gls[0].glr.precision : "",
        fps: Math.round(perf.fps * 10) / 10,
        cpuMs: Math.round(perf.cpu * 100) / 100,
        scale: Math.round(shared.scale * 100) / 100,
        cores: cores.length,
        visible: shown.length,
        width: main ? main.w : 0,
        height: main ? main.h : 0,
        particles: shown.reduce((s, c) => s + (c.mode === "2d" ? Math.min(c.particleCount(), 260) : c.particleCount()), 0),
        glContexts: glLive,
        glObjects: gls.reduce((s, c) => s + c.glr.objects, 0),
        canvases: cores.filter((c) => c.canvas).length,
        reducedMotion: reduced,
      };
    },
  };
  window.PlasmaCore = api;
  window.AltronCore = api;      // прежнее имя: окно Джарвиса обращается к ядру через него

  // Настройки из лаборатории, открытой в другой вкладке того же браузера, применяются сразу.
  window.addEventListener("storage", (e) => { if (e.key === STORE_KEY) { shared.params = loadParams(); redrawStill(); } });
  window.addEventListener("resize", redrawStill);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) start(); });
})();
