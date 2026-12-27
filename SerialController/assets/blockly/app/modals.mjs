// modals.mjs - ファイルピッカー / 新規・名前変更 / お手本 / 実行前設定 / 外部上書き / 検索 / 実画面

function el(tag, attrs = {}, text = "") {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "hidden") node.hidden = Boolean(v);
    else node.setAttribute(k, String(v));
  }
  if (text) node.textContent = text;
  return node;
}

export function bindModalCloseHandlers() {
  for (const btn of document.querySelectorAll("[data-close]")) {
    btn.addEventListener("click", () => {
      const id = btn.getAttribute("data-close");
      const target = id ? document.getElementById(id) : null;
      if (target) target.hidden = true;
    });
  }
  for (const backdrop of document.querySelectorAll(".modal-backdrop")) {
    backdrop.addEventListener("click", (ev) => {
      if (ev.target === backdrop) backdrop.hidden = true;
    });
  }
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape") return;
    const openModals = [...document.querySelectorAll(".modal-backdrop")].filter((m) => !m.hidden);
    if (openModals.length) {
      openModals[openModals.length - 1].hidden = true;
    }
  });
}

export function createFileMenu({
  onSelectWorkspace,
  onNewEmpty,
  onOpenGallery,
  onBeforeOpen,
}) {
  const btn = document.getElementById("file-picker-btn");
  const menu = document.getElementById("file-menu");
  const scopeLabel = document.getElementById("picker-scope");
  const titleLabel = document.getElementById("picker-title");

  btn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    const open = menu.hidden;
    if (open) onBeforeOpen?.();
    menu.hidden = !open;
    btn.setAttribute("aria-expanded", String(open));
  });
  document.addEventListener("click", () => {
    menu.hidden = true;
    btn.setAttribute("aria-expanded", "false");
  });

  function setCurrentHeader(scope, name) {
    scopeLabel.textContent = scope?.kind === "pack" ? scope.pack : "単独";
    titleLabel.textContent = name || "新しいコマンド";
  }

  function render(workspaces, currentScope, currentStem) {
    menu.innerHTML = "";
    const bNew = el("button", { class: "menu-action", type: "button", role: "menuitem" }, "＋ 新しく作る...");
    bNew.addEventListener("click", () => {
      menu.hidden = true;
      onNewEmpty?.();
    });
    const bGal = el("button", { class: "menu-action", type: "button", role: "menuitem" }, "📖 お手本から作る...");
    bGal.addEventListener("click", () => {
      menu.hidden = true;
      onOpenGallery?.();
    });
    menu.appendChild(bNew);
    menu.appendChild(bGal);

    const packs = new Map();
    const standalone = [];
    for (const ws of workspaces || []) {
      if (ws.scope?.kind === "pack") {
        const p = ws.scope.pack || "pack";
        if (!packs.has(p)) packs.set(p, []);
        packs.get(p).push(ws);
      } else {
        standalone.push(ws);
      }
    }

    const addGroup = (label, list) => {
      if (!list.length) return;
      menu.appendChild(el("div", { class: "menu-divider" }));
      menu.appendChild(el("div", { class: "menu-section-label" }, label));
      for (const item of list) {
        const isCurrent =
          item.stem === currentStem &&
          (item.scope?.kind || "standalone") === (currentScope?.kind || "standalone") &&
          (item.scope?.pack || "") === (currentScope?.pack || "");
        const row = el("button", {
          class: `menu-item menu-item-meta${isCurrent ? " is-current" : ""}`,
          type: "button",
          role: "menuitem",
        });
        row.appendChild(el("span", {}, item.name || item.stem));
        if (item.legacyV1) {
          row.appendChild(el("span", { class: "menu-item-badge" }, "旧v1"));
        }
        row.addEventListener("click", () => {
          menu.hidden = true;
          onSelectWorkspace?.(item);
        });
        menu.appendChild(row);
      }
    };

    for (const [pname, list] of packs.entries()) addGroup(pname, list);
    addGroup("単独コマンド", standalone);
  }

  return { render, setCurrentHeader };
}

export function createDocMetaModal({ onSubmit }) {
  const modal = document.getElementById("doc-meta-modal");
  const titleEl = document.getElementById("doc-meta-title");
  const nameInput = document.getElementById("meta-name");
  const stemInput = document.getElementById("meta-stem");
  const scopeSelect = document.getElementById("meta-scope");
  const errEl = document.getElementById("meta-error");
  const submitBtn = document.getElementById("btn-meta-submit");
  let mode = "new";

  function populateScopes(packNames, selectedScope) {
    scopeSelect.innerHTML = "";
    scopeSelect.appendChild(el("option", { value: "standalone" }, "単独コマンド"));
    for (const p of packNames || []) {
      scopeSelect.appendChild(el("option", { value: `pack:${p}` }, `パック: ${p}`));
    }
    const val = selectedScope?.kind === "pack" ? `pack:${selectedScope.pack}` : "standalone";
    if ([...scopeSelect.options].some((o) => o.value === val)) {
      scopeSelect.value = val;
    }
  }

  function open({ nextMode, name = "", stem = "", scope = { kind: "standalone", pack: "" }, packNames = [] }) {
    mode = nextMode || "new";
    titleEl.textContent = mode === "rename" ? "名前・保存先を変更" : mode === "save-as" ? "別名で保存" : "新しく作る";
    nameInput.value = name;
    stemInput.value = stem;
    populateScopes(packNames, scope);
    errEl.hidden = true;
    modal.hidden = false;
    nameInput.focus();
  }

  submitBtn.addEventListener("click", () => {
    const name = nameInput.value.trim();
    const stem = stemInput.value.trim();
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(stem)) {
      errEl.textContent = "ファイル ID は英字または _ で始まり、英数字・_ のみ使用できます。";
      errEl.hidden = false;
      return;
    }
    const rawScope = scopeSelect.value;
    const scope = rawScope.startsWith("pack:")
      ? { kind: "pack", pack: rawScope.slice(5) }
      : { kind: "standalone", pack: "" };
    modal.hidden = true;
    onSubmit?.({ mode, name: name || stem, stem, scope });
  });

  return { open };
}

