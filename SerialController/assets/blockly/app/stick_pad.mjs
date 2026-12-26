// stick_pad.mjs - スティック向き＋倒し量の日本語表記・FieldStickPad・2Dポップアップ

const DIR_LABELS = [
  { angle: 0, arrow: "→", name: "右" },
  { angle: 45, arrow: "↗", name: "右上" },
  { angle: 90, arrow: "↑", name: "上" },
  { angle: 135, arrow: "↖", name: "左上" },
  { angle: 180, arrow: "←", name: "左" },
  { angle: 225, arrow: "↙", name: "左下" },
  { angle: 270, arrow: "↓", name: "下" },
  { angle: 315, arrow: "↘", name: "右下" },
];

export function normalizeAngle(a) {
  let v = Math.round(Number(a) || 0) % 360;
  if (v < 0) v += 360;
  return v;
}

export function clampMag(m) {
  return Math.max(0, Math.min(100, Math.round(Number(m) || 0)));
}

export function parseStickValue(raw) {
  const parts = String(raw || "90,100").split(",");
  if (parts.length !== 2) return { angle: 90, mag: 100 };
  return { angle: normalizeAngle(parts[0]), mag: clampMag(parts[1]) };
}

export function formatStickValue(angle, mag) {
  return `${normalizeAngle(angle)},${clampMag(mag)}`;
}

export function describeStick(angle, mag) {
  const a = normalizeAngle(angle);
  const m = clampMag(mag);
  if (m === 0) return "○ 離す (0%)";
  let nearest = DIR_LABELS[0];
  let best = 999;
  for (const d of DIR_LABELS) {
    const diff = Math.min(Math.abs(a - d.angle), 360 - Math.abs(a - d.angle));
    if (diff < best) {
      best = diff;
      nearest = d;
    }
  }
  if (best <= 6) return `${nearest.arrow} ${nearest.name}・${m}%`;
  return `${nearest.arrow} ${nearest.name}(${a}°)・${m}%`;
}

export function stickVector(angle, mag, radius) {
  const rad = (normalizeAngle(angle) * Math.PI) / 180;
  const dist = (clampMag(mag) / 100) * radius;
  return { x: Math.cos(rad) * dist, y: -Math.sin(rad) * dist };
}

export function registerStickPadField(Blockly, onOpenPopover) {
  if (Blockly.fieldRegistry.getClass && Blockly.fieldRegistry.getClass("field_stick_pad")) {
    return;
  }
  const SVG_NS = "http://www.w3.org/2000/svg";
  const W = 168;
  const H = 26;

  class FieldStickPad extends Blockly.Field {
    constructor(value) {
      super(value == null ? "90,100" : value);
      this.SERIALIZABLE = true;
      this.CURSOR = "pointer";
      this.size_ = new Blockly.utils.Size(W, H);
    }

    static fromJson(options) {
      return new FieldStickPad(options?.value);
    }

    doClassValidation_(newValue) {
      const { angle, mag } = parseStickValue(newValue);
      return formatStickValue(angle, mag);
    }

    initView() {
      this.fieldGroup_.innerHTML = "";
      const bg = document.createElementNS(SVG_NS, "rect");
      bg.setAttribute("class", "stick-pad-pill-bg");
      bg.setAttribute("x", "0");
      bg.setAttribute("y", "0");
      bg.setAttribute("width", String(W));
      bg.setAttribute("height", String(H));
      bg.setAttribute("rx", "13");
      bg.setAttribute("fill", "#FFFFFF");
      bg.setAttribute("fill-opacity", "0.95");
      bg.setAttribute("stroke", "#1D4ED8");
      bg.setAttribute("stroke-width", "1.5");
      this.fieldGroup_.appendChild(bg);

      const cx = 14;
      const cy = H / 2;
      const ring = document.createElementNS(SVG_NS, "circle");
      ring.setAttribute("class", "stick-pad-pill-ring");
      ring.setAttribute("cx", String(cx));
      ring.setAttribute("cy", String(cy));
      ring.setAttribute("r", "9");
      ring.setAttribute("fill", "#EFF6FF");
      ring.setAttribute("stroke", "#64748B");
      ring.setAttribute("stroke-width", "1.2");
      this.fieldGroup_.appendChild(ring);

      this.vecEl_ = document.createElementNS(SVG_NS, "line");
      this.vecEl_.setAttribute("class", "stick-pad-pill-vec");
      this.vecEl_.setAttribute("x1", String(cx));
      this.vecEl_.setAttribute("y1", String(cy));
      this.vecEl_.setAttribute("stroke", "#2563EB");
      this.vecEl_.setAttribute("stroke-width", "2.8");
      this.vecEl_.setAttribute("stroke-linecap", "round");
      this.fieldGroup_.appendChild(this.vecEl_);

      this.knobEl_ = document.createElementNS(SVG_NS, "circle");
      this.knobEl_.setAttribute("class", "stick-pad-pill-knob");
      this.knobEl_.setAttribute("r", "3.2");
      this.knobEl_.setAttribute("fill", "#2563EB");
      this.fieldGroup_.appendChild(this.knobEl_);

      this.labelEl_ = document.createElementNS(SVG_NS, "text");
      this.labelEl_.setAttribute("class", "stick-pad-pill-label");
      this.labelEl_.setAttribute("x", "33");
      this.labelEl_.setAttribute("y", "18");
      this.labelEl_.setAttribute("fill", "#1B2330");
      this.labelEl_.setAttribute("font-size", "13");
      this.labelEl_.setAttribute("font-weight", "700");
      this.labelEl_.setAttribute("font-family", '"Yu Gothic UI", "Segoe UI", sans-serif');
      this.fieldGroup_.appendChild(this.labelEl_);

      this.updateSize_();
      this.render_();
    }

    render_() {
      if (!this.vecEl_ || !this.knobEl_ || !this.labelEl_) return;
      const { angle, mag } = parseStickValue(this.getValue());
      const v = stickVector(angle, mag, 7.5);
      const kx = 14 + v.x;
      const ky = H / 2 + v.y;
      this.vecEl_.setAttribute("x2", kx.toFixed(1));
      this.vecEl_.setAttribute("y2", ky.toFixed(1));
      this.knobEl_.setAttribute("cx", kx.toFixed(1));
      this.knobEl_.setAttribute("cy", ky.toFixed(1));
      this.labelEl_.textContent = describeStick(angle, mag);
    }

    updateSize_() {
      this.size_.width = W;
      this.size_.height = H;
    }

    showEditor_() {
      if (typeof onOpenPopover === "function") onOpenPopover(this);
    }
  }

  Blockly.fieldRegistry.register("field_stick_pad", FieldStickPad);
}

