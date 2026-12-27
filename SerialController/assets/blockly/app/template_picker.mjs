// template_picker.mjs - 画像サムネイル付きピッカー（短いベース名表示・検索・プレビュー）

let _getTemplatesFn = () => [];
let _onOpenTemplatePopover = null;

function _basename(p) {
  const s = String(p || "").replace(/\\/g, "/");
  const idx = s.lastIndexOf("/");
  return idx >= 0 ? s.slice(idx + 1) : s;
}

function _shortWithParent(p) {
  const parts = String(p || "").replace(/\\/g, "/").split("/").filter(Boolean);
  if (parts.length <= 2) return parts.join("/");
  return `${parts[parts.length - 2]}/${parts[parts.length - 1]}`;
}

/**
 * ブロック表面用の短い画像表示名を返す。
 * 同一ファイル名が別フォルダに複数存在する場合だけ「親フォルダ/ファイル名」を返す。
 */
export function formatTemplateShortLabel(value, allTemplates = []) {
  const raw = String(value || "").trim();
  if (!raw) return "（画像未選択）";
  const base = _basename(raw);
  const seen = new Set();
  for (const item of allTemplates || []) {
    const val = String(item?.value || "").trim();
    if (val && _basename(val) === base) seen.add(val);
  }
  seen.add(raw);
  return seen.size > 1 ? _shortWithParent(raw) : base;
}

export function registerTemplatePickerField(Blockly, onOpenPopover, getTemplates) {
  _onOpenTemplatePopover = typeof onOpenPopover === "function" ? onOpenPopover : null;
  if (typeof getTemplates === "function") {
    _getTemplatesFn = getTemplates;
  }
  if (
    Blockly.fieldRegistry.getClass &&
    Blockly.fieldRegistry.getClass("field_template_picker")
  ) {
    return;
  }

  class FieldTemplatePicker extends Blockly.Field {
    constructor(value) {
      super(value == null ? "" : String(value));
      this.SERIALIZABLE = true;
      this.CURSOR = "pointer";
    }

    static fromJson(options) {
      return new FieldTemplatePicker(options?.value);
    }

    doClassValidation_(newValue) {
      // 未登録のパスも含めて値を無言消去せず保持する
      return newValue == null ? "" : String(newValue);
    }

    getText_() {
      const val = this.getValue();
      const label = formatTemplateShortLabel(val, _getTemplatesFn());
      return `${label} ▾`;
    }

    showEditor_() {
      if (_onOpenTemplatePopover) {
        _onOpenTemplatePopover(this);
      }
    }
  }

  Blockly.fieldRegistry.register("field_template_picker", FieldTemplatePicker);
}

export function bindTemplatePickerPopover(
  wsPaneEl,
  { getTemplates, getScopeContext, getToken }
) {
  const pop = document.getElementById("template-popover");
  const searchEl = document.getElementById("tp-search");
  const gridEl = document.getElementById("tp-grid");
  const previewImgEl = document.getElementById("tp-preview-img");
  const previewEmptyEl = document.getElementById("tp-preview-empty");
  const previewPathEl = document.getElementById("tp-preview-path");
  const hintEl = document.getElementById("tp-hint");
  const closeBtn = document.getElementById("tp-close");
  if (!pop || !searchEl || !gridEl) {
    return { openFor() {}, close() {} };
  }

  let activeField = null;
  let readOnlyFlyout = false;

  function buildImageUrl(relPath) {
    const { scope = "standalone", requires = [] } = getScopeContext?.() || {};
    const tok = getToken?.() || "";
    const reqParam = Array.isArray(requires) ? requires.join(",") : "";
    return (
      `/api/assets/template-image?token=${encodeURIComponent(tok)}` +
      `&path=${encodeURIComponent(relPath)}` +
      `&scope=${encodeURIComponent(scope)}` +
      `&requires=${encodeURIComponent(reqParam)}`
    );
  }

  function showPreview(relPath) {
    const clean = String(relPath || "").trim();
    if (!clean) {
      if (previewImgEl) {
        previewImgEl.hidden = true;
        previewImgEl.removeAttribute("src");
      }
      if (previewEmptyEl) previewEmptyEl.hidden = false;
      if (previewPathEl) previewPathEl.textContent = "（画像未選択）";
      return;
    }
    if (previewEmptyEl) previewEmptyEl.hidden = true;
    if (previewImgEl) {
      previewImgEl.src = buildImageUrl(clean);
      previewImgEl.hidden = false;
    }
    if (previewPathEl) previewPathEl.textContent = clean;
  }

  function renderList() {
    const list = Array.isArray(getTemplates?.()) ? getTemplates() : [];
    const q = String(searchEl.value || "").trim().toLowerCase();
    const curVal = String(activeField?.getValue?.() || "").trim();
    const filtered = list.filter((item) => {
      if (!q) return true;
      const lbl = String(item.label || "").toLowerCase();
      const val = String(item.value || "").toLowerCase();
      return lbl.includes(q) || val.includes(q);
    });

    gridEl.textContent = "";
    if (!filtered.length) {
      const empty = document.createElement("div");
      empty.className = "tp-empty";
      empty.textContent = list.length
        ? "一致する画像がありません。"
        : "登録画像がありません。「実画面」から追加できます。";
      gridEl.appendChild(empty);
      return;
    }

    for (const item of filtered) {
      const val = String(item.value || "").trim();
      const card = document.createElement("button");
      card.type = "button";
      card.className = `tp-item${val === curVal ? " is-selected" : ""}`;
      card.title = val;

      const thumbWrap = document.createElement("div");
      thumbWrap.className = "tp-thumb-wrap";
      const img = document.createElement("img");
      img.className = "tp-thumb";
      img.loading = "lazy";
      img.alt = "";
      img.src = buildImageUrl(val);
      img.addEventListener("error", () => {
        img.hidden = true;
      });
      thumbWrap.appendChild(img);

      const cap = document.createElement("span");
      cap.className = "tp-cap";
      cap.textContent = formatTemplateShortLabel(val, list);

      card.append(thumbWrap, cap);
      card.addEventListener("mouseenter", () => showPreview(val));
      card.addEventListener("focus", () => showPreview(val));
      card.addEventListener("click", () => {
        if (readOnlyFlyout) {
          showPreview(val);
          return;
        }
        if (activeField) {
          activeField.setValue(val);
        }
        close();
      });
      gridEl.appendChild(card);
    }
  }

  function openFor(field) {
    activeField = field;
    readOnlyFlyout = Boolean(field?.getSourceBlock?.()?.isInFlyout);
    if (hintEl) {
      hintEl.hidden = !readOnlyFlyout;
    }
    searchEl.value = "";
    showPreview(field?.getValue?.() || "");
    renderList();
    pop.hidden = false;

    const popW = pop.offsetWidth || 440;
    const popH = pop.offsetHeight || 340;
    const anchorEl =
      field.getSvgRoot?.() || field.fieldGroup_ || field.getSourceBlock?.()?.getSvgRoot?.();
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
    if (!readOnlyFlyout) {
      requestAnimationFrame(() => searchEl.focus());
    }
  }

  function close() {
    pop.hidden = true;
    activeField = null;
  }

  searchEl.addEventListener("input", renderList);
  closeBtn?.addEventListener("click", close);
  document.addEventListener("pointerdown", (ev) => {
    if (
      !pop.hidden &&
      !pop.contains(ev.target) &&
      !ev.target.closest?.(".blocklyField")
    ) {
      close();
    }
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !pop.hidden) close();
  });

  return { openFor, close };
}