export function createGalleryModal({ onChooseTemplate }) {
  const modal = document.getElementById("gallery-modal");
  const grid = document.getElementById("gallery-grid");

  function open(templates) {
    grid.innerHTML = "";
    if (!templates || !templates.length) {
      grid.appendChild(el("div", { class: "empty-state" }, "お手本が見つかりませんでした。"));
    } else {
      for (const tpl of templates) {
        const card = el("button", { class: "gallery-card", type: "button" });
        card.appendChild(el("div", { class: "gallery-card-title" }, tpl.title || tpl.id));
        card.appendChild(el("div", { class: "gallery-card-desc" }, tpl.description || ""));
        const meta = tpl.inputCount > 0 ? `実行前の設定 ${tpl.inputCount} 件つき` : "すぐ試せる基本構成";
        card.appendChild(el("div", { class: "gallery-card-meta" }, meta));
        card.addEventListener("click", () => {
          modal.hidden = true;
          onChooseTemplate?.(tpl);
        });
        grid.appendChild(card);
      }
    }
    modal.hidden = false;
  }

  return { open };
}

export function createInputModal({ onAdd }) {
  const modal = document.getElementById("input-modal");
  const titleEl = document.getElementById("inp-title");
  const keyEl = document.getElementById("inp-key");
  const kindEl = document.getElementById("inp-kind");
  const defEl = document.getElementById("inp-default");
  const rangeRow = document.getElementById("inp-range-row");
  const minEl = document.getElementById("inp-min");
  const maxEl = document.getElementById("inp-max");
  const errEl = document.getElementById("inp-error");
  const submitBtn = document.getElementById("btn-inp-submit");

  function syncRangeVisibility() {
    if (!rangeRow) return;
    const numeric = kindEl.value === "int" || kindEl.value === "float";
    rangeRow.style.display = numeric ? "flex" : "none";
  }

  kindEl.addEventListener("change", syncRangeVisibility);

  function open() {
    titleEl.value = "";
    keyEl.value = "";
    kindEl.value = "int";
    defEl.value = "10";
    if (minEl) minEl.value = "0";
    if (maxEl) maxEl.value = "999";
    syncRangeVisibility();
    errEl.hidden = true;
    modal.hidden = false;
    titleEl.focus();
  }

  submitBtn.addEventListener("click", () => {
    const title = titleEl.value.trim();
    const key = keyEl.value.trim();
    const kind = kindEl.value;
    if (!title || !/^[a-z][a-z0-9_]{0,31}$/.test(key)) {
      errEl.textContent =
        "表示名と、英小文字で始まる半角英数字・_（32文字まで）のキー名を入力してください。";
      errEl.hidden = false;
      return;
    }
    const rawDef = defEl.value.trim();
    if (kind === "int") {
      const defVal = Number.parseInt(rawDef || "0", 10);
      if (!Number.isFinite(defVal) || String(defVal) !== (rawDef || "0")) {
        errEl.textContent = "整数の初期値を入力してください。";
        errEl.hidden = false;
        return;
      }
      const rawMin = minEl?.value.trim() ?? "";
      const rawMax = maxEl?.value.trim() ?? "";
      const minVal = rawMin === "" ? Math.min(0, defVal) : Number.parseInt(rawMin, 10);
      const maxVal = rawMax === "" ? Math.max(999, defVal) : Number.parseInt(rawMax, 10);
      if (!Number.isFinite(minVal) || !Number.isFinite(maxVal) || minVal > maxVal) {
        errEl.textContent = "最小値・最大値は最小 <= 最大の整数で入力してください。";
        errEl.hidden = false;
        return;
      }
      if (defVal < minVal || defVal > maxVal) {
        errEl.textContent = `初期値は ${minVal}〜${maxVal} の範囲内にしてください。`;
        errEl.hidden = false;
        return;
      }
      modal.hidden = true;
      onAdd?.({ key, title, kind, default: defVal, min: minVal, max: maxVal });
      return;
    }
    if (kind === "float") {
      const defVal = Number.parseFloat(rawDef || "0");
      if (!Number.isFinite(defVal)) {
        errEl.textContent = "数値の初期値を入力してください。";
        errEl.hidden = false;
        return;
      }
      const spec = { key, title, kind, default: defVal };
      const rawMin = minEl?.value.trim() ?? "";
      const rawMax = maxEl?.value.trim() ?? "";
      const hasMin = rawMin !== "";
      const hasMax = rawMax !== "";
      const minVal = hasMin ? Number.parseFloat(rawMin) : null;
      const maxVal = hasMax ? Number.parseFloat(rawMax) : null;
      if ((hasMin && !Number.isFinite(minVal)) || (hasMax && !Number.isFinite(maxVal))) {
        errEl.textContent = "最小値・最大値は数値で入力してください。";
        errEl.hidden = false;
        return;
      }
      if (hasMin && hasMax && minVal > maxVal) {
        errEl.textContent = "最小値が最大値を超えています。";
        errEl.hidden = false;
        return;
      }
      if ((hasMin && defVal < minVal) || (hasMax && defVal > maxVal)) {
        errEl.textContent = "初期値が最小値〜最大値の範囲外です。";
        errEl.hidden = false;
        return;
      }
      if (hasMin) spec.min = minVal;
      if (hasMax) spec.max = maxVal;
      modal.hidden = true;
      onAdd?.(spec);
      return;
    }
    let defVal = rawDef;
    if (kind === "bool") defVal = defVal.toLowerCase() === "true" || defVal === "1";
    modal.hidden = true;
    onAdd?.({ key, title, kind, default: defVal });
  });

  return { open };
}

