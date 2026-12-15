// Tiny dependency-free time-series line chart (canvas), theme aware, with hover tooltip.
window.LineChart = class LineChart {
  constructor(container, opts) {
    this.el = container;
    this.opts = Object.assign({ format: (v) => String(v), min: 0, window: 600 }, opts || {});
    this.series = []; // [{label, color, data: [[ts, v], ...]}]
    this.canvas = document.createElement("canvas");
    this.tip = document.createElement("div");
    this.tip.className = "tip hidden";
    container.append(this.canvas, this.tip);
    this.hoverX = null;
    this.canvas.addEventListener("mousemove", (e) => { this.hoverX = e.offsetX; this.draw(); });
    this.canvas.addEventListener("mouseleave", () => { this.hoverX = null; this.draw(); });
    this.ro = new ResizeObserver(() => this.draw());
    this.ro.observe(container);
  }
  setSeries(series) { this.series = series; this.draw(); }
  destroy() { this.ro.disconnect(); }

  draw() {
    const c = this.canvas, dpr = window.devicePixelRatio || 1;
    const w = this.el.clientWidth, h = this.el.clientHeight;
    if (!w || !h) return;
    c.width = w * dpr; c.height = h * dpr;
    const ctx = c.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    const css = getComputedStyle(document.documentElement);
    const grid = css.getPropertyValue("--grid").trim(), muted = css.getPropertyValue("--muted").trim();
    const color = (s) => (s.startsWith("--") ? css.getPropertyValue(s).trim() : s);

    const all = this.series.flatMap((s) => s.data.filter((p) => p[1] != null));
    const padL = 56, padR = 10, padT = 8, padB = 20;
    const pw = w - padL - padR, ph = h - padT - padB;
    let tMax = all.length ? Math.max(...all.map((p) => p[0])) : Date.now() / 1000;
    // Show at most `window` seconds, but zoom in while little history exists.
    const tFirst = all.length ? Math.min(...all.map((p) => p[0])) : tMax - 60;
    let tMin = Math.max(tMax - this.opts.window, Math.min(tFirst, tMax - 60));
    let vMax = all.length ? Math.max(...all.map((p) => p[1])) : 1;
    let vMin = this.opts.min != null ? Math.min(this.opts.min, ...all.map((p) => p[1])) : Math.min(...all.map((p) => p[1]));
    if (this.opts.max != null) vMax = this.opts.max;
    if (vMax === vMin) vMax = vMin + 1;
    vMax += (vMax - vMin) * 0.08;
    const x = (t) => padL + ((t - tMin) / (tMax - tMin)) * pw;
    const y = (v) => padT + ph - ((v - vMin) / (vMax - vMin)) * ph;

    ctx.font = "11px system-ui, sans-serif";
    ctx.fillStyle = muted; ctx.strokeStyle = grid; ctx.lineWidth = 1;
    ctx.textAlign = "right"; ctx.textBaseline = "middle";
    for (let i = 0; i <= 4; i++) {
      const v = vMin + ((vMax - vMin) * i) / 4, yy = Math.round(y(v)) + 0.5;
      ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(w - padR, yy); ctx.stroke();
      ctx.fillText(this.opts.format(v), padL - 6, yy);
    }
    ctx.textAlign = "center"; ctx.textBaseline = "top";
    const nx = Math.max(1, Math.min(4, Math.floor(pw / 85)));
    for (let i = 0; i <= nx; i++) {
      const t = tMin + ((tMax - tMin) * i) / nx;
      if (i === 0) ctx.textAlign = "left"; else if (i === nx) ctx.textAlign = "right"; else ctx.textAlign = "center";
      const d = new Date(t * 1000);
      ctx.fillText(d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }), x(t), h - padB + 5);
    }

    ctx.save();
    ctx.beginPath(); ctx.rect(padL, padT, pw, ph); ctx.clip();
    for (const s of this.series) {
      const pts = s.data.filter((p) => p[1] != null && p[0] >= tMin - 5);
      if (!pts.length) continue;
      const col = color(s.color);
      ctx.strokeStyle = col; ctx.lineWidth = 1.8; ctx.lineJoin = "round";
      ctx.beginPath();
      pts.forEach((p, i) => (i ? ctx.lineTo(x(p[0]), y(p[1])) : ctx.moveTo(x(p[0]), y(p[1]))));
      ctx.stroke();
      if (this.series.length === 1) {
        ctx.lineTo(x(pts[pts.length - 1][0]), y(vMin)); ctx.lineTo(x(pts[0][0]), y(vMin)); ctx.closePath();
        ctx.globalAlpha = 0.12; ctx.fillStyle = col; ctx.fill(); ctx.globalAlpha = 1;
      }
    }
    ctx.restore();

    if (this.hoverX != null && this.hoverX > padL && all.length) {
      const t = tMin + ((this.hoverX - padL) / pw) * (tMax - tMin);
      ctx.strokeStyle = muted; ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.moveTo(this.hoverX + 0.5, padT); ctx.lineTo(this.hoverX + 0.5, padT + ph); ctx.stroke();
      ctx.setLineDash([]);
      const lines = [];
      let when = null;
      for (const s of this.series) {
        let best = null;
        for (const p of s.data) if (p[1] != null && (!best || Math.abs(p[0] - t) < Math.abs(best[0] - t))) best = p;
        if (!best) continue;
        when = best[0];
        ctx.fillStyle = color(s.color);
        ctx.beginPath(); ctx.arc(x(best[0]), y(best[1]), 3, 0, Math.PI * 2); ctx.fill();
        lines.push(`<span style="color:${color(s.color)}">●</span> ${s.label}: <b>${this.opts.format(best[1])}</b>`);
      }
      if (lines.length) {
        this.tip.innerHTML = `<div class="muted">${new Date(when * 1000).toLocaleTimeString()}</div>` + lines.join("<br>");
        this.tip.classList.remove("hidden");
        const left = this.hoverX + 12 + this.tip.offsetWidth > w ? this.hoverX - 12 - this.tip.offsetWidth : this.hoverX + 12;
        this.tip.style.left = left + "px"; this.tip.style.top = "6px";
      }
    } else {
      this.tip.classList.add("hidden");
    }
  }
};