export function bindStickPopover(wsPaneEl) {
  const pop = document.getElementById("stick-popover");
  const svg = document.getElementById("stick-pad-svg");
  const vec = document.getElementById("sp-vec");
  const knob = document.getElementById("sp-knob");
  const knobCore = document.getElementById("sp-knob-core");
  const readout = document.getElementById("sp-readout");
  const slider = document.getElementById("sp-mag-slider");
  const magVal = document.getElementById("sp-mag-val");
  const angleInput = document.getElementById("sp-angle-input");
  const presets = [...pop.querySelectorAll(".sp-preset")];

  let activeField = null;
  let state = { angle: 90, mag: 100 };

  function render() {
    const v = stickVector(state.angle, state.mag, 68);
    vec.setAttribute("x2", v.x.toFixed(1));
    vec.setAttribute("y2", v.y.toFixed(1));
    knob.setAttribute("cx", v.x.toFixed(1));
    knob.setAttribute("cy", v.y.toFixed(1));
    knobCore.setAttribute("cx", v.x.toFixed(1));
    knobCore.setAttribute("cy", v.y.toFixed(1));
    readout.textContent = describeStick(state.angle, state.mag);
    slider.value = String(state.mag);
    magVal.textContent = `${state.mag}%`;
    angleInput.value = String(state.angle);
    for (const p of presets) {
      p.classList.toggle("is-active", Number(p.dataset.mag) === state.mag);
    }
  }

  function apply(angle, mag) {
    state = { angle: normalizeAngle(angle), mag: clampMag(mag) };
    render();
    if (activeField) {
      activeField.setValue(formatStickValue(state.angle, state.mag));
    }
  }

  function openFor(field) {
    activeField = field;
    state = parseStickValue(field.getValue());
    render();
    pop.hidden = false;
    const popW = pop.offsetWidth || 236;
    const popH = pop.offsetHeight || 286;
    const anchorEl =
      field.getSvgRoot?.() || field.fieldGroup_ || field.getSourceBlock()?.getSvgRoot();
    const paneRect = wsPaneEl.getBoundingClientRect();
    let left = 240;
    let top = 120;
    if (anchorEl) {
      const r = anchorEl.getBoundingClientRect();
      left = Math.min(
        Math.max(12, paneRect.width - popW - 12),
        Math.max(12, r.left - paneRect.left)
      );
      const belowTop = r.bottom - paneRect.top + 8;
      const aboveTop = r.top - paneRect.top - popH - 8;
      top =
        belowTop + popH + 12 <= paneRect.height || aboveTop < 12
          ? Math.min(Math.max(12, paneRect.height - popH - 12), Math.max(12, belowTop))
          : aboveTop;
    }
    pop.style.left = `${left}px`;
    pop.style.top = `${top}px`;
  }

  function close() {
    pop.hidden = true;
    activeField = null;
  }

  function pointerToStick(ev) {
    const r = svg.getBoundingClientRect();
    const dx = ev.clientX - (r.left + r.width / 2);
    const dy = ev.clientY - (r.top + r.height / 2);
    const dist = Math.hypot(dx, dy);
    let mag = (dist / 68) * 100;
    let angle = (Math.atan2(-dy, dx) * 180) / Math.PI;
    if (!ev.shiftKey) {
      const snapDeg = Math.round(angle / 45) * 45;
      if (Math.abs(angle - snapDeg) <= 6) angle = snapDeg;
      if (mag >= 92) mag = 100;
      else if (mag <= 10) mag = 0;
    }
    apply(angle, mag);
  }

  let dragging = false;
  svg.addEventListener("pointerdown", (ev) => {
    dragging = true;
    svg.setPointerCapture(ev.pointerId);
    pointerToStick(ev);
  });
  svg.addEventListener("pointermove", (ev) => {
    if (dragging) pointerToStick(ev);
  });
  svg.addEventListener("pointerup", () => {
    dragging = false;
  });

  for (const p of presets) {
    p.addEventListener("click", () => apply(state.angle, Number(p.dataset.mag)));
  }
  slider.addEventListener("input", () => apply(state.angle, Number(slider.value)));
  angleInput.addEventListener("change", () => apply(Number(angleInput.value), state.mag));

  document.addEventListener("pointerdown", (ev) => {
    if (!pop.hidden && !pop.contains(ev.target) && !ev.target.closest?.(".blocklyField")) {
      close();
    }
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !pop.hidden) close();
  });

  return { openFor, close };
}