export function createQuickSearchModal({ onInsertBlock }) {
  const modal = document.getElementById("quick-modal");
  const input = document.getElementById("quick-input");
  const list = document.getElementById("quick-list");
  let index = [];
  let filtered = [];
  let active = 0;

  function render() {
    list.innerHTML = "";
    if (!filtered.length) {
      list.appendChild(el("div", { class: "empty-state" }, "該当するブロックがありません"));
      return;
    }
    filtered.forEach((item, idx) => {
      const row = el("button", {
        class: `qrow${idx === active ? " is-active" : ""}`,
        type: "button",
        role: "option",
      });
      const dot = el("span", { class: "qdot", style: `background:${item.colour}` });
      row.appendChild(dot);
      row.appendChild(el("span", { class: "qtitle" }, item.title));
      row.appendChild(el("span", { class: "qsub" }, item.category));
      row.addEventListener("click", () => {
        modal.hidden = true;
        onInsertBlock?.(item.type);
      });
      list.appendChild(row);
    });
  }

  function applyFilter() {
    const q = input.value.trim().toLowerCase();
    filtered = q ? index.filter((x) => x.search.includes(q)) : index.slice(0, 30);
    active = 0;
    render();
  }

  input.addEventListener("input", applyFilter);
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      active = Math.min(filtered.length - 1, active + 1);
      render();
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      active = Math.max(0, active - 1);
      render();
    } else if (ev.key === "Enter" && filtered[active]) {
      ev.preventDefault();
      const chosen = filtered[active];
      modal.hidden = true;
      onInsertBlock?.(chosen.type);
    }
  });

  function open(nextIndex) {
    index = nextIndex || [];
    input.value = "";
    applyFilter();
    modal.hidden = false;
    input.focus();
  }

  return { open };
}

import { apiPost } from "./api.mjs";

export function createRunInputsModal({ onConfirm }) {
  const modal = document.getElementById("run-inputs-modal");
  const body = document.getElementById("run-inputs-body");
  const confirmBtn = document.getElementById("btn-run-inputs-confirm");
  let currentInputs = [];
  let currentMeta = null;

  function open(inputs, meta = null) {
    currentInputs = Array.isArray(inputs) ? inputs : [];
    currentMeta = meta;
    body.innerHTML = "";
    currentInputs.forEach((inp, idx) => {
      const row = el("label", { class: "field-row" }, inp.title || inp.key || `設定${idx + 1}`);
      const field = el("input", {
        type: inp.kind === "int" || inp.kind === "float" ? "number" : "text",
        value: inp.default == null ? "" : String(inp.default),
        "data-inp-key": inp.key || "",
        "data-inp-kind": inp.kind || "str",
      });
      row.appendChild(field);
      body.appendChild(row);
    });
    modal.hidden = false;
  }

  confirmBtn?.addEventListener("click", () => {
    const values = {};
    for (const inputEl of body.querySelectorAll("input[data-inp-key]")) {
      const key = inputEl.getAttribute("data-inp-key");
      const kind = inputEl.getAttribute("data-inp-kind");
      const raw = inputEl.value;
      if (kind === "int") values[key] = Number.parseInt(raw || "0", 10) || 0;
      else if (kind === "float") values[key] = Number.parseFloat(raw || "0") || 0;
      else if (kind === "bool") values[key] = raw.toLowerCase() === "true" || raw === "1";
      else values[key] = raw;
    }
    modal.hidden = true;
    onConfirm?.(values, currentMeta);
  });

  return { open };
}

