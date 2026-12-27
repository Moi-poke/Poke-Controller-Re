// inspector.mjs - 右インスペクタ（実行・変数 / 詳細設定 / 問題 / AI履歴 / コード）＋キャンバス上バッジ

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

export function createInspector({
  workspaceGetter,
  onSelectBlock,
  onUndoAiPatch,
  onDeleteInput,
  onUpdateInputDefault,
  onOpenAddInput,
}) {
  const inputsList = document.getElementById("inputs-card-list");
  const advSection = document.getElementById("block-adv-section");
  const advTitle = document.getElementById("block-adv-title");
  const advBody = document.getElementById("block-adv-body");
  const watchBody = document.getElementById("watch-body");
  const debugLog = document.getElementById("debug-log");
  const debugChip = document.getElementById("debug-state-chip");
  const problemsList = document.getElementById("problems-list");
  const problemsCount = document.getElementById("problems-count");
  const aiHistoryEl = document.getElementById("ai-history");
  const aiCount = document.getElementById("ai-count");
  const codeView = document.getElementById("code-view");
  const badgesEl = document.getElementById("canvas-badges");
  const addInputBtn = document.getElementById("btn-add-input");

  let lastCode = "";
  let lastCodeMap = {};
  let lastDiagnostics = [];
  let lastAiHistory = [];
  let selectedBlockId = null;
  let runningBlockId = null;
  let breakpoints = new Set();

  function renderLogEmptyHint() {
    if (!debugLog) return;
    if (debugLog.childElementCount === 0) {
      debugLog.appendChild(
        el("div", { class: "log-empty" }, "試し実行や操作の記録がここに表示されます")
      );
    }
  }
  renderLogEmptyHint();

  if (addInputBtn) {
    addInputBtn.addEventListener("click", () => {
      if (typeof onOpenAddInput === "function") onOpenAddInput();
    });
  }

  // タブ切替
  const tabBtns = [...document.querySelectorAll(".tab-btn")];
  const tabPanels = {
    debug: document.getElementById("tab-debug"),
    problems: document.getElementById("tab-problems"),
    ai: document.getElementById("tab-ai"),
    code: document.getElementById("tab-code"),
  };
  for (const btn of tabBtns) {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      for (const b of tabBtns) {
        const active = b.dataset.tab === target;
        b.classList.toggle("is-active", active);
        b.setAttribute("aria-selected", String(active));
      }
      for (const [k, p] of Object.entries(tabPanels)) {
        const active = k === target;
        p.hidden = !active;
        p.classList.toggle("is-active", active);
      }
    });
  }

  document.getElementById("btn-copy-code")?.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(lastCode || "");
      appendLog("生成コードをコピーしました。", "ok");
    } catch {
      appendLog("コピーに失敗しました。", "warn");
    }
  });

  function appendLog(message, kind = "") {
    const emptyHint = debugLog.querySelector(".log-empty");
    if (emptyHint) emptyHint.remove();
    const line = el("div", kind ? { class: `log-${kind}` } : {}, message);
    debugLog.appendChild(line);
    while (debugLog.childElementCount > 120) {
      debugLog.removeChild(debugLog.firstChild);
    }
    debugLog.scrollTop = debugLog.scrollHeight;
  }

  function clearLog() {
    debugLog.innerHTML = "";
    renderLogEmptyHint();
  }

  function setDebugState(label, isWarn = false) {
    debugChip.textContent = label;
    if (label === "待機中" && !isWarn) {
      debugChip.className = "status-text-muted";
    } else {
      debugChip.className = `status-chip ${isWarn ? "chip-warn" : "chip-ok"}`;
    }
  }

  function setWaitProgress(wp) {
    const card = document.getElementById("wait-progress-card");
    const lbl = document.getElementById("wp-label");
    const rem = document.getElementById("wp-rem");
    const score = document.getElementById("wp-score");
    const bar = document.getElementById("wp-bar");
    if (!card) return;
    if (!wp || typeof wp !== "object") {
      card.hidden = true;
      return;
    }
    const modeMap = {
      appear: "出現待ち",
      gone: "消失待ち",
      press_until: "出るまで連打",
      press_until_gone: "消えるまで連打",
    };
    const mLabel = modeMap[wp.mode] || "待機中";
    if (lbl) lbl.textContent = `${mLabel}: ${wp.label || "画像"}`;
    const rSec = Math.max(0, Number(wp.remaining) || 0);
    if (rem) rem.textContent = `残り ${rSec.toFixed(1)}s`;
    const sVal = (Number(wp.score) || 0) * 100;
    const thVal = (Number(wp.threshold) || 0) * 100;
    if (score) score.textContent = `一致度 ${sVal.toFixed(1)}% / 目標 ${thVal.toFixed(1)}%`;
    if (bar) {
      const pct = thVal > 0 ? Math.min(100, Math.max(0, (sVal / thVal) * 100)) : 0;
      bar.style.width = `${pct.toFixed(1)}%`;
      bar.classList.toggle("is-hit", sVal >= thVal);
    }
    card.hidden = false;
  }

  function renderInputs(inputs) {
    inputsList.innerHTML = "";
    if (!inputs || !inputs.length) {
      inputsList.appendChild(
        el("div", { class: "input-empty" }, "実行前の設定はありません（必要な時だけ「＋ 追加」）")
      );
      return;
    }
    const card = el("div", { class: "input-card" });
    inputs.forEach((inp, idx) => {
      const row = el("div", { class: "input-row" });
      const badge = el("span", { class: "input-pill-badge", title: inp.key || "" });
      const icon = el("img", { class: "px-ico-sm", src: "./icons/settings.png", alt: "" });
      badge.appendChild(icon);
      badge.appendChild(document.createTextNode(inp.title || inp.key || "設定"));
      row.appendChild(badge);

      const inputEl = el("input", {
        class: "input-val",
        type: inp.kind === "int" || inp.kind === "float" ? "number" : "text",
        value: inp.default == null ? "" : String(inp.default),
        "aria-label": inp.title || inp.key || "設定値",
      });
      inputEl.addEventListener("change", () => {
        if (typeof onUpdateInputDefault === "function") {
          onUpdateInputDefault(idx, inputEl.value);
        }
      });
      row.appendChild(inputEl);

      const delBtn = el("button", { class: "input-row-del", type: "button", title: "削除" }, "✕");
      delBtn.addEventListener("click", () => {
        if (typeof onDeleteInput === "function") onDeleteInput(idx);
      });
      row.appendChild(delBtn);
      card.appendChild(row);
    });
    inputsList.appendChild(card);
  }

  function renderSelectedBlockAdvanced(block, spec) {
    if (!advSection || !advBody || !advTitle) return;
    const advFields = (spec?.fields || []).filter((f) => f.advanced);
    if (!block || !advFields.length) {
      advSection.hidden = true;
      advBody.innerHTML = "";
      return;
    }
    const cleanTitle = String(spec.label || spec.type).replace(/%[1-9]/g, "").trim();
    advTitle.textContent = `詳細設定: ${cleanTitle}`;
    advBody.innerHTML = "";

    for (const f of advFields) {
      const curVal = block.getFieldValue(f.name);
      if (f.type === "checkbox") {
        const lbl = el("label", { class: "check-row" });
        const cb = el("input", { type: "checkbox" });
        cb.checked = curVal === true || curVal === "TRUE";
        cb.addEventListener("change", () => {
          block.setFieldValue(cb.checked ? "TRUE" : "FALSE", f.name);
        });
        lbl.appendChild(cb);
        lbl.appendChild(el("span", {}, f.label || f.name));
        advBody.appendChild(lbl);
      } else if (f.type === "dropdown" && Array.isArray(f.options) && f.options.length) {
        const row = el("label", { class: "field-row" }, f.label || f.name);
        const sel = el("select");
        for (const opt of f.options) {
          const o = el("option", { value: opt.value }, opt.label || opt.value);
          if (String(opt.value) === String(curVal)) o.selected = true;
          sel.appendChild(o);
        }
        sel.addEventListener("change", () => {
          block.setFieldValue(sel.value, f.name);
        });
        row.appendChild(sel);
        advBody.appendChild(row);
      } else if (f.type === "number") {
        const row = el("label", { class: "field-row" }, f.label || f.name);
        const inp = el("input", {
          type: "number",
          value: curVal == null ? "" : String(curVal),
          step: "any",
        });
        if (f.min != null) inp.setAttribute("min", String(f.min));
        if (f.max != null) inp.setAttribute("max", String(f.max));
        inp.addEventListener("change", () => {
          block.setFieldValue(Number(inp.value), f.name);
        });
        row.appendChild(inp);
        advBody.appendChild(row);
      } else {
        const row = el("label", { class: "field-row" }, f.label || f.name);
        const inp = el("input", {
          type: "text",
          value: curVal == null ? "" : String(curVal),
          placeholder: f.type === "crop_picker" ? "x1,y1,x2,y2（空なら全画面）" : "",
        });
        inp.addEventListener("change", () => {
          block.setFieldValue(inp.value.trim(), f.name);
        });
        row.appendChild(inp);
        advBody.appendChild(row);
      }
    }
    advSection.hidden = false;
  }

  function renderWatch(vars) {
    watchBody.innerHTML = "";
    if (!vars || !vars.length) {
      const tr = el("tr");
      tr.appendChild(el("td", { colspan: "2", style: "color:var(--text-muted);" }, "実行中に変数値を表示します"));
      watchBody.appendChild(tr);
      return;
    }
    for (const v of vars) {
      const tr = el("tr");
      tr.appendChild(el("td", {}, v.name));
      tr.appendChild(el("td", v.changed ? { class: "watch-changed" } : {}, String(v.value)));
      watchBody.appendChild(tr);
    }
  }

  function renderDiagnostics(diags) {
    lastDiagnostics = Array.isArray(diags) ? diags : [];
    problemsList.innerHTML = "";
    problemsCount.textContent = String(lastDiagnostics.length);
    problemsCount.hidden = lastDiagnostics.length === 0;
    if (!lastDiagnostics.length) {
      problemsList.appendChild(el("div", { class: "empty-state" }, "問題は見つかっていません ✓"));
      renderCanvasBadges();
      return;
    }
    for (const d of lastDiagnostics) {
      const isErr = d.level === "error";
      const card = el("button", {
        class: `prob-card${isErr ? " is-error" : ""}`,
        type: "button",
      });
      card.appendChild(el("div", { class: "prob-title" }, `${isErr ? "✕" : "⚠"} ${d.message || d.code}`));
      if (d.blockId) {
        card.appendChild(el("div", { class: "prob-detail" }, "クリックで該当ブロックを表示"));
        card.addEventListener("click", () => onSelectBlock?.(d.blockId));
      }
      problemsList.appendChild(card);
    }
    renderCanvasBadges();
  }

  function applyAiBlockOutline() {
    const ws = workspaceGetter?.();
    if (!ws) return;
    for (const blk of ws.getAllBlocks(false)) {
      blk.getSvgRoot?.()?.classList?.remove("blockly-ai-changed");
    }
    const latestAi = lastAiHistory[lastAiHistory.length - 1];
    if (latestAi && Array.isArray(latestAi.affectedBlockIds)) {
      for (const bid of latestAi.affectedBlockIds) {
        ws.getBlockById(bid)?.getSvgRoot?.()?.classList?.add("blockly-ai-changed");
      }
    }
  }

  function renderAiHistory(history) {
    lastAiHistory = Array.isArray(history) ? history : [];
    aiHistoryEl.innerHTML = "";
    aiCount.textContent = String(lastAiHistory.length);
    aiCount.hidden = lastAiHistory.length === 0;
    if (!lastAiHistory.length) {
      aiHistoryEl.appendChild(el("div", { class: "empty-state" }, "AI による変更履歴はまだありません"));
      applyAiBlockOutline();
      renderCanvasBadges();
      return;
    }
    const reversed = [...lastAiHistory].reverse();
    reversed.forEach((entry, idx) => {
      const card = el("div", { class: "ai-card" });
      const head = el("div", { class: "ai-card-head" });
      head.appendChild(el("span", {}, `rev ${entry.revision || "-"}`));
      const ts = entry.createdAt ? new Date(entry.createdAt * 1000).toLocaleTimeString("ja-JP") : "";
      head.appendChild(el("span", {}, ts));
      card.appendChild(head);
      card.appendChild(el("div", { class: "ai-card-summary" }, entry.summary || "AI による変更"));
      if (Array.isArray(entry.inverseOps) && entry.inverseOps.length > 0) {
        const undoBtn = el("button", { class: "btn btn-sm", type: "button" }, "この変更を元に戻す");
        undoBtn.addEventListener("click", () => onUndoAiPatch?.(entry, idx === 0));
        card.appendChild(undoBtn);
      }
      if (entry.affectedBlockIds && entry.affectedBlockIds.length) {
        const jumpBtn = el("button", { class: "btn btn-sm", type: "button", style: "margin-left:6px;" }, "場所を見る");
        jumpBtn.addEventListener("click", () => onSelectBlock?.(entry.affectedBlockIds[0]));
        card.appendChild(jumpBtn);
      }
      aiHistoryEl.appendChild(card);
    });
    applyAiBlockOutline();
    renderCanvasBadges();
  }

  function renderCode(code, codeMap = {}) {
    lastCode = String(code || "");
    lastCodeMap = codeMap || {};
    codeView.innerHTML = "";
    const lines = lastCode.replace(/\n$/, "").split("\n");
    lines.forEach((line, idx) => {
      const ln = idx + 1;
      const blkId = lastCodeMap[String(ln)] || null;
      const isSel = blkId && blkId === selectedBlockId;
      const isRun = blkId && blkId === runningBlockId;
      const cls = `code-line${isSel ? " is-selected" : ""}${isRun ? " is-running" : ""}`;
      const row = el("div", { class: cls });
      row.appendChild(el("span", { class: "ln" }, String(ln)));
      row.appendChild(el("span", {}, line || " "));
      if (blkId) {
        row.addEventListener("click", () => {
          selectedBlockId = blkId;
          onSelectBlock?.(blkId);
          renderCode(lastCode, lastCodeMap);
        });
      }
      codeView.appendChild(row);
    });
  }

  function applyRunningBlockOutline() {
    const ws = workspaceGetter?.();
    if (!ws) return;
    for (const blk of ws.getAllBlocks(false)) {
      blk.getSvgRoot?.()?.classList?.remove("blockly-trial-active");
    }
    if (runningBlockId) {
      ws.getBlockById(runningBlockId)?.getSvgRoot?.()?.classList?.add("blockly-trial-active");
    }
  }

  function setRunningBlock(blockId) {
    runningBlockId = blockId || null;
    applyRunningBlockOutline();
    if (lastCode) renderCode(lastCode, lastCodeMap);
  }

  function setBreakpoints(nextSet) {
    breakpoints = new Set(nextSet || []);
    renderCanvasBadges();
  }

  function highlightBlock(blockId) {
    selectedBlockId = blockId || null;
    if (lastCode) renderCode(lastCode, lastCodeMap);
  }

  function renderCanvasBadges() {
    if (!badgesEl) return;
    badgesEl.innerHTML = "";
    const ws = workspaceGetter?.();
    if (!ws) return;
    const hostRect = badgesEl.getBoundingClientRect();
    const seen = new Set();

    const warnedIds = new Set();
    for (const d of lastDiagnostics) {
      if (!d.blockId || seen.has(`d:${d.blockId}`)) continue;
      const blk = ws.getBlockById(d.blockId);
      const svg = blk?.getSvgRoot?.();
      if (!svg) continue;
      seen.add(`d:${d.blockId}`);
      warnedIds.add(d.blockId);
      const r = svg.getBoundingClientRect();
      const badge = el("div", { class: "cbadge cbadge-warn" });
      badge.appendChild(el("img", { class: "px-ico-sm", src: "./icons/warning.png", alt: "" }));
      badge.appendChild(document.createTextNode(d.code === "unknown_extension_block" ? "未導入の拡張" : "要確認"));
      badge.style.top = `${Math.max(8, r.top - hostRect.top + 4)}px`;
      badgesEl.appendChild(badge);
      const badgeW = Math.ceil(badge.getBoundingClientRect().width) || 96;
      const maxLeft = Math.max(8, hostRect.width - badgeW - 8);
      badge.style.left = `${Math.min(maxLeft, Math.max(8, r.right - hostRect.left + 8))}px`;
    }

    for (const bid of breakpoints) {
      const blk = ws.getBlockById(bid);
      const svg = blk?.getSvgRoot?.();
      if (!svg) continue;
      const r = svg.getBoundingClientRect();
      const dot = el("div", { class: "cbadge cbadge-bp", title: "ここで一時停止" });
      dot.style.left = `${Math.max(4, r.left - hostRect.left - 8)}px`;
      dot.style.top = `${Math.max(4, r.top - hostRect.top + 8)}px`;
      badgesEl.appendChild(dot);
    }

    const latestAi = lastAiHistory[lastAiHistory.length - 1];
    if (latestAi && Array.isArray(latestAi.affectedBlockIds)) {
      for (const bid of latestAi.affectedBlockIds) {
        const blk = ws.getBlockById(bid);
        const svg = blk?.getSvgRoot?.();
        if (!svg) continue;
        const r = svg.getBoundingClientRect();
        const badge = el("div", { class: "cbadge cbadge-ai" });
        badge.appendChild(el("img", { class: "px-ico-sm", src: "./icons/aisparkle.png", alt: "" }));
        badge.appendChild(document.createTextNode("AI変更"));
        const yOff = warnedIds.has(bid) ? 28 : 4;
        badge.style.top = `${Math.max(8, r.top - hostRect.top + yOff)}px`;
        badgesEl.appendChild(badge);
        const badgeW = Math.ceil(badge.getBoundingClientRect().width) || 90;
        const maxLeft = Math.max(8, hostRect.width - badgeW - 8);
        badge.style.left = `${Math.min(maxLeft, Math.max(8, r.right - hostRect.left + 8))}px`;
      }
    }
  }

  return {
    appendLog,
    clearLog,
    setDebugState,
    setWaitProgress,
    renderInputs,
    renderSelectedBlockAdvanced,
    renderWatch,
    renderDiagnostics,
    renderAiHistory,
    renderCode,
    highlightBlock,
    setRunningBlock,
    setBreakpoints,
    renderCanvasBadges,
  };
}
