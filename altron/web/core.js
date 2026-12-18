/* «Лицо» Альтрона: живое ядро на canvas.
 *
 * Слои снизу вверх: ореол, кольца-шкалы, сфера из частиц, два спутника на орбитах и горячее ядро.
 * Состояние меняет цвет, скорость и «энергию»: idle — ожидание, listening — слушает, processing — обработка
 * (распознаёт фразу, отправляет просьбу), thinking — модель думает, executing — выполняет команду,
 * speaking — говорит, error — ошибка.
 * kick() — короткий всплеск: слово в озвучке, услышанная фраза, новый кусок ответа.
 * Один цикл анимации на все ядра страницы, не чаще ~30 кадров в секунду; невидимые ядра не рисуются,
 * а когда окно свёрнуто или вкладка в фоне, цикл останавливается совсем.
 */
(() => {
  "use strict";

  const PALETTE = {
    idle:       { a: [40, 150, 255],  b: [70, 230, 255],  deep: [4, 18, 52],   base: 0.18, spin: 1.0 },
    listening:  { a: [0, 230, 255],   b: [120, 255, 230], deep: [0, 40, 60],   base: 0.40, spin: 1.4 },
    processing: { a: [60, 140, 255],  b: [150, 200, 255], deep: [8, 20, 70],   base: 0.32, spin: 2.6 },
    thinking:   { a: [120, 110, 255], b: [70, 210, 255],  deep: [20, 12, 70],  base: 0.45, spin: 3.6 },
    executing:  { a: [0, 255, 190],   b: [60, 200, 255],  deep: [0, 50, 44],   base: 0.55, spin: 2.2 },
    speaking:   { a: [30, 200, 255],  b: [200, 250, 255], deep: [4, 34, 70],   base: 0.55, spin: 1.7 },
    error:      { a: [255, 70, 90],   b: [255, 150, 120], deep: [70, 8, 20],   base: 0.30, spin: 0.6 },
  };
  const FRAME_MS = 1000 / 30;                 // ~30 FPS: глазу достаточно, процессору и видеокарте легче
  const TAU = Math.PI * 2;
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const cores = [];
  let shared = { state: "idle", impulse: 0 };

  const rgba = (c, a) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`;
  const mix = (from, to, k) => from.map((v, i) => v + (to[i] - v) * k);
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  // Точки, равномерно разбросанные по сфере (спираль Фибоначчи).
  function sphere(n) {
    const pts = [];
    const golden = Math.PI * (3 - Math.sqrt(5));
    for (let i = 0; i < n; i++) {
      const y = 1 - (i / (n - 1)) * 2;
      const r = Math.sqrt(1 - y * y);
      const t = golden * i;
      pts.push({ x: Math.cos(t) * r, y, z: Math.sin(t) * r, ph: Math.random() * TAU, sp: 0.6 + Math.random() * 1.4 });
    }
    return pts;
  }

  class Core {
    constructor(host) {
      this.host = host;
      this.canvas = document.createElement("canvas");
      this.canvas.setAttribute("aria-hidden", "true");
      host.appendChild(this.canvas);
      this.ctx = this.canvas.getContext("2d");
      this.small = false;
      this.points = [];
      this.bars = new Float32Array(72);
      this.color = { a: [...PALETTE.idle.a], b: [...PALETTE.idle.b], deep: [...PALETTE.idle.deep] };
      this.energy = PALETTE.idle.base;
      this.spin = 1;
      this.rot = 0;
      this.resize();
    }

    resize() {
      const css = this.host.clientWidth || 40;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const px = Math.round(css * dpr);
      if (this.canvas.width !== px || this.canvas.height !== px) {  // холст по умолчанию 300×150: при 300 px ядро сплющивалось
        this.canvas.width = this.canvas.height = px;
        this.small = css < 90;
        this.points = sphere(this.small ? 70 : 260);
      }
      this.css = css;
      this.dpr = dpr;
    }

    visible() { return this.host.getClientRects().length > 0; }

    step(dt) {
      const pal = PALETTE[shared.state] || PALETTE.idle;
      const k = 1 - Math.exp(-dt * 4);
      this.color.a = mix(this.color.a, pal.a, k);
      this.color.b = mix(this.color.b, pal.b, k);
      this.color.deep = mix(this.color.deep, pal.deep, k);
      this.spin += (pal.spin - this.spin) * k;
      this.rot += dt * 0.35 * this.spin;
      const t = performance.now() / 1000;
      let target = pal.base + shared.impulse;
      if (shared.state === "idle") target += Math.sin(t * 1.6) * 0.06;                       // дыхание
      if (shared.state === "speaking") target += Math.abs(Math.sin(t * 9.3) * Math.sin(t * 3.1 + 1)) * 0.35;
      if (shared.state === "thinking") target += Math.sin(t * 5) * 0.05;
      if (shared.state === "processing") target += (Math.sin(t * 7) > 0.6 ? 0.12 : 0);      // короткие вспышки
      if (shared.state === "executing") target += Math.abs(Math.sin(t * 4)) * 0.15;
      if (shared.state === "error") target += Math.sin(t * 2.4) * 0.08;
      this.energy += (clamp(target, 0, 1.4) - this.energy) * (1 - Math.exp(-dt * 10));
      for (let i = 0; i < this.bars.length; i++) {
        const want = shared.state === "listening" || shared.state === "speaking"
          ? (0.25 + 0.75 * Math.abs(Math.sin(t * (2 + (i % 7) * 0.7) + i))) * this.energy : 0.05;
        this.bars[i] += (want - this.bars[i]) * (1 - Math.exp(-dt * 12));
      }
    }

    draw() {
      const { ctx, canvas, color, energy } = this;
      const S = canvas.width;
      const c = S / 2;
      const R = S / 2;
      const t = performance.now() / 1000;
      const lw = Math.max(1, S / 220);
      ctx.clearRect(0, 0, S, S);
      ctx.globalCompositeOperation = "source-over";

      // ореол
      const halo = ctx.createRadialGradient(c, c, R * 0.15, c, c, R);
      halo.addColorStop(0, rgba(color.a, 0.34 + energy * 0.25));
      halo.addColorStop(0.45, rgba(color.deep, 0.35));
      halo.addColorStop(1, rgba(color.deep, 0));
      ctx.fillStyle = halo;
      ctx.beginPath(); ctx.arc(c, c, R, 0, TAU); ctx.fill();

      ctx.globalCompositeOperation = "lighter";
      ctx.lineCap = "round";

      // внешнее кольцо: три дуги с просветами
      const r1 = R * 0.9;
      ctx.lineWidth = lw * (this.small ? 2.2 : 1.6);
      for (let i = 0; i < 3; i++) {
        const start = this.rot * 0.6 + (i * TAU) / 3;
        const g = ctx.createLinearGradient(c - r1, c, c + r1, c);
        g.addColorStop(0, rgba(color.a, 0.9)); g.addColorStop(1, rgba(color.b, 0.6));
        ctx.strokeStyle = g;
        ctx.beginPath(); ctx.arc(c, c, r1, start, start + TAU / 3 - 0.45); ctx.stroke();
      }

      if (!this.small) {
        // шкала с бегущим «сканером»
        const r2 = R * 0.82;
        const scan = (this.rot * 1.7) % TAU;
        for (let i = 0; i < 120; i++) {
          const ang = (i / 120) * TAU;
          let d = Math.abs(((ang - scan + TAU * 1.5) % TAU) - Math.PI);
          d = 1 - d / Math.PI;
          const bright = 0.12 + Math.pow(d, 8) * 0.9;
          const len = (i % 10 === 0 ? 0.05 : 0.025) * R;
          ctx.strokeStyle = rgba(color.b, bright);
          ctx.lineWidth = lw;
          ctx.beginPath();
          ctx.moveTo(c + Math.cos(ang) * r2, c + Math.sin(ang) * r2);
          ctx.lineTo(c + Math.cos(ang) * (r2 - len), c + Math.sin(ang) * (r2 - len));
          ctx.stroke();
        }

        // среднее кольцо: пунктир или «звуковые» столбики, когда слушает и говорит
        const r3 = R * 0.7;
        const loud = this.bars.reduce((s, v) => s + v, 0) / this.bars.length;
        if (loud > 0.08) {
          ctx.lineWidth = lw * 2;
          for (let i = 0; i < this.bars.length; i++) {
            const ang = (i / this.bars.length) * TAU - this.rot * 0.4;
            const len = R * (0.02 + this.bars[i] * 0.12);
            ctx.strokeStyle = rgba(mix(color.a, color.b, i / this.bars.length), 0.55 + this.bars[i] * 0.4);
            ctx.beginPath();
            ctx.moveTo(c + Math.cos(ang) * r3, c + Math.sin(ang) * r3);
            ctx.lineTo(c + Math.cos(ang) * (r3 + len), c + Math.sin(ang) * (r3 + len));
            ctx.stroke();
          }
        } else {
          ctx.setLineDash([R * 0.02, R * 0.035]);
          ctx.lineWidth = lw * 1.2;
          ctx.strokeStyle = rgba(color.a, 0.45);
          ctx.beginPath(); ctx.arc(c, c, r3, -this.rot * 0.9, -this.rot * 0.9 + TAU); ctx.stroke();
          ctx.setLineDash([]);
        }
      }

      // сфера из частиц
      const rs = R * (this.small ? 0.6 : 0.5);
      const ax = this.rot * 0.7, ay = this.rot;
      const cosx = Math.cos(ax), sinx = Math.sin(ax), cosy = Math.cos(ay), siny = Math.sin(ay);
      const dot = Math.max(0.6, S / (this.small ? 90 : 260));
      for (const p of this.points) {
        const wob = 1 + Math.sin(t * p.sp * 2 + p.ph) * 0.05 * (0.4 + energy * 1.6);
        let x = p.x * wob, y = p.y * wob, z = p.z * wob;
        let x1 = x * cosy - z * siny; let z1 = x * siny + z * cosy;           // поворот вокруг Y
        let y1 = y * cosx - z1 * sinx; z1 = y * sinx + z1 * cosx;              // и вокруг X
        const depth = (z1 + 1) / 2;                                            // 0 — сзади, 1 — спереди
        const persp = 1 / (1.9 - z1 * 0.5);
        const px = c + x1 * rs * persp * 1.4, py = c + y1 * rs * persp * 1.4;
        ctx.fillStyle = rgba(mix(color.a, color.b, depth), 0.18 + depth * 0.75);
        ctx.beginPath(); ctx.arc(px, py, dot * (0.5 + depth * 1.1), 0, TAU); ctx.fill();
      }

      // два спутника на наклонных орбитах
      for (let i = 0; i < 2; i++) {
        const tilt = i ? -0.5 : 0.9;
        const rr = R * (i ? 0.62 : 0.56);
        for (let tail = 0; tail < (this.small ? 1 : 10); tail++) {
          const ang = this.rot * (i ? -2.2 : 1.8) + i * 2 - tail * 0.06;
          const ox = Math.cos(ang) * rr, oy = Math.sin(ang) * rr * 0.32;
          const sx = c + ox * Math.cos(tilt) - oy * Math.sin(tilt);
          const sy = c + ox * Math.sin(tilt) + oy * Math.cos(tilt);
          ctx.fillStyle = rgba(i ? color.a : color.b, (1 - tail / 10) * 0.85);
          ctx.beginPath(); ctx.arc(sx, sy, dot * (1.8 - tail * 0.13), 0, TAU); ctx.fill();
        }
      }

      // горячее ядро
      const rc = R * (0.2 + energy * 0.07);
      const core = ctx.createRadialGradient(c, c, 0, c, c, rc * 1.6);
      core.addColorStop(0, "rgba(255,255,255,0.95)");
      core.addColorStop(0.25, rgba(mix(color.b, [255, 255, 255], 0.5), 0.9));
      core.addColorStop(0.55, rgba(color.a, 0.55));
      core.addColorStop(1, rgba(color.a, 0));
      ctx.fillStyle = core;
      ctx.beginPath(); ctx.arc(c, c, rc * 1.6, 0, TAU); ctx.fill();
      ctx.globalCompositeOperation = "source-over";
    }
  }

  let last = performance.now();
  let raf = 0;
  function frame(now) {
    raf = 0;
    if (document.hidden) return;              // окно свёрнуто или вкладка в фоне: цикл стоит до visibilitychange
    raf = requestAnimationFrame(frame);
    if (now - last < FRAME_MS - 2) return;    // экран 60–144 Гц — рисуем только каждый второй-пятый кадр
    const dt = Math.min(0.1, (now - last) / 1000);
    last = now;
    shared.impulse *= Math.exp(-dt * 3.5);
    for (const core of cores) {
      if (!core.visible()) continue;
      core.resize();
      core.step(dt);
      core.draw();
    }
  }
  function start() {
    if (reduced || raf || document.hidden) return;
    last = performance.now();
    raf = requestAnimationFrame(frame);
  }

  function redrawStill() {                    // без анимации: один кадр на каждое изменение
    if (!reduced) return;
    for (const core of cores) {
      if (!core.visible()) continue;
      core.resize();
      for (let i = 0; i < 30; i++) core.step(0.05);
      core.draw();
    }
  }

  window.AltronCore = {
    attach(host) { const core = new Core(host); cores.push(core); redrawStill(); return core; },
    setState(state) { if (PALETTE[state] && state !== shared.state) { shared.state = state; redrawStill(); } },
    get state() { return shared.state; },
    states: Object.keys(PALETTE),
    kick(amount = 0.4) { shared.impulse = Math.min(1, shared.impulse + amount); },
    refresh: redrawStill,
  };

  window.addEventListener("resize", redrawStill);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) start(); });
  start();
})();