export function createVisionModal({ getToken, getScopeContext, onApply }) {
  const modal = document.getElementById("vision-modal");
  const canvas = document.getElementById("vision-canvas");
  const ctx = canvas.getContext("2d");
  const freezeBtn = document.getElementById("btn-freeze");
  const freezeLbl = document.getElementById("freeze-lbl");
  const cropReadout = document.getElementById("crop-readout");
  const ocrCropNote = document.getElementById("vis-ocr-crop-note");
  const ocrBadge = document.getElementById("vis-ocr-badge");
  const ocrBinarize = document.getElementById("vis-ocr-binarize");
  const tplNameInput = document.getElementById("vis-tpl-name");
  const tplThInput = document.getElementById("vis-tpl-th");
  const tplThVal = document.getElementById("vis-tpl-th-val");
  const tplGrayInput = document.getElementById("vis-tpl-gray");
  const tplScoreEl = document.getElementById("vis-tpl-score");
  const tplMeterBar = document.getElementById("vis-tpl-meter-bar");
  const tplDetailEl = document.getElementById("vis-tpl-detail");
  const hsvRatioInput = document.getElementById("vis-hsv-ratio");
  const hsvRatioVal = document.getElementById("vis-hsv-ratio-val");
  const hsvColorInput = document.getElementById("vis-hsv-color");
  const hsvHexEl = document.getElementById("vis-hsv-hex");
  const hsvTolInput = document.getElementById("vis-hsv-tol");
  const hsvTolVal = document.getElementById("vis-hsv-tol-val");
  const eyedropBtn = document.getElementById("btn-vis-eyedropper");
  const sampleCropBtn = document.getElementById("btn-vis-sample-crop");
  const clearSelBtn = document.getElementById("btn-vis-clear-sel");
  const ocrInvert = document.getElementById("vis-ocr-invert");
  const hsvHInput = document.getElementById("vis-hsv-h");
  const hsvSInput = document.getElementById("vis-hsv-s");
  const hsvVInput = document.getElementById("vis-hsv-v");
  const hsvScoreEl = document.getElementById("vis-hsv-score");
  const hsvMeterBar = document.getElementById("vis-hsv-meter-bar");
  const hsvPreviewImg = document.getElementById("vis-hsv-preview");
  const hsvPreviewEmpty = document.getElementById("vis-hsv-preview-empty");
  const saveRegionCb = document.getElementById("vis-save-region");
  const regionNameRow = document.getElementById("vis-region-name-row");
  const regionNameInput = document.getElementById("vis-region-name");
  const applyBtn = document.getElementById("btn-vision-apply");
  const clearCropBtn = document.getElementById("btn-vis-clear-crop");

  const tabs = [...modal.querySelectorAll(".mtab-btn")];
  const panels = {
    template: document.getElementById("vpanel-template"),
    hsv: document.getElementById("vpanel-hsv"),
    ocr: document.getElementById("vpanel-ocr"),
  };

  let activeTab = "ocr";
  let frozen = false;
  let crop = null; // [x1, y1, x2, y2] on 1280x720
  let bgImage = null;
  let frozenBase64 = "";
  let detectRect = null; // [x1, y1, x2, y2] on 1280x720
  let detectLabel = "";
  let dragMode = null; // null | "new" | "move" | "nw"|"n"|"ne"|"e"|"se"|"s"|"sw"|"w"
  let dragStart = null;
  let dragOrigCrop = null;
  let eyedropperActive = false;
  let targetBlock = null;
  let liveTimer = null;
  let testTimer = null;

  const TOL_PRESETS = {
    1: { label: "厳密", h: 6, s: 35, v: 35 },
    2: { label: "やや狭め", h: 10, s: 55, v: 55 },
    3: { label: "標準", h: 14, s: 75, v: 75 },
    4: { label: "やや広め", h: 20, s: 100, v: 100 },
    5: { label: "広め", h: 28, s: 130, v: 130 },
  };

  function hexToRgb(hex) {
    const clean = String(hex || "#f5c542").replace("#", "").trim();
    const full = clean.length === 3 ? clean.split("").map((c) => c + c).join("") : clean;
    const n = Number.parseInt(full, 16);
    if (!Number.isFinite(n)) return [245, 197, 66];
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  function rgbToHex(r, g, b) {
    const toH = (u) => Math.max(0, Math.min(255, Math.round(u))).toString(16).padStart(2, "0");
    return `#${toH(r)}${toH(g)}${toH(b)}`;
  }

  function rgbToOpenCvHsv(r, g, b) {
    const rn = r / 255;
    const gn = g / 255;
    const bn = b / 255;
    const max = Math.max(rn, gn, bn);
    const min = Math.min(rn, gn, bn);
    const d = max - min;
    let hDeg = 0;
    if (d !== 0) {
      if (max === rn) hDeg = 60 * (((gn - bn) / d) % 6);
      else if (max === gn) hDeg = 60 * ((bn - rn) / d + 2);
      else hDeg = 60 * ((rn - gn) / d + 4);
    }
    if (hDeg < 0) hDeg += 360;
    const s = max === 0 ? 0 : d / max;
    return [Math.round(hDeg / 2) % 180, Math.round(s * 255), Math.round(max * 255)];
  }

  function openCvHsvToHex(h, s, v) {
    const hDeg = (((Number(h) || 0) * 2) % 360 + 360) % 360;
    const sn = Math.max(0, Math.min(255, Number(s) || 0)) / 255;
    const vn = Math.max(0, Math.min(255, Number(v) || 0)) / 255;
    const c = vn * sn;
    const x = c * (1 - Math.abs(((hDeg / 60) % 2) - 1));
    const m = vn - c;
    let r = 0;
    let g = 0;
    let b = 0;
    if (hDeg < 60) [r, g, b] = [c, x, 0];
    else if (hDeg < 120) [r, g, b] = [x, c, 0];
    else if (hDeg < 180) [r, g, b] = [0, c, x];
    else if (hDeg < 240) [r, g, b] = [0, x, c];
    else if (hDeg < 300) [r, g, b] = [x, 0, c];
    else [r, g, b] = [c, 0, x];
    return rgbToHex((r + m) * 255, (g + m) * 255, (b + m) * 255);
  }

  function syncColorInputDisplay(hex) {
    const norm = String(hex || "#f5c542").toUpperCase();
    if (hsvColorInput) hsvColorInput.value = norm.toLowerCase();
    if (hsvHexEl) hsvHexEl.textContent = norm;
  }

  function applyColorAndToleranceToHsv(triggerTest = true) {
    const [r, g, b] = hexToRgb(hsvColorInput?.value || "#f5c542");
    const [h, s, v] = rgbToOpenCvHsv(r, g, b);
    const tolLv = Math.max(1, Math.min(5, Number.parseInt(hsvTolInput?.value || "3", 10) || 3));
    const tol = TOL_PRESETS[tolLv] || TOL_PRESETS[3];
    if (hsvTolVal) hsvTolVal.textContent = tol.label;
    const hLo = ((h - tol.h) % 180 + 180) % 180;
    const hHi = ((h + tol.h) % 180 + 180) % 180;
    const sLo = Math.max(0, s - tol.s);
    const sHi = Math.min(255, s + tol.s);
    const vLo = Math.max(0, v - tol.v);
    const vHi = Math.min(255, v + tol.v);
    hsvHInput.value = `${hLo}-${hHi}`;
    hsvSInput.value = `${sLo}-${sHi}`;
    hsvVInput.value = `${vLo}-${vHi}`;
    if (hsvHexEl) hsvHexEl.textContent = String(hsvColorInput?.value || "#f5c542").toUpperCase();
    if (triggerTest) scheduleAutoTest();
  }

  function setEyedropper(on) {
    eyedropperActive = Boolean(on);
    eyedropBtn?.classList.toggle("is-active", eyedropperActive);
    canvas.style.cursor = eyedropperActive ? "crosshair" : "crosshair";
  }

  function sampleImagePixels(fn) {
    if (!bgImage) return null;
    const off = document.createElement("canvas");
    off.width = 1280;
    off.height = 720;
    const octx = off.getContext("2d", { willReadFrequently: true });
    if (!octx) return null;
    octx.drawImage(bgImage, 0, 0, 1280, 720);
    return fn(octx);
  }

  function updateCropReadout() {
    if (!crop) {
      cropReadout.textContent =
        activeTab === "ocr"
          ? "全画面（ドラッグで範囲絞り込み可）"
          : "未選択（ドラッグで指定）";
      return;
    }
    const [x1, y1, x2, y2] = crop;
    const text = `x1=${x1}, y1=${y1}, x2=${x2}, y2=${y2} (${x2 - x1}×${y2 - y1})`;
    cropReadout.textContent = text;
  }

  function getHandlePoints(c) {
    const [x1, y1, x2, y2] = c;
    const mx = (x1 + x2) / 2;
    const my = (y1 + y2) / 2;
    return [
      ["nw", x1, y1],
      ["n", mx, y1],
      ["ne", x2, y1],
      ["e", x2, my],
      ["se", x2, y2],
      ["s", mx, y2],
      ["sw", x1, y2],
      ["w", x1, my],
    ];
  }

  function hitTestCrop(x, y) {
    if (!crop) return "new";
    const tol = 14;
    for (const [name, hx, hy] of getHandlePoints(crop)) {
      if (Math.abs(x - hx) <= tol && Math.abs(y - hy) <= tol) {
        return name;
      }
    }
    const [x1, y1, x2, y2] = crop;
    if (x >= x1 && x <= x2 && y >= y1 && y <= y2) return "move";
    return "new";
  }

  function cursorForMode(m) {
    if (eyedropperActive) return "crosshair";
    if (m === "nw" || m === "se") return "nwse-resize";
    if (m === "ne" || m === "sw") return "nesw-resize";
    if (m === "n" || m === "s") return "ns-resize";
    if (m === "e" || m === "w") return "ew-resize";
    if (m === "move") return "move";
    return "crosshair";
  }

  function setTab(nextTab) {
    activeTab = nextTab;
    for (const b of tabs) {
      const isAct = b.dataset.vtab === activeTab;
      b.classList.toggle("is-active", isAct);
      b.setAttribute("aria-selected", String(isAct));
    }
    for (const [k, p] of Object.entries(panels)) p.hidden = k !== activeTab;
    updateCropReadout();
  }

  for (const t of tabs) {
    t.addEventListener("click", () => {
      setTab(t.dataset.vtab);
      detectRect = null;
      detectLabel = "";
      draw();
      scheduleAutoTest();
    });
  }

  saveRegionCb.addEventListener("change", () => {
    regionNameRow.hidden = !saveRegionCb.checked;
  });

  function parsePair(text, fallbackLo, fallbackHi) {
    const parts = String(text || "").split(/[-–~,]/).map((s) => Number.parseInt(s.trim(), 10));
    if (parts.length >= 2 && Number.isFinite(parts[0]) && Number.isFinite(parts[1])) {
      return [parts[0], parts[1]];
    }
    return [fallbackLo, fallbackHi];
  }

  function getHsvBounds() {
    const [h1, h2] = parsePair(hsvHInput.value, 0, 179);
    const [s1, s2] = parsePair(hsvSInput.value, 0, 255);
    const [v1, v2] = parsePair(hsvVInput.value, 0, 255);
    return { h1, s1, v1, h2, s2, v2, lower: [h1, s1, v1], upper: [h2, s2, v2] };
  }

  function draw() {
    ctx.fillStyle = "#1E242E";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    if (bgImage) {
      ctx.drawImage(bgImage, 0, 0, canvas.width, canvas.height);
    } else {
      ctx.fillStyle = "#94A3B8";
      ctx.font = '16px "Yu Gothic UI", sans-serif';
      ctx.textAlign = "center";
      ctx.fillText("カメラ映像が未接続です（ドラッグで座標だけ指定できます）", canvas.width / 2, canvas.height / 2);
    }
    const sx = canvas.width / 1280;
    const sy = canvas.height / 720;
    if (crop) {
      const [x1, y1, x2, y2] = crop;
      const rx = x1 * sx;
      const ry = y1 * sy;
      const rw = (x2 - x1) * sx;
      const rh = (y2 - y1) * sy;
      // 選択外を軽く暗転し、黒外枠＋水色内枠＋8ハンドルで視認性と操作感を両立
      ctx.fillStyle = "rgba(15, 23, 42, 0.45)";
      ctx.fillRect(0, 0, canvas.width, ry);
      ctx.fillRect(0, ry + rh, canvas.width, canvas.height - (ry + rh));
      ctx.fillRect(0, ry, rx, rh);
      ctx.fillRect(rx + rw, ry, canvas.width - (rx + rw), rh);

      ctx.strokeStyle = "rgba(0, 0, 0, 0.75)";
      ctx.lineWidth = 4;
      ctx.strokeRect(rx, ry, rw, rh);
      ctx.strokeStyle = "#38BDF8";
      ctx.lineWidth = 2;
      ctx.strokeRect(rx, ry, rw, rh);

      const hs = 8;
      for (const [, hx, hy] of getHandlePoints(crop)) {
        const px = hx * sx;
        const py = hy * sy;
        ctx.fillStyle = "#FFFFFF";
        ctx.strokeStyle = "#0F172A";
        ctx.lineWidth = 1.5;
        ctx.fillRect(px - hs / 2, py - hs / 2, hs, hs);
        ctx.strokeRect(px - hs / 2, py - hs / 2, hs, hs);
      }
    }
    if (detectRect) {
      const [dx1, dy1, dx2, dy2] = detectRect;
      ctx.strokeStyle = "#22C55E";
      ctx.lineWidth = 3;
      ctx.strokeRect(dx1 * sx, dy1 * sy, (dx2 - dx1) * sx, (dy2 - dy1) * sy);
      if (detectLabel) {
        ctx.fillStyle = "#16A34A";
        ctx.fillRect(dx1 * sx, Math.max(0, dy1 * sy - 20), 108, 20);
        ctx.fillStyle = "#FFFFFF";
        ctx.font = '12px "Yu Gothic UI", sans-serif';
        ctx.textAlign = "left";
        ctx.fillText(detectLabel, dx1 * sx + 6, Math.max(14, dy1 * sy - 6));
      }
    }
  }

  async function blobToBase64(blob) {
    return await new Promise((resolve) => {
      const reader = new FileReader();
      reader.onloadend = () => {
        const res = String(reader.result || "");
        const idx = res.indexOf(",");
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      reader.onerror = () => resolve("");
      reader.readAsDataURL(blob);
    });
  }

  async function refreshFrame() {
    if (modal.hidden) return;
    try {
      const res = await fetch("/api/frame", {
        headers: { "X-PokeCon-Token": getToken() },
        cache: "no-store",
      });
      if (!res.ok) {
        bgImage = null;
        draw();
        return;
      }
      const blob = await res.blob();
      frozenBase64 = await blobToBase64(blob);
      const url = URL.createObjectURL(blob);
      const img = new Image();
      img.onload = () => {
        bgImage = img;
        URL.revokeObjectURL(url);
        draw();
      };
      img.src = url;
    } catch {
      bgImage = null;
      draw();
    }
  }

  async function runActiveTest() {
    if (modal.hidden || !frozenBase64) return;
    const scCtx = getScopeContext?.() || { scope: "standalone", requires: [] };
    try {
      if (activeTab === "template") {
        const tplName = tplNameInput.value.trim();
        if (!tplName) {
          tplDetailEl.textContent = "テンプレート名を入力すると既存画像との照合を試せます";
          return;
        }
        const res = await apiPost("/api/vision/template/test", {
          frameBase64: frozenBase64,
          template: tplName,
          threshold: Number(tplThInput.value || 0.8),
          useGray: Boolean(tplGrayInput.checked),
          crop: crop || null,
          scope: scCtx.scope,
          requires: scCtx.requires || [],
        });
        const pct = Math.round((Number(res.score) || 0) * 100);
        tplScoreEl.textContent = `${pct}%`;
        tplMeterBar.style.width = `${pct}%`;
        tplMeterBar.classList.toggle("is-match", Boolean(res.matched));
        tplDetailEl.textContent = res.message || "";
        detectRect = Array.isArray(res.rect) ? res.rect : null;
        detectLabel = res.rect ? `一致 ${pct}%` : "";
        draw();
      } else if (activeTab === "hsv") {
        const bounds = getHsvBounds();
        const modeEl = modal.querySelector('input[name="vis-hsv-mode"]:checked');
        const res = await apiPost("/api/vision/hsv/test", {
          frameBase64: frozenBase64,
          lower: bounds.lower,
          upper: bounds.upper,
          crop: crop || null,
          mode: modeEl ? modeEl.value : "mask",
          threshold: Number(hsvRatioInput.value || 0.6),
        });
        const pct = Math.round((Number(res.ratio) || 0) * 1000) / 10;
        hsvScoreEl.textContent = `${pct}%`;
        hsvMeterBar.style.width = `${Math.min(100, pct)}%`;
        hsvMeterBar.classList.toggle("is-match", Boolean(res.matched));
        if (res.previewPngBase64 && (crop || (Number(res.ratio) || 0) > 0)) {
          hsvPreviewImg.src = `data:image/png;base64,${res.previewPngBase64}`;
          hsvPreviewImg.hidden = false;
          if (hsvPreviewEmpty) hsvPreviewEmpty.hidden = true;
        } else {
          hsvPreviewImg.hidden = true;
          hsvPreviewImg.removeAttribute("src");
          if (hsvPreviewEmpty) {
            hsvPreviewEmpty.textContent = res.previewPngBase64
              ? "一致なし（範囲や許容幅を調整）"
              : "範囲を選ぶかテストすると一致箇所が表示されます";
            hsvPreviewEmpty.hidden = false;
          }
        }
      } else if (activeTab === "ocr") {
        const expectVal = document.getElementById("vis-ocr-expect").value.trim();
        const res = await apiPost("/api/vision/ocr/test", {
          frameBase64: frozenBase64,
          crop: crop || null,
          expect: expectVal,
          scope: scCtx.scope,
          requires: scCtx.requires || [],
          binarize: Boolean(ocrBinarize?.checked),
          invert: Boolean(ocrInvert?.checked),
        });
        ocrBadge.hidden = false;
        if (!res.available) {
          ocrBadge.textContent = "OCR 未導入";
          ocrBadge.className = "status-chip chip-warn";
          ocrCropNote.textContent = res.error || "OCR エンジンが利用できません";
        } else if (!expectVal) {
          const hasText = Boolean(String(res.text || "").trim());
          ocrBadge.textContent = hasText ? (crop ? "読取OK" : "全画面読取") : "文字なし";
          ocrBadge.className = `status-chip ${hasText ? "chip-info" : "chip-warn"}`;
          ocrCropNote.textContent = res.text || "（文字が検出されませんでした）";
        } else {
          ocrBadge.textContent = res.matched ? "一致" : "不一致";
          ocrBadge.className = `status-chip ${res.matched ? "chip-ok" : "chip-err"}`;
          ocrCropNote.textContent = res.text || "（文字が検出されませんでした）";
        }
      }
    } catch (err) {
      if (activeTab === "template") tplDetailEl.textContent = `テスト失敗: ${err.message}`;
      else if (activeTab === "ocr") ocrCropNote.textContent = `テスト失敗: ${err.message}`;
    }
  }

  function scheduleAutoTest() {
    if (testTimer) clearTimeout(testTimer);
    testTimer = setTimeout(() => {
      testTimer = null;
      runActiveTest();
    }, 180);
  }

  function startLivePoll() {
    stopLivePoll();
    liveTimer = setInterval(() => {
      if (modal.hidden) {
        stopLivePoll();
        return;
      }
      if (!frozen) refreshFrame();
    }, 450);
  }

  function stopLivePoll() {
    if (liveTimer) {
      clearInterval(liveTimer);
      liveTimer = null;
    }
  }

  document.getElementById("btn-vis-test-tpl")?.addEventListener("click", runActiveTest);
  document.getElementById("btn-vis-test-hsv")?.addEventListener("click", runActiveTest);
  document.getElementById("btn-vis-test-ocr")?.addEventListener("click", runActiveTest);
  tplThInput.addEventListener("input", () => {
    tplThVal.textContent = `${Math.round(Number(tplThInput.value || 0.8) * 100)}%`;
    scheduleAutoTest();
  });
  tplGrayInput.addEventListener("change", scheduleAutoTest);
  for (const inp of [hsvHInput, hsvSInput, hsvVInput]) {
    inp.addEventListener("change", scheduleAutoTest);
  }
  hsvRatioInput?.addEventListener("input", () => {
    if (hsvRatioVal) {
      hsvRatioVal.textContent = `${Math.round(Number(hsvRatioInput.value || 0.6) * 100)}%`;
    }
    scheduleAutoTest();
  });
  hsvColorInput?.addEventListener("input", () => applyColorAndToleranceToHsv(true));
  hsvTolInput?.addEventListener("input", () => applyColorAndToleranceToHsv(true));
  eyedropBtn?.addEventListener("click", () => setEyedropper(!eyedropperActive));
  sampleCropBtn?.addEventListener("click", () => {
    const picked = sampleImagePixels((octx) => {
      const [x1, y1, x2, y2] = crop || [540, 290, 740, 430];
      const w = Math.max(1, Math.min(1280 - x1, x2 - x1));
      const h = Math.max(1, Math.min(720 - y1, y2 - y1));
      const data = octx.getImageData(x1, y1, w, h).data;
      const step = Math.max(1, Math.floor((w * h) / 400));
      const saturated = [];
      const fallback = [];
      for (let i = 0; i < data.length; i += 4 * step) {
        const r = data[i];
        const g = data[i + 1];
        const b = data[i + 2];
        const mx = Math.max(r, g, b);
        const mn = Math.min(r, g, b);
        fallback.push([r, g, b]);
        if (mx - mn >= 30 && mx >= 40) saturated.push([r, g, b]);
      }
      const pool = saturated.length >= 5 ? saturated : fallback;
      if (!pool.length) return null;
      const med = (idx) => {
        const arr = pool.map((p) => p[idx]).sort((a, b) => a - b);
        return arr[arr.length >> 1];
      };
      return [med(0), med(1), med(2)];
    });
    if (!picked) {
      hsvScoreEl.textContent = "—";
      return;
    }
    syncColorInputDisplay(rgbToHex(picked[0], picked[1], picked[2]));
    applyColorAndToleranceToHsv(true);
  });
  clearSelBtn?.addEventListener("click", () => {
    crop = null;
    detectRect = null;
    detectLabel = "";
    updateCropReadout();
    draw();
    scheduleAutoTest();
  });
  for (const r of modal.querySelectorAll('input[name="vis-hsv-mode"]')) {
    r.addEventListener("change", scheduleAutoTest);
  }
  ocrBinarize?.addEventListener("change", scheduleAutoTest);
  ocrInvert?.addEventListener("change", scheduleAutoTest);

  freezeBtn.addEventListener("click", () => {
    frozen = !frozen;
    freezeBtn.classList.toggle("is-frozen", frozen);
    if (freezeLbl) freezeLbl.textContent = frozen ? "停止中 · LIVEへ戻す" : "LIVE · 止めて選ぶ";
    if (!frozen) refreshFrame();
  });

  function canvasPoint(ev) {
    const r = canvas.getBoundingClientRect();
    const x = Math.max(0, Math.min(1280, Math.round(((ev.clientX - r.left) / r.width) * 1280)));
    const y = Math.max(0, Math.min(720, Math.round(((ev.clientY - r.top) / r.height) * 720)));
    return [x, y];
  }

  canvas.addEventListener("pointerdown", (ev) => {
    const pt = canvasPoint(ev);
    if (eyedropperActive) {
      const rgb = sampleImagePixels((octx) => {
        const d = octx.getImageData(
          Math.max(0, Math.min(1279, pt[0])),
          Math.max(0, Math.min(719, pt[1])),
          1,
          1
        ).data;
        return [d[0], d[1], d[2]];
      });
      setEyedropper(false);
      if (rgb) {
        syncColorInputDisplay(rgbToHex(rgb[0], rgb[1], rgb[2]));
        applyColorAndToleranceToHsv(true);
      }
      return;
    }
    dragStart = pt;
    dragOrigCrop = crop ? [...crop] : null;
    dragMode = hitTestCrop(pt[0], pt[1]);
    if (dragMode === "new") {
      crop = [pt[0], pt[1], pt[0], pt[1]];
    }
    canvas.setPointerCapture(ev.pointerId);
  });
  canvas.addEventListener("pointermove", (ev) => {
    const [x, y] = canvasPoint(ev);
    if (!dragStart || !dragMode) {
      canvas.style.cursor = cursorForMode(hitTestCrop(x, y));
      return;
    }
    if (dragMode === "new") {
      crop = [
        Math.min(dragStart[0], x),
        Math.min(dragStart[1], y),
        Math.max(dragStart[0], x),
        Math.max(dragStart[1], y),
      ];
    } else if (dragMode === "move" && dragOrigCrop) {
      const [ox1, oy1, ox2, oy2] = dragOrigCrop;
      const w = ox2 - ox1;
      const h = oy2 - oy1;
      const dx = x - dragStart[0];
      const dy = y - dragStart[1];
      const nx1 = Math.max(0, Math.min(1280 - w, ox1 + dx));
      const ny1 = Math.max(0, Math.min(720 - h, oy1 + dy));
      crop = [nx1, ny1, nx1 + w, ny1 + h];
    } else if (dragOrigCrop) {
      let [x1, y1, x2, y2] = dragOrigCrop;
      if (dragMode.includes("w")) x1 = x;
      if (dragMode.includes("e")) x2 = x;
      if (dragMode.includes("n")) y1 = y;
      if (dragMode.includes("s")) y2 = y;
      const nx1 = Math.min(x1, x2);
      const ny1 = Math.min(y1, y2);
      const nx2 = Math.max(x1, x2);
      const ny2 = Math.max(y1, y2);
      crop = [nx1, ny1, Math.max(nx1 + 8, Math.min(1280, nx2)), Math.max(ny1 + 8, Math.min(720, ny2))];
    }
    updateCropReadout();
    if (activeTab === "ocr" && ocrBadge.hidden && crop) {
      ocrCropNote.textContent = cropReadout.textContent;
    }
    draw();
  });
  canvas.addEventListener("pointerup", () => {
    const hadDrag = Boolean(dragMode);
    dragStart = null;
    dragOrigCrop = null;
    dragMode = null;
    if (crop && crop[2] - crop[0] < 4 && crop[3] - crop[1] < 4) {
      crop = null;
      updateCropReadout();
      draw();
      return;
    }
    if (hadDrag && crop) scheduleAutoTest();
  });

  applyBtn.addEventListener("click", async () => {
    const cropStr = crop ? crop.join(",") : "";
    const scCtx = getScopeContext?.() || { scope: "standalone", requires: [] };
    let savedTemplateRef = tplNameInput.value.trim();
    let savedRegionName = "";
    const saveAsRegion = saveRegionCb.checked;
    const regionName = regionNameInput.value.trim();

    try {
      if (activeTab === "template" && savedTemplateRef && crop && frozenBase64) {
        const saved = await apiPost("/api/vision/template/save", {
          frameBase64: frozenBase64,
          name: savedTemplateRef,
          crop,
          scope: scCtx.scope,
        });
        if (saved?.templateRef) savedTemplateRef = saved.templateRef;
      }
      if (saveAsRegion && regionName && crop) {
        const regSaved = await apiPost("/api/vision/region/save", {
          scope: scCtx.scope,
          name: regionName,
          crop,
          ocr: activeTab === "ocr",
        });
        savedRegionName = regSaved?.region || regionName;
      }
    } catch (err) {
      if (activeTab === "template") tplDetailEl.textContent = `保存失敗: ${err.message}`;
      else ocrCropNote.textContent = `保存失敗: ${err.message}`;
      return;
    }

    const bounds = getHsvBounds();
    stopLivePoll();
    modal.hidden = true;
    onApply?.({
      mode: activeTab,
      targetBlock,
      crop: cropStr,
      saveAsRegion,
      regionName: savedRegionName || regionName,
      templateName: savedTemplateRef,
      threshold: Number(tplThInput.value || 0.8),
      useGray: Boolean(tplGrayInput.checked),
      hsv: bounds,
      hsvRatio: Number(hsvRatioInput.value || 0.6),
      expect: document.getElementById("vis-ocr-expect").value.trim(),
    });
  });

  clearCropBtn?.addEventListener("click", () => {
    if (targetBlock && typeof targetBlock.setFieldValue === "function") {
      targetBlock.setFieldValue("", "CROP");
    }
    crop = null;
    stopLivePoll();
    modal.hidden = true;
  });

  function open(opts = {}) {
    targetBlock = opts?.targetBlock || null;
    detectRect = null;
    detectLabel = "";
    setEyedropper(false);
    crop = null;
    if (targetBlock && typeof targetBlock.getFieldValue === "function") {
      const rawCrop = String(targetBlock.getFieldValue("CROP") || "").trim();
      const parts = rawCrop
        .split(",")
        .map((s) => Number.parseInt(s.trim(), 10));
      if (parts.length === 4 && parts.every((n) => Number.isFinite(n))) {
        crop = parts;
      }
      if (targetBlock.type === "pokecon_vision_color") {
        const h1 = Number(targetBlock.getFieldValue("H1") ?? 18);
        const h2 = Number(targetBlock.getFieldValue("H2") ?? 34);
        const s1 = Number(targetBlock.getFieldValue("S1") ?? 120);
        const s2 = Number(targetBlock.getFieldValue("S2") ?? 255);
        const v1 = Number(targetBlock.getFieldValue("V1") ?? 180);
        const v2 = Number(targetBlock.getFieldValue("V2") ?? 255);
        hsvHInput.value = `${h1}-${h2}`;
        hsvSInput.value = `${s1}-${s2}`;
        hsvVInput.value = `${v1}-${v2}`;
        const hMid = h1 <= h2 ? (h1 + h2) / 2 : ((h1 + h2 + 180) / 2) % 180;
        syncColorInputDisplay(openCvHsvToHex(hMid, (s1 + s2) / 2, (v1 + v2) / 2));
        const rat = Number(targetBlock.getFieldValue("RATIO") ?? 0.6);
        if (hsvRatioInput && Number.isFinite(rat)) {
          hsvRatioInput.value = String(rat);
          if (hsvRatioVal) hsvRatioVal.textContent = `${Math.round(rat * 100)}%`;
        }
      }
    }
    if (hsvRatioVal && hsvRatioInput) {
      hsvRatioVal.textContent = `${Math.round(Number(hsvRatioInput.value || 0.6) * 100)}%`;
    }
    if (regionNameRow) regionNameRow.hidden = !saveRegionCb.checked;
    if (clearCropBtn) clearCropBtn.hidden = !targetBlock;
    tplScoreEl.textContent = "—";
    tplMeterBar.style.width = "0%";
    tplMeterBar.classList.remove("is-match");
    tplDetailEl.textContent = "範囲を選ぶか画像名を入力してテストできます";
    hsvScoreEl.textContent = "—";
    hsvMeterBar.style.width = "0%";
    hsvMeterBar.classList.remove("is-match");
    hsvPreviewImg.hidden = true;
    hsvPreviewImg.removeAttribute("src");
    if (hsvPreviewEmpty) {
      hsvPreviewEmpty.textContent = "範囲を選ぶかテストすると一致箇所が表示されます";
      hsvPreviewEmpty.hidden = false;
    }
    ocrBadge.hidden = true;
    ocrCropNote.textContent = "ドラッグで範囲を指定してください";
    if (opts?.mode) setTab(opts.mode);
    updateCropReadout();
    applyBtn.textContent = targetBlock ? "ブロックへ反映" : "＋ この条件のブロックを追加";
    modal.hidden = false;
    refreshFrame().then(() => scheduleAutoTest());
    startLivePoll();
  }

  return { open };
}
