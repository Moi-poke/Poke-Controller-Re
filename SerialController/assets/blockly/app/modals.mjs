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
    for (const backdrop of document.querySelectorAll(".modal-backdrop")) {
      if (!backdrop.hidden) backdrop.hidden = true;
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
  const hsvHInput = document.getElementById("vis-hsv-h");
  const hsvSInput = document.getElementById("vis-hsv-s");
  const hsvVInput = document.getElementById("vis-hsv-v");
  const hsvScoreEl = document.getElementById("vis-hsv-score");
  const hsvMeterBar = document.getElementById("vis-hsv-meter-bar");
  const hsvPreviewImg = document.getElementById("vis-hsv-preview");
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
  let dragStart = null;
  let targetBlock = null;
  let liveTimer = null;
  let testTimer = null;

  function setTab(nextTab) {
    activeTab = nextTab;
    for (const b of tabs) {
      const isAct = b.dataset.vtab === activeTab;
      b.classList.toggle("is-active", isAct);
      b.setAttribute("aria-selected", String(isAct));
    }
    for (const [k, p] of Object.entries(panels)) p.hidden = k !== activeTab;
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
      ctx.strokeStyle = "#38BDF8";
      ctx.lineWidth = 2.5;
      ctx.fillStyle = "rgba(56, 189, 248, 0.16)";
      ctx.fillRect(x1 * sx, y1 * sy, (x2 - x1) * sx, (y2 - y1) * sy);
      ctx.strokeRect(x1 * sx, y1 * sy, (x2 - x1) * sx, (y2 - y1) * sy);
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
        if (res.previewPngBase64) {
          hsvPreviewImg.src = `data:image/png;base64,${res.previewPngBase64}`;
          hsvPreviewImg.hidden = false;
        }
      } else if (activeTab === "ocr") {
        const res = await apiPost("/api/vision/ocr/test", {
          frameBase64: frozenBase64,
          crop: crop || null,
          expect: document.getElementById("vis-ocr-expect").value.trim(),
          scope: scCtx.scope,
          requires: scCtx.requires || [],
          binarize: Boolean(ocrBinarize?.checked),
        });
        ocrBadge.hidden = false;
        if (!res.available) {
          ocrBadge.textContent = "OCR 未導入";
          ocrBadge.className = "status-chip chip-warn";
          ocrCropNote.textContent = res.error || "OCR エンジンが利用できません";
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
  for (const inp of [hsvRatioInput, hsvHInput, hsvSInput, hsvVInput]) {
    inp.addEventListener("change", scheduleAutoTest);
  }
  for (const r of modal.querySelectorAll('input[name="vis-hsv-mode"]')) {
    r.addEventListener("change", scheduleAutoTest);
  }
  ocrBinarize?.addEventListener("change", scheduleAutoTest);

  freezeBtn.addEventListener("click", () => {
    frozen = !frozen;
    freezeBtn.classList.toggle("is-frozen", frozen);
    freezeBtn.textContent = frozen ? "⏸ 画面停止中 · LIVEへ戻す" : "🔴 LIVE · 画面を止めて選択";
    if (!frozen) refreshFrame();
  });

  function canvasPoint(ev) {
    const r = canvas.getBoundingClientRect();
    const x = Math.max(0, Math.min(1280, Math.round(((ev.clientX - r.left) / r.width) * 1280)));
    const y = Math.max(0, Math.min(720, Math.round(((ev.clientY - r.top) / r.height) * 720)));
    return [x, y];
  }

  canvas.addEventListener("pointerdown", (ev) => {
    dragStart = canvasPoint(ev);
    canvas.setPointerCapture(ev.pointerId);
  });
  canvas.addEventListener("pointermove", (ev) => {
    if (!dragStart) return;
    const [x, y] = canvasPoint(ev);
    crop = [
      Math.min(dragStart[0], x),
      Math.min(dragStart[1], y),
      Math.max(dragStart[0], x),
      Math.max(dragStart[1], y),
    ];
    const [x1, y1, x2, y2] = crop;
    const text = `x1=${x1}, y1=${y1}, x2=${x2}, y2=${y2} (${x2 - x1}×${y2 - y1})`;
    cropReadout.textContent = text;
    if (activeTab === "ocr" && ocrBadge.hidden) ocrCropNote.textContent = text;
    draw();
  });
  canvas.addEventListener("pointerup", () => {
    dragStart = null;
    if (crop) scheduleAutoTest();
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
    crop = null;
    if (targetBlock && typeof targetBlock.getFieldValue === "function") {
      const rawCrop = String(targetBlock.getFieldValue("CROP") || "").trim();
      const parts = rawCrop
        .split(",")
        .map((s) => Number.parseInt(s.trim(), 10));
      if (parts.length === 4 && parts.every((n) => Number.isFinite(n))) {
        crop = parts;
      }
    }
    if (clearCropBtn) clearCropBtn.hidden = !targetBlock;
    ocrBadge.hidden = true;
    if (opts?.mode) setTab(opts.mode);
    applyBtn.textContent = targetBlock ? "ブロックへ反映" : "＋ この条件のブロックを追加";
    modal.hidden = false;
    refreshFrame().then(() => scheduleAutoTest());
    startLivePoll();
  }

  return { open };
}
