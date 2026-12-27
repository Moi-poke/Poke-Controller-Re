// main.mjs - Blockly v2 エディタ本体（ビルド不要 ES Modules）
// Phase 3.5: Pack 資産/カタログ動的再取得、ハイブリッド 1-Undo、詳細設定カード、リネーム正式化、未保存ガード

import { ApiError, apiGet, apiPost, getToken } from "./api.mjs";
import {
  buildQuickIndex,
  buildToolbox,
  createBlocklyTheme,
  getBlockSpec,
  injectCategoryIcons,
  registerCatalogBlocks,
  setDynamicSources,
} from "./blocks.mjs";
import { createInputTrackModal } from "./input_track_modal.mjs";
import { createInspector } from "./inspector.mjs";
import { createLiveSync } from "./live_sync.mjs";
import {
  bindModalCloseHandlers,
  createDocMetaModal,
  createFileMenu,
  createGalleryModal,
  createInputModal,
  createQuickSearchModal,
  createRunInputsModal,
  createVisionModal,
} from "./modals.mjs";
import { bindStickPopover } from "./stick_pad.mjs";
import { bindTemplatePickerPopover } from "./template_picker.mjs";

const Blockly = globalThis.Blockly;
const THEME_KEY = "pokecon_blockly_theme";
const REC_MODE_KEY = "pokecon_blockly_rec_mode";
const REC_PREC_KEY = "pokecon_blockly_rec_prec";
const CONFIRM_INPUTS_KEY = "pokecon_blockly_confirm_inputs";
const BLOCK_ONLY_OPS = new Set([
  "set_field",
  "set_comment",
  "insert_after",
  "replace_block",
  "delete_block",
]);

function makeEmptyWorkspace() {
  return {
    blocks: {
      languageVersion: 0,
      blocks: [
        {
          type: "pokecon_program",
          id: "prog_root",
          x: 40,
          y: 40,
          fields: { NAME: "新しいコマンド" },
        },
      ],
    },
  };
}

function makeEmptyDocument(
  stem = "NewCommand",
  name = "新しいコマンド",
  scope = { kind: "standalone", pack: "" }
) {
  return {
    format: 2,
    meta: {
      stem,
      name,
      tags: ["blockly"],
      scope,
      requires: [],
      updatedBy: "human",
    },
    inputs: [],
    workspace: makeEmptyWorkspace(),
  };
}

function extractPackNames(workspaces) {
  const set = new Set();
  for (const w of workspaces || []) {
    if (w.scope?.kind === "pack" && w.scope.pack) set.add(w.scope.pack);
  }
  return [...set].sort();
}

function scopeParam(scope) {
  return scope?.kind === "pack" ? `pack:${scope.pack}` : "standalone";
}

function isSameScopeAndStem(a, stemA, b, stemB) {
  return (
    stemA === stemB &&
    (a?.kind || "standalone") === (b?.kind || "standalone") &&
    (a?.pack || "") === (b?.pack || "")
  );
}

function applyThemeToDom(mode) {
  document.documentElement.setAttribute("data-theme", mode);
  const btn = document.getElementById("btn-theme");
  if (btn) btn.textContent = mode === "dark" ? "☀" : "☾";
  try {
    localStorage.setItem(THEME_KEY, mode);
  } catch {
    // ignore
  }
}

function applyBlocklyThemeSafe(workspace, mode) {
  if (!workspace) return;
  const theme = createBlocklyTheme(mode);
  try {
    workspace.setTheme(theme);
    const mgr = workspace.getThemeManager?.();
    if (mgr?.refreshTheme) mgr.refreshTheme();
  } catch {
    // Blockly v13 で refreshTheme が例外を投げる場合があるため握り潰してグリッド色を直接更新
  }
  const gridColor = mode === "dark" ? "#252C38" : "#CFD8E3";
  for (const line of document.querySelectorAll("#blockly-host .blocklyMainBackground + g line")) {
    line.setAttribute("stroke", gridColor);
  }
}

/**
 * Blockly API 経由の差分適用（workspaces.load による clearUndo を避けるため）。
 * 1 つでも安全に適用できなければ false を返す。
 */
function applyBlockOpsIncrementally(workspace, ops, groupId) {
  if (!workspace || !Array.isArray(ops) || !ops.length) return false;
  if (!ops.every((o) => BLOCK_ONLY_OPS.has(o.op))) return false;
  try {
    Blockly.Events.setGroup(groupId || "ai_patch");
    for (const op of ops) {
      const targetId = op.blockId || op.block_id;
      const blk = targetId ? workspace.getBlockById(targetId) : null;
      if (op.op === "set_field") {
        if (!blk || !op.field) return false;
        blk.setFieldValue(op.value, op.field);
      } else if (op.op === "set_comment") {
        if (!blk) return false;
        blk.setCommentText(op.value == null ? null : String(op.value));
      } else if (op.op === "delete_block") {
        if (!blk) return false;
        blk.dispose(true);
      } else if (op.op === "insert_after") {
        if (!blk || !op.block || !blk.nextConnection) return false;
        const oldTarget = blk.nextConnection.targetBlock();
        const created = Blockly.serialization.blocks.append(op.block, workspace);
        if (!created || !created.previousConnection) return false;
        blk.nextConnection.connect(created.previousConnection);
        if (oldTarget && oldTarget.previousConnection) {
          let tail = created;
          while (tail.nextConnection?.targetBlock()) {
            tail = tail.nextConnection.targetBlock();
          }
          if (tail.nextConnection) {
            tail.nextConnection.connect(oldTarget.previousConnection);
          }
        }
      } else if (op.op === "replace_block") {
        if (!blk || !op.block) return false;
        const prevConn = blk.previousConnection?.targetConnection || null;
        const nextBlock = blk.nextConnection?.targetBlock() || null;
        const outputConn = blk.outputConnection?.targetConnection || null;
        const xy = blk.getRelativeToSurfaceXY();
        blk.dispose(false);
        const created = Blockly.serialization.blocks.append(op.block, workspace);
        if (!created) return false;
        if (prevConn && created.previousConnection) {
          prevConn.connect(created.previousConnection);
        } else if (outputConn && created.outputConnection) {
          outputConn.connect(created.outputConnection);
        } else if (xy) {
          created.moveBy(xy.x, xy.y);
        }
        if (nextBlock && nextBlock.previousConnection && created.nextConnection) {
          created.nextConnection.connect(nextBlock.previousConnection);
        }
      } else {
        return false;
      }
    }
    return true;
  } catch {
    return false;
  } finally {
    Blockly.Events.setGroup(false);
  }
}

async function boot() {
  bindModalCloseHandlers();

  const wsPane = document.getElementById("ws-pane");
  const host = document.getElementById("blockly-host");
  const connDot = document.getElementById("conn-dot");
  const dirtyBadge = document.getElementById("dirty-badge");
  const extBanner = document.getElementById("external-edit-banner");
  const aiToast = document.getElementById("ai-toast");
  const aiToastText = document.getElementById("ai-toast-text");
  const inspectorEl = document.getElementById("inspector");
  const splitterEl = document.getElementById("splitter");
  const togglePanelBtn = document.getElementById("btn-toggle-panel");

  let themeMode = "light";
  try {
    themeMode = localStorage.getItem(THEME_KEY) === "dark" ? "dark" : "light";
  } catch {
    themeMode = "light";
  }
  applyThemeToDom(themeMode);

  let catalog = { categories: [], blocks: [], extensions: [] };
  let assets = { scenes: [], regions: [], templates: [], watch: [], commands: [] };
  let workspaces = [];
  let currentDoc = makeEmptyDocument();
  let currentRevision = 1;
  let currentDirty = false;
  let currentAiHistory = [];
  let lastAiPatchInfo = null; // { usedNativeUndo: boolean, entry }
  let workspace = null;
  let toastTimer = null;
  let currentRunId = 0;
  let trialPaused = false;
  let recordContaminatedNotified = false;
  let lastTrialCursor = 0;
  const breakpoints = new Set();

  const stickPopover = bindStickPopover(wsPane);
  const templatePopover = bindTemplatePickerPopover(wsPane, {
    getTemplates: () => assets.templates || [],
    getScopeContext: () => ({
      scope: scopeParam(currentDoc.meta.scope),
      requires: currentDoc.meta.requires || [],
    }),
    getToken,
  });

  const vtCardEl = document.getElementById("vision-test-card");
  const vtBadgeEl = document.getElementById("vt-badge");
  const vtTitleEl = document.getElementById("vt-title");
  const vtBodyEl = document.getElementById("vt-body");
  document.getElementById("vt-close")?.addEventListener("click", () => {
    if (vtCardEl) vtCardEl.hidden = true;
  });

  function showVisionTestResult({ status, badge, title, body }) {
    if (!vtCardEl || !vtBadgeEl || !vtTitleEl || !vtBodyEl) return;
    vtCardEl.classList.remove("is-ok", "is-ng", "is-err");
    vtBadgeEl.classList.remove("chip-ok", "chip-warn", "chip-err");
    if (status === "ok") {
      vtCardEl.classList.add("is-ok");
      vtBadgeEl.classList.add("chip-ok");
    } else if (status === "ng") {
      vtCardEl.classList.add("is-ng");
      vtBadgeEl.classList.add("chip-warn");
    } else {
      vtCardEl.classList.add("is-err");
      vtBadgeEl.classList.add("chip-err");
    }
    vtBadgeEl.textContent = badge;
    vtTitleEl.textContent = title;
    vtBodyEl.textContent = body;
    vtCardEl.hidden = false;
  }

  async function testVisionBlockOnCurrentScreen(block) {
    const spec = getBlockSpec(block.type);
    const title = spec?.label || block.type;
    const sc = scopeParam(currentDoc.meta.scope);
    const reqs = Array.isArray(currentDoc.meta.requires) ? currentDoc.meta.requires : [];
    const crop = String(block.getFieldValue("CROP") || "").trim() || null;

    showVisionTestResult({
      status: "ng",
      badge: "確認中",
      title,
      body: "今の画面を取得して判定しています…",
    });

    try {
      if (block.type === "pokecon_vision_color") {
        const res = await apiPost("/api/vision/hsv/test", {
          lower: [
            Number(block.getFieldValue("H1") ?? 0),
            Number(block.getFieldValue("S1") ?? 0),
            Number(block.getFieldValue("V1") ?? 0),
          ],
          upper: [
            Number(block.getFieldValue("H2") ?? 179),
            Number(block.getFieldValue("S2") ?? 255),
            Number(block.getFieldValue("V2") ?? 255),
          ],
          threshold: Number(block.getFieldValue("RATIO") ?? 0.6),
          crop,
          mode: "mask",
        });
        const ok = Boolean(res.matched);
        const pct = ((Number(res.ratio) || 0) * 100).toFixed(1);
        const thPct = ((Number(res.threshold) || 0) * 100).toFixed(1);
        const msg = `一致割合 ${pct}%（しきい値 ${thPct}%）`;
        showVisionTestResult({
          status: ok ? "ok" : "ng",
          badge: ok ? "一致" : "不一致",
          title,
          body: msg,
        });
        inspector.appendLog(`[判定テスト] ${title}: ${msg}`, ok ? "ok" : "warn");
        return;
      }

      if (block.type === "pokecon_screen_ocr") {
        const region = String(block.getFieldValue("REGION") || "").trim() || null;
        const expect = String(block.getFieldValue("EXPECT") || "");
        const res = await apiPost("/api/vision/ocr/test", {
          scope: sc,
          requires: reqs,
          region,
          crop,
          expect,
        });
        if (!res.available) {
          const msg = res.error || "この環境では OCR を利用できません。";
          showVisionTestResult({ status: "err", badge: "不可", title, body: msg });
          inspector.appendLog(`[判定テスト] ${title}: ${msg}`, "warn");
          return;
        }
        const ok = Boolean(res.matched);
        const readTxt = String(res.text || "").trim() || "（読み取り文字なし）";
        const msg = expect ? `読取: ${readTxt} / 含む「${expect}」` : `読取: ${readTxt}`;
        showVisionTestResult({
          status: ok ? "ok" : "ng",
          badge: ok ? "一致" : "不一致",
          title,
          body: msg,
        });
        inspector.appendLog(`[判定テスト] ${title}: ${msg}`, ok ? "ok" : "warn");
        return;
      }

      const tpl = String(block.getFieldValue("TEMPLATE") || "").trim();
      if (!tpl) {
        const msg = "先にテンプレート画像を選択してください。";
        showVisionTestResult({ status: "err", badge: "未設定", title, body: msg });
        return;
      }
      const res = await apiPost("/api/vision/template/test", {
        scope: sc,
        requires: reqs,
        template: tpl,
        threshold: Number(block.getFieldValue("THRESHOLD") ?? 0.7),
        useGray: Boolean(
          block.getFieldValue("USE_GRAY") === true ||
            block.getFieldValue("USE_GRAY") === "TRUE"
        ),
        crop,
      });
      if (res.status !== "ok") {
        const msg = res.message || "テンプレート判定に失敗しました。";
        showVisionTestResult({ status: "err", badge: "エラー", title, body: msg });
        inspector.appendLog(`[判定テスト] ${title}: ${msg}`, "warn");
        return;
      }
      const ok = Boolean(res.matched);
      const pct = ((Number(res.score) || 0) * 100).toFixed(1);
      const thPct = ((Number(res.threshold) || 0) * 100).toFixed(1);
      const msg = `一致度 ${pct}%（目標 ${thPct}% / ${res.count ?? 0} 件）`;
      showVisionTestResult({
        status: ok ? "ok" : "ng",
        badge: ok ? "一致" : "不一致",
        title,
        body: msg,
      });
      inspector.appendLog(`[判定テスト] ${title}: ${msg}`, ok ? "ok" : "warn");
    } catch (err) {
      const msg = err?.message || "判定テストに失敗しました（カメラ接続を確認）。";
      showVisionTestResult({ status: "err", badge: "未接続", title, body: msg });
      inspector.appendLog(`[判定テスト] ${title}: ${msg}`, "warn");
    }
  }

  function setDirty(dirty) {
    currentDirty = Boolean(dirty);
    dirtyBadge.hidden = !currentDirty;
  }

  function confirmDiscardIfDirty(actionQuestion = "切り替えますか？") {
    if (!currentDirty) return true;
    const q = /[？?]$/.test(actionQuestion) ? actionQuestion : `${actionQuestion}しますか？`;
    return globalThis.confirm(
      `未保存の変更があります。保存せずに${q}`
    );
  }

  globalThis.addEventListener("beforeunload", (ev) => {
    if (!currentDirty) return;
    ev.preventDefault();
    ev.returnValue = "";
  });

  function showToast(text, { showUndo = false } = {}) {
    aiToastText.textContent = text;
    const undoBtn = document.getElementById("ai-toast-undo");
    if (undoBtn) undoBtn.hidden = !showUndo;
    aiToast.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      aiToast.hidden = true;
    }, 6000);
  }

  async function undoAiPatchViaServer(entry) {
    if (!entry || !Array.isArray(entry.inverseOps) || !entry.inverseOps.length) return;
    liveSync.cancelPending();
    try {
      const res = await apiPost("/api/workspace/patch", {
        scope: scopeParam(currentDoc.meta.scope),
        stem: currentDoc.meta.stem,
        baseRevision: currentRevision,
        summary: `取り消し: ${entry.summary || "AI 変更"}`,
        ops: entry.inverseOps,
      });
      if (res?.document) {
        currentDoc = res.document;
        currentRevision = res.revision || currentRevision + 1;
        currentAiHistory = res.aiHistory || currentAiHistory;
        setDirty(Boolean(res.dirty));
        setDynamicSources(assets, currentDoc.inputs || []);
        loadWorkspaceQuietly(currentDoc.workspace);
        inspector.renderInputs(currentDoc.inputs || []);
        inspector.renderAiHistory(currentAiHistory);
        inspector.renderCode(res.code || "", res.codeMap || {});
        inspector.renderDiagnostics(res.diagnostics || []);
        inspector.appendLog("AI の変更を元に戻しました。", "ok");
      }
    } catch (err) {
      showToast(`元に戻せませんでした: ${err.message}`);
    }
  }

  const inspector = createInspector({
    workspaceGetter: () => workspace,
    onSelectBlock: (blkId) => {
      if (!workspace) return;
      const blk = workspace.getBlockById(blkId);
      if (blk) {
        blk.select?.();
        workspace.centerOnBlock?.(blkId);
        inspector.highlightBlock(blkId);
        inspector.renderSelectedBlockAdvanced(blk, getBlockSpec(blk.type));
      }
    },
    onUndoAiPatch: (entry, isLatest) => {
      const hasNativeUndo = (workspace?.getUndoStack?.()?.length ?? 0) > 0;
      if (isLatest && lastAiPatchInfo?.usedNativeUndo && hasNativeUndo) {
        workspace?.undo(false);
        lastAiPatchInfo = null;
        void refreshPreview();
      } else {
        undoAiPatchViaServer(entry);
      }
    },
    onDeleteInput: (idx) => {
      currentDoc.inputs.splice(idx, 1);
      rebuildToolboxAndInputs();
      liveSync.scheduleSync();
    },
    onUpdateInputDefault: (idx, rawVal) => {
      const target = currentDoc.inputs[idx];
      if (!target) return;
      if (target.kind === "int") target.default = Number.parseInt(rawVal || "0", 10) || 0;
      else if (target.kind === "float") target.default = Number.parseFloat(rawVal || "0") || 0;
      else if (target.kind === "bool") target.default = String(rawVal).toLowerCase() === "true";
      else target.default = rawVal;
      liveSync.scheduleSync();
    },
    onOpenAddInput: () => inputModal.open(),
  });

  document.getElementById("ai-toast-undo")?.addEventListener("click", () => {
    aiToast.hidden = true;
    const hasNativeUndo = (workspace?.getUndoStack?.()?.length ?? 0) > 0;
    if (lastAiPatchInfo?.usedNativeUndo && hasNativeUndo) {
      workspace?.undo(false);
      lastAiPatchInfo = null;
      void refreshPreview();
    } else if (lastAiPatchInfo?.entry) {
      undoAiPatchViaServer(lastAiPatchInfo.entry);
    }
  });

  function snapshotDocument() {
    if (workspace) {
      currentDoc.workspace = Blockly.serialization.workspaces.save(workspace);
    }
    return currentDoc;
  }

  async function fetchScopedContext(scope, requires = []) {
    const sc = scopeParam(scope);
    const reqParam = Array.isArray(requires) && requires.length ? requires.join(",") : "";
    const packParam = scope?.kind === "pack" ? scope.pack : "";
    const [catRes, assetRes] = await Promise.all([
      apiGet(
        `/api/catalog?scope=${encodeURIComponent(sc)}&requires=${encodeURIComponent(reqParam)}`
      ),
      apiGet(
        `/api/assets?pack=${encodeURIComponent(packParam)}&requires=${encodeURIComponent(reqParam)}`
      ),
    ]);
    catalog = catRes;
    assets = assetRes;
  }

  function openCropModalForField(field) {
    const blk = field?.getSourceBlock?.();
    if (!blk) return;
    const mode =
      blk.type === "pokecon_vision_color"
        ? "hsv"
        : blk.type === "pokecon_screen_ocr"
          ? "ocr"
          : "template";
    visionModal.open({ mode, targetBlock: blk });
  }

  function rebuildToolboxAndInputs() {
    registerCatalogBlocks(
      catalog,
      assets,
      currentDoc.inputs || [],
      (field) => stickPopover.openFor(field),
      (field) => templatePopover.openFor(field),
      openCropModalForField
    );
    if (workspace) {
      workspace.updateToolbox(buildToolbox(catalog, currentDoc.inputs || []));
      injectCategoryIcons(catalog);
    }
    inspector.renderInputs(currentDoc.inputs || []);
  }

  async function refreshPreview() {
    const doc = snapshotDocument();
    try {
      const p = await apiPost("/api/workspace/preview", { document: doc });
      inspector.renderCode(p.code || "", p.codeMap || {});
      inspector.renderDiagnostics(p.diagnostics || []);
    } catch {
      // ignore preview error
    }
  }

  const liveSync = createLiveSync({
    getCurrentDocument: snapshotDocument,
    getRevision: () => currentRevision,
    setRevision: (rev) => {
      currentRevision = rev;
    },
    setDirty,
    onPreviewResult: (preview) => {
      inspector.renderCode(preview.code || "", preview.codeMap || {});
      inspector.renderDiagnostics(preview.diagnostics || []);
    },
    onAiPatchReceived: async (data) => {
      if (!data || !data.document) return;
      if (!isSameScopeAndStem(data.scope, data.scope?.stem, currentDoc.meta.scope, currentDoc.meta.stem)) {
        return;
      }
      liveSync.cancelPending();
      const patch = data.patch || {};
      currentRevision = typeof data.revision === "number" ? data.revision : currentRevision + 1;
      currentDoc = data.document;
      currentAiHistory = [...currentAiHistory, patch];

      let usedNativeUndo = false;
      liveSync.setSuppress(true);
      try {
        usedNativeUndo = applyBlockOpsIncrementally(
          workspace,
          patch.ops,
          patch.patchId || "ai_patch"
        );
        if (!usedNativeUndo) {
          loadWorkspaceQuietly(currentDoc.workspace);
        }
      } finally {
        setTimeout(() => liveSync.setSuppress(false), 0);
      }
      lastAiPatchInfo = { usedNativeUndo, entry: patch };
      setDirty(true);
      setDynamicSources(assets, currentDoc.inputs || []);
      fileMenu.setCurrentHeader(currentDoc.meta.scope, currentDoc.meta.name || currentDoc.meta.stem);
      inspector.renderInputs(currentDoc.inputs || []);
      inspector.renderAiHistory(currentAiHistory);
      inspector.appendLog(`AI変更を反映しました: ${patch.summary || "更新"}`, "ok");
      showToast(`✦ ${patch.summary || "AI がブロックを変更しました"}`, { showUndo: true });
      await refreshPreview();
    },
    onRemoteSessionSynced: async (data) => {
      if (!data || !data.document) return;
      if (!isSameScopeAndStem(data.scope, data.scope?.stem, currentDoc.meta.scope, currentDoc.meta.stem)) {
        return;
      }
      if (typeof data.revision === "number" && data.revision <= currentRevision) {
        return;
      }
      liveSync.cancelPending();
      currentRevision = typeof data.revision === "number" ? data.revision : currentRevision;
      currentDoc = data.document;
      setDirty(Boolean(data.dirty));
      setDynamicSources(assets, currentDoc.inputs || []);
      if (lastAiPatchInfo) lastAiPatchInfo.usedNativeUndo = false;
      loadWorkspaceQuietly(currentDoc.workspace);
      fileMenu.setCurrentHeader(currentDoc.meta.scope, currentDoc.meta.name || currentDoc.meta.stem);
      inspector.renderInputs(currentDoc.inputs || []);
      await refreshPreview();
    },
    onRemoteSessionSaved: (data) => {
      void refreshWorkspaces();
      if (!isSameScopeAndStem(data?.scope, data?.scope?.stem, currentDoc.meta.scope, currentDoc.meta.stem)) {
        return;
      }
      liveSync.cancelPending();
      if (typeof data.revision === "number") currentRevision = data.revision;
      if (data.pySha256) currentDoc.meta.pySha256 = data.pySha256;
      setDirty(false);
      extBanner.hidden = true;
    },
    onRevisionConflict: async () => {
      inspector.appendLog("他で更新されたため最新状態を再同期しました。", "warn");
      showToast("他での編集を検知し、最新状態を再読込しました。");
      await openWorkspaceItem(
        { stem: currentDoc.meta.stem, scope: currentDoc.meta.scope },
        true,
        { skipDirtyConfirm: true }
      );
    },
    onExtensionReloaded: async () => {
      await fetchScopedContext(currentDoc.meta.scope, currentDoc.meta.requires);
      rebuildToolboxAndInputs();
      inspector.appendLog("拡張ブロックを再読込しました。", "ok");
    },
    onAssetsChanged: async () => {
      await fetchScopedContext(currentDoc.meta.scope, currentDoc.meta.requires);
      setDynamicSources(assets, currentDoc.inputs || []);
      rebuildToolboxAndInputs();
    },
    onTrialState: (state) => applyTrialState(state),
    onRecordState: (state) => applyRecordState(state),
    onConnectionChange: (online) => {
      connDot.classList.toggle("is-offline", !online);
      connDot.title = online ? "本体・エディタ接続中" : "エディタ再接続待ち";
    },
  });

  function repairBlockExtraState(block) {
    if (!block || typeof block !== "object") return;
    const inputs = block.inputs && typeof block.inputs === "object" ? block.inputs : null;
    if (block.type === "controls_if" && inputs) {
      const hasElseInput = Object.prototype.hasOwnProperty.call(inputs, "ELSE");
      let maxElseIf = 0;
      for (const key of Object.keys(inputs)) {
        const m = /^(?:IF|DO)(\d+)$/.exec(key);
        if (m) {
          const idx = Number.parseInt(m[1], 10);
          if (idx > maxElseIf) maxElseIf = idx;
        }
      }
      if (hasElseInput || maxElseIf > 0) {
        const extra =
          block.extraState && typeof block.extraState === "object"
            ? { ...block.extraState }
            : {};
        if (hasElseInput && !extra.hasElse) {
          extra.hasElse = true;
        }
        if (maxElseIf > 0) {
          const cur = Number.isInteger(extra.elseIfCount) ? extra.elseIfCount : 0;
          if (cur < maxElseIf) {
            extra.elseIfCount = maxElseIf;
          }
        }
        block.extraState = extra;
      }
    }
    if (inputs) {
      for (const conn of Object.values(inputs)) {
        if (!conn || typeof conn !== "object") continue;
        if (conn.block) repairBlockExtraState(conn.block);
        if (conn.shadow) repairBlockExtraState(conn.shadow);
      }
    }
    if (block.next && typeof block.next === "object" && block.next.block) {
      repairBlockExtraState(block.next.block);
    }
  }

  function normalizeWorkspaceForLoad(wsState) {
    const base = wsState || makeEmptyWorkspace();
    let cloned;
    try {
      cloned = structuredClone(base);
    } catch (_err) {
      cloned = JSON.parse(JSON.stringify(base));
    }
    const tops = cloned?.blocks?.blocks;
    if (Array.isArray(tops)) {
      for (const top of tops) {
        repairBlockExtraState(top);
      }
    }
    return cloned;
  }

  function loadWorkspaceQuietly(wsState) {
    liveSync.setSuppress(true);
    Blockly.Events.disable();
    try {
      Blockly.serialization.workspaces.load(normalizeWorkspaceForLoad(wsState), workspace);
    } finally {
      Blockly.Events.enable();
      setTimeout(() => liveSync.setSuppress(false), 0);
    }
  }

  function loadDocumentIntoWorkspace(
    doc,
    {
      revision = 1,
      dirty = false,
      externalPyModified = false,
      aiHistory = [],
      code = "",
      codeMap = {},
      diagnostics = [],
    } = {}
  ) {
    liveSync.cancelPending();
    currentDoc = doc;
    currentRevision = revision;
    currentAiHistory = Array.isArray(aiHistory) ? aiHistory : [];
    lastAiPatchInfo = null;
    setDirty(dirty);
    extBanner.hidden = !externalPyModified;
    fileMenu.setCurrentHeader(currentDoc.meta.scope, currentDoc.meta.name || currentDoc.meta.stem);
    fileMenu.render(workspaces, currentDoc.meta.scope, currentDoc.meta.stem);
    rebuildToolboxAndInputs();
    loadWorkspaceQuietly(currentDoc.workspace);
    inspector.renderSelectedBlockAdvanced(null, null);
    inspector.renderCode(code, codeMap);
    inspector.renderDiagnostics(diagnostics);
    inspector.renderAiHistory(currentAiHistory);
    inspector.renderWatch([]);
    liveSync.reportFocus(scopeParam(currentDoc.meta.scope), currentDoc.meta.stem);
  }

  async function openWorkspaceItem(item, preferSession = true, { skipDirtyConfirm = false } = {}) {
    if (!skipDirtyConfirm && !confirmDiscardIfDirty("別のコマンドへ切り替えますか？")) return;
    if (item.legacyV1) {
      inspector.appendLog(`「${item.name || item.stem}」は旧形式（v1）のため開けません。`, "warn");
      showToast("旧形式（v1）のファイルです。このエディタでは開けません。");
      return;
    }
    try {
      const res = await apiGet(
        `/api/workspace?scope=${encodeURIComponent(scopeParam(item.scope))}&stem=${encodeURIComponent(item.stem)}&preferSession=${preferSession ? "1" : "0"}`
      );
      await fetchScopedContext(res.document?.meta?.scope, res.document?.meta?.requires);
      loadDocumentIntoWorkspace(res.document, {
        revision: res.revision,
        dirty: res.dirty,
        externalPyModified: res.externalPyModified,
        aiHistory: res.aiHistory,
        code: res.code,
        codeMap: res.codeMap,
        diagnostics: res.diagnostics,
      });
    } catch (err) {
      inspector.appendLog(`読込に失敗しました: ${err.message}`, "warn");
      showToast(`読込失敗: ${err.message}`);
    }
  }

  async function refreshWorkspaces() {
    const res = await apiGet("/api/workspaces");
    workspaces = res.workspaces || [];
    fileMenu.render(workspaces, currentDoc.meta.scope, currentDoc.meta.stem);
  }

  async function saveCurrent(forceOverwriteExternal = false) {
    liveSync.cancelPending();
    const doc = snapshotDocument();
    try {
      const res = await apiPost("/api/workspace/save", {
        document: doc,
        forceOverwriteExternal,
      });
      currentDoc.meta.pySha256 = res.pySha256 || "";
      currentRevision = res.revision || currentRevision;
      setDirty(false);
      extBanner.hidden = true;
      inspector.appendLog(
        res.pyWritten ? `保存しました: ${res.stem}.py` : "JSON のみ保存しました（未導入拡張あり）",
        "ok"
      );
      await refreshWorkspaces();
      fileMenu.setCurrentHeader(currentDoc.meta.scope, currentDoc.meta.name || currentDoc.meta.stem);
      liveSync.reportFocus(scopeParam(currentDoc.meta.scope), currentDoc.meta.stem);
      await refreshPreview();
    } catch (err) {
      if (err instanceof ApiError && err.code === "external_py_modified") {
        document.getElementById("external-confirm-modal").hidden = false;
        return;
      }
      inspector.appendLog(`保存できません: ${err.message}`, "warn");
      showToast(`保存失敗: ${err.message}`);
    }
  }

  const fileMenu = createFileMenu({
    onBeforeOpen: () => {
      void refreshWorkspaces();
    },
    onSelectWorkspace: (item) => openWorkspaceItem(item),
    onNewEmpty: () => {
      if (!confirmDiscardIfDirty("新規作成しますか？")) return;
      docMetaModal.open({
        nextMode: "new",
        name: "新しいコマンド",
        stem: "NewCommand",
        scope: { kind: "standalone", pack: "" },
        packNames: extractPackNames(workspaces),
      });
    },
    onOpenGallery: async () => {
      if (!confirmDiscardIfDirty("お手本へ切り替えますか？")) return;
      try {
        const res = await apiGet("/api/templates");
        galleryModal.open(res.templates || []);
      } catch (err) {
        showToast(`お手本取得失敗: ${err.message}`);
      }
    },
  });

  const docMetaModal = createDocMetaModal({
    onSubmit: async ({ mode, name, stem, scope }) => {
      if (mode === "new") {
        await fetchScopedContext(scope, []);
        const doc = makeEmptyDocument(stem, name, scope);
        loadDocumentIntoWorkspace(doc, { dirty: true });
        await refreshPreview();
        setTimeout(() => liveSync.scheduleSync(), 0);
      } else if (mode === "rename") {
        liveSync.cancelPending();
        try {
          // 先に最新の未保存状態を同期してからサーバ側リネーム API を呼ぶ
          const snap = snapshotDocument();
          const rootBlk = workspace?.getBlocksByType?.("pokecon_program", false)?.[0];
          if (rootBlk) {
            liveSync.setSuppress(true);
            try {
              rootBlk.setFieldValue(name, "NAME");
            } finally {
              setTimeout(() => liveSync.setSuppress(false), 0);
            }
          }
          const synced = await apiPost("/api/session/sync", {
            document: snapshotDocument(),
            baseRevision: currentRevision,
            clientId: liveSync.clientId,
          }).catch(() => null);
          if (synced?.revision) currentRevision = synced.revision;

          const res = await apiPost("/api/workspace/rename", {
            oldScope: scopeParam(snap.meta.scope),
            oldStem: snap.meta.stem,
            newScope: scopeParam(scope),
            newStem: stem,
            newName: name,
          });
          currentDoc.meta.name = name;
          currentDoc.meta.stem = stem;
          currentDoc.meta.scope = scope;
          currentDoc.meta.pySha256 = res.pySha256 || "";
          currentRevision = res.revision || currentRevision;
          setDirty(false);
          await refreshWorkspaces();
          await fetchScopedContext(scope, currentDoc.meta.requires);
          rebuildToolboxAndInputs();
          fileMenu.setCurrentHeader(scope, name);
          liveSync.reportFocus(scopeParam(scope), stem);
          await refreshPreview();
          inspector.appendLog(`名前・保存先を変更しました: ${stem}`, "ok");
        } catch (err) {
          if (err instanceof ApiError && err.code === "external_py_modified") {
            extBanner.hidden = false;
            showToast(
              "元の .py が外部で直接編集されているため名前変更できません。内容を確認するか、別名保存してください。"
            );
          } else {
            showToast(`名前変更に失敗しました: ${err.message}`);
          }
        }
      } else {
        // save-as
        currentDoc.meta.name = name;
        currentDoc.meta.stem = stem;
        currentDoc.meta.scope = scope;
        currentDoc.meta.pySha256 = "";
        fileMenu.setCurrentHeader(scope, name);
        await saveCurrent(false);
      }
    },
  });

  const galleryModal = createGalleryModal({
    onChooseTemplate: async (tpl) => {
      const cloned = JSON.parse(JSON.stringify(tpl.document));
      cloned.meta.stem = `${cloned.meta.stem || "Sample"}Copy`;
      cloned.meta.pySha256 = "";
      await fetchScopedContext(cloned.meta.scope, cloned.meta.requires);
      loadDocumentIntoWorkspace(cloned, { dirty: true });
      inspector.appendLog(`お手本「${tpl.title}」から作成しました。保存前に名前を変更できます。`, "ok");
      await refreshPreview();
      setTimeout(() => liveSync.scheduleSync(), 0);
    },
  });

  const inputModal = createInputModal({
    onAdd: (inp) => {
      if (!Array.isArray(currentDoc.inputs)) currentDoc.inputs = [];
      currentDoc.inputs.push(inp);
      rebuildToolboxAndInputs();
      liveSync.scheduleSync();
    },
  });

  const quickModal = createQuickSearchModal({
    onInsertBlock: (type) => {
      if (!workspace) return;
      const blk = workspace.newBlock(type);
      blk.initSvg();
      blk.render();
      const metrics = workspace.getMetrics?.();
      blk.moveBy((metrics?.viewLeft || 0) + 120, (metrics?.viewTop || 0) + 120);
      blk.select?.();
      liveSync.scheduleSync();
    },
  });

  const runInputsModal = createRunInputsModal({
    onConfirm: (values, meta) => {
      startTrial(values, meta || {});
    },
  });

  const visionModal = createVisionModal({
    getToken,
    getScopeContext: () => ({
      scope: scopeParam(currentDoc.meta.scope),
      requires: currentDoc.meta.requires || [],
    }),
    onApply: ({
      mode,
      targetBlock,
      crop,
      regionName,
      templateName,
      threshold,
      useGray,
      hsv,
      hsvRatio,
      expect,
    }) => {
      if (!workspace) return;
      let type = "pokecon_screen_ocr";
      let fields = { REGION: regionName || "", CROP: regionName ? "" : crop, EXPECT: expect };
      if (mode === "template") {
        type = "pokecon_vision_wait_appear";
        fields = {
          TEMPLATE: templateName || "",
          THRESHOLD: threshold,
          USE_GRAY: useGray,
          CROP: crop,
        };
      } else if (mode === "hsv") {
        type = "pokecon_vision_color";
        fields = {
          H1: hsv?.h1 ?? 0,
          S1: hsv?.s1 ?? 0,
          V1: hsv?.v1 ?? 0,
          H2: hsv?.h2 ?? 179,
          S2: hsv?.s2 ?? 255,
          V2: hsv?.v2 ?? 255,
          RATIO: hsvRatio ?? 0.6,
          CROP: crop,
        };
      }
      if (targetBlock) {
        Blockly.Events.setGroup("vision_apply");
        try {
          for (const [k, v] of Object.entries(fields)) {
            try {
              targetBlock.setFieldValue(v, k);
            } catch {
              // ignore missing field
            }
          }
        } finally {
          Blockly.Events.setGroup(false);
        }
        inspector.appendLog("実画面の設定をブロックへ反映しました。", "ok");
      } else {
        const blk = workspace.newBlock(type);
        for (const [k, v] of Object.entries(fields)) {
          try {
            blk.setFieldValue(v, k);
          } catch {
            // ignore missing field
          }
        }
        blk.initSvg();
        blk.render();
        blk.moveBy(160, 140);
        blk.select?.();
        inspector.appendLog(`実画面モーダルからブロックを追加しました（${type}）。`, "ok");
      }
      liveSync.scheduleSync();
    },
  });

  // 初期データ読込
  try {
    const [health, wsRes] = await Promise.all([
      apiGet("/api/health"),
      apiGet("/api/workspaces"),
    ]);
    connDot.classList.toggle("is-offline", !health.connected);
    connDot.title = health.connected ? "本体接続中" : "本体未接続（編集・保存は可能）";
    workspaces = wsRes.workspaces || [];
    const firstV2 = workspaces.find((w) => !w.legacyV1);
    await fetchScopedContext(firstV2?.scope || currentDoc.meta.scope, []);
  } catch (err) {
    inspector.appendLog(`初期化に失敗しました: ${err.message}`, "warn");
  }

  registerCatalogBlocks(
    catalog,
    assets,
    currentDoc.inputs || [],
    (field) => stickPopover.openFor(field),
    (field) => templatePopover.openFor(field),
    openCropModalForField
  );

  workspace = Blockly.inject(host, {
    toolbox: buildToolbox(catalog, currentDoc.inputs || []),
    theme: createBlocklyTheme(themeMode),
    renderer: "zelos",
    grid: { spacing: 24, length: 3, colour: themeMode === "dark" ? "#252C38" : "#CFD8E3", snap: true },
    zoom: { controls: true, wheel: true, startScale: 0.85, maxScale: 1.8, minScale: 0.4 },
    trashcan: true,
    media: "/vendor/blockly/media/",
  });
  injectCategoryIcons(catalog);

  workspace.registerButtonCallback("OPEN_VISION_MODAL", () => visionModal.open());
  workspace.registerButtonCallback("ADD_RUNTIME_INPUT", () => inputModal.open());
  workspace.registerButtonCallback("ADD_VARIABLE", () => {
    Blockly.Variables.createVariableButtonHandler(workspace);
  });

  // コンテキストメニュー（ブレークポイント / ここまで実行 / 実画面調整）
  const VISION_BLOCK_TYPES = new Set([
    "pokecon_vision_contains",
    "pokecon_vision_count",
    "pokecon_vision_position",
    "pokecon_vision_wait_appear",
    "pokecon_vision_wait_gone",
    "pokecon_vision_wait_count",
    "pokecon_vision_press_until",
    "pokecon_vision_press_until_gone",
    "pokecon_vision_color",
    "pokecon_screen_ocr",
  ]);
  if (Blockly.ContextMenuRegistry?.registry) {
    if (!Blockly.ContextMenuRegistry.registry.getItem("pokecon_toggle_breakpoint")) {
      Blockly.ContextMenuRegistry.registry.register({
        displayText: (scope) =>
          breakpoints.has(scope.block?.id) ? "一時停止を解除" : "ここで一時停止（ブレークポイント）",
        preconditionFn: (scope) =>
          scope.block && scope.block.previousConnection ? "enabled" : "hidden",
        callback: async (scope) => {
          const bid = scope.block?.id;
          if (!bid) return;
          if (breakpoints.has(bid)) breakpoints.delete(bid);
          else breakpoints.add(bid);
          inspector.setBreakpoints(breakpoints);
          try {
            await apiPost("/api/trial/control", {
              action: "breakpoints",
              breakpoints: [...breakpoints],
            });
          } catch {
            // 実行前でもローカル集合は保持する
          }
        },
        scopeType: Blockly.ContextMenuRegistry.ScopeType.BLOCK,
        id: "pokecon_toggle_breakpoint",
        weight: 210,
      });
    }
    if (!Blockly.ContextMenuRegistry.registry.getItem("pokecon_run_to_block")) {
      Blockly.ContextMenuRegistry.registry.register({
        displayText: () => "ここまで実行",
        preconditionFn: (scope) =>
          scope.block && scope.block.previousConnection ? "enabled" : "hidden",
        callback: (scope) => {
          if (!scope.block?.id) return;
          if (currentRunId > 0) {
            apiPost("/api/trial/control", {
              runId: currentRunId,
              action: "run_to",
              runTo: scope.block.id,
            }).catch(() => {});
          } else {
            triggerTrialRun({ runTo: scope.block.id });
          }
        },
        scopeType: Blockly.ContextMenuRegistry.ScopeType.BLOCK,
        id: "pokecon_run_to_block",
        weight: 211,
      });
    }
    if (!Blockly.ContextMenuRegistry.registry.getItem("pokecon_open_vision_for_block")) {
      Blockly.ContextMenuRegistry.registry.register({
        displayText: () => "実画面で条件を調整...",
        preconditionFn: (scope) =>
          scope.block && VISION_BLOCK_TYPES.has(scope.block.type) ? "enabled" : "hidden",
        callback: (scope) => {
          const blk = scope.block;
          if (!blk) return;
          const mode =
            blk.type === "pokecon_vision_color"
              ? "hsv"
              : blk.type === "pokecon_screen_ocr"
                ? "ocr"
                : "template";
          visionModal.open({ mode, targetBlock: blk });
        },
        scopeType: Blockly.ContextMenuRegistry.ScopeType.BLOCK,
        id: "pokecon_open_vision_for_block",
        weight: 212,
      });
    }
    if (!Blockly.ContextMenuRegistry.registry.getItem("pokecon_test_vision_block")) {
      Blockly.ContextMenuRegistry.registry.register({
        displayText: () => "🔍 今の画面で判定テスト",
        preconditionFn: (scope) =>
          scope.block &&
          !scope.block.isInFlyout &&
          VISION_BLOCK_TYPES.has(scope.block.type)
            ? "enabled"
            : "hidden",
        callback: (scope) => {
          if (scope.block) testVisionBlockOnCurrentScreen(scope.block);
        },
        scopeType: Blockly.ContextMenuRegistry.ScopeType.BLOCK,
        id: "pokecon_test_vision_block",
        weight: 211,
      });
    }
    if (!Blockly.ContextMenuRegistry.registry.getItem("pokecon_input_track_edit")) {
      Blockly.ContextMenuRegistry.registry.register({
        displayText: () => "✂ トリム / 分割...",
        preconditionFn: (scope) =>
          scope.block && scope.block.type === "pokecon_input_play" ? "enabled" : "hidden",
        callback: (scope) => {
          if (scope.block) openInputTrackModal(scope.block);
        },
        scopeType: Blockly.ContextMenuRegistry.ScopeType.BLOCK,
        id: "pokecon_input_track_edit",
        weight: 213,
      });
    }
    if (!Blockly.ContextMenuRegistry.registry.getItem("pokecon_input_track_expand")) {
      Blockly.ContextMenuRegistry.registry.register({
        displayText: () => "🧩 ブロックへ展開",
        preconditionFn: (scope) =>
          scope.block && scope.block.type === "pokecon_input_play" ? "enabled" : "hidden",
        callback: (scope) => {
          if (scope.block) expandInputPlayBlock(scope.block);
        },
        scopeType: Blockly.ContextMenuRegistry.ScopeType.BLOCK,
        id: "pokecon_input_track_expand",
        weight: 214,
      });
    }
  }

  workspace.addChangeListener((ev) => {
    if (ev.isUiEvent) {
      if (ev.type === Blockly.Events.SELECTED) {
        const blk = ev.newElementId ? workspace.getBlockById(ev.newElementId) : null;
        inspector.highlightBlock(ev.newElementId || null);
        inspector.renderSelectedBlockAdvanced(blk, blk ? getBlockSpec(blk.type) : null);
      }
      return;
    }
    if (ev.type === Blockly.Events.FINISHED_LOADING) {
      return;
    }
    // ルートブロック pokecon_program の NAME と meta.name の双方向同期
    if (ev.type === Blockly.Events.BLOCK_CHANGE && ev.name === "NAME" && ev.blockId) {
      const blk = workspace.getBlockById(ev.blockId);
      if (blk?.type === "pokecon_program") {
        const nextName = String(ev.newValue || "").trim() || currentDoc.meta.stem;
        currentDoc.meta.name = nextName;
        fileMenu.setCurrentHeader(currentDoc.meta.scope, nextName);
      }
    }
    inspector.renderCanvasBadges();
    liveSync.scheduleSync();
  });

  const firstV2 = workspaces.find((w) => !w.legacyV1);
  if (firstV2) {
    await openWorkspaceItem(firstV2, true, { skipDirtyConfirm: true });
  } else {
    loadDocumentIntoWorkspace(currentDoc, { dirty: false });
    await refreshPreview();
  }

  liveSync.startStream();

  // トップバー各種イベント
  document.getElementById("btn-save")?.addEventListener("click", () => saveCurrent(false));
  document.getElementById("btn-rename")?.addEventListener("click", () =>
    docMetaModal.open({
      nextMode: "rename",
      name: currentDoc.meta.name,
      stem: currentDoc.meta.stem,
      scope: currentDoc.meta.scope,
      packNames: extractPackNames(workspaces),
    })
  );
  document.getElementById("btn-undo")?.addEventListener("click", () => workspace.undo(false));
  document.getElementById("btn-redo")?.addEventListener("click", () => workspace.undo(true));
  document.getElementById("btn-quick")?.addEventListener("click", () =>
    quickModal.open(buildQuickIndex(catalog))
  );
  document.getElementById("btn-vision")?.addEventListener("click", () => visionModal.open());
  document.getElementById("btn-theme")?.addEventListener("click", () => {
    themeMode = themeMode === "dark" ? "light" : "dark";
    applyThemeToDom(themeMode);
    applyBlocklyThemeSafe(workspace, themeMode);
  });

  document.getElementById("btn-banner-dismiss")?.addEventListener("click", () => {
    extBanner.hidden = true;
  });
  document.getElementById("btn-banner-reload")?.addEventListener("click", () => {
    openWorkspaceItem(
      { stem: currentDoc.meta.stem, scope: currentDoc.meta.scope },
      false,
      { skipDirtyConfirm: true }
    );
  });
  document.getElementById("btn-ext-overwrite")?.addEventListener("click", () => {
    document.getElementById("external-confirm-modal").hidden = true;
    saveCurrent(true);
  });
  document.getElementById("btn-ext-save-as")?.addEventListener("click", () => {
    document.getElementById("external-confirm-modal").hidden = true;
    docMetaModal.open({
      nextMode: "save-as",
      name: currentDoc.meta.name,
      stem: `${currentDoc.meta.stem}Copy`,
      scope: currentDoc.meta.scope,
      packNames: extractPackNames(workspaces),
    });
  });

  const moreBtn = document.getElementById("btn-more");
  const moreMenu = document.getElementById("more-menu");
  moreBtn?.addEventListener("click", (ev) => {
    ev.stopPropagation();
    const open = moreMenu.hidden;
    moreMenu.hidden = !open;
    moreBtn.setAttribute("aria-expanded", String(open));
  });
  document.addEventListener("click", () => {
    if (moreMenu) moreMenu.hidden = true;
    moreBtn?.setAttribute("aria-expanded", "false");
  });
  document.getElementById("btn-clean")?.addEventListener("click", () => workspace.cleanUp?.());
  document.getElementById("btn-fit")?.addEventListener("click", () => workspace.zoomToFit?.());
  document.getElementById("btn-reload-ext")?.addEventListener("click", async () => {
    try {
      const r = await apiPost("/api/extensions/reload", {});
      await fetchScopedContext(currentDoc.meta.scope, currentDoc.meta.requires);
      rebuildToolboxAndInputs();
      inspector.appendLog(`拡張再読込: ${r.loadedIds?.length || 0} 件`, "ok");
    } catch (err) {
      inspector.appendLog(`拡張再読込失敗: ${err.message}`, "warn");
    }
  });
  document.getElementById("btn-delete")?.addEventListener("click", async () => {
    if (!currentDoc.meta.stem) return;
    if (!globalThis.confirm(`「${currentDoc.meta.name || currentDoc.meta.stem}」を削除しますか？`)) {
      return;
    }
    try {
      liveSync.cancelPending();
      await apiPost("/api/workspace/delete", {
        scope: scopeParam(currentDoc.meta.scope),
        stem: currentDoc.meta.stem,
      });
      await refreshWorkspaces();
      loadDocumentIntoWorkspace(makeEmptyDocument(), { dirty: false });
      inspector.appendLog("コマンドを削除しました。", "ok");
    } catch (err) {
      showToast(`削除失敗: ${err.message}`);
    }
  });

  // 記録中バー切替トグル（挿入方式・リプレイ/ブロック精度）
  let recMode = "inline";
  let recPrec = "replay";
  try {
    recMode = localStorage.getItem(REC_MODE_KEY) === "subroutine" ? "subroutine" : "inline";
    const savedPrec = localStorage.getItem(REC_PREC_KEY);
    recPrec =
      savedPrec === "simple" || savedPrec === "precision" || savedPrec === "replay"
        ? savedPrec
        : "replay";
  } catch {
    recMode = "inline";
    recPrec = "replay";
  }
  const recModeBtns = [...document.querySelectorAll(".rec-mode-btn")];
  const recPrecBtns = [...document.querySelectorAll(".rec-prec-btn")];
  const runIdleEl = document.getElementById("run-idle-controls");
  const runActiveEl = document.getElementById("run-active-controls");
  const recActiveEl = document.getElementById("record-active-controls");
  const pauseIcoEl = document.getElementById("pause-ico");
  const pauseLblEl = document.getElementById("pause-lbl");
  const confirmInputsChk = document.getElementById("chk-confirm-inputs");

  try {
    if (confirmInputsChk) {
      confirmInputsChk.checked = localStorage.getItem(CONFIRM_INPUTS_KEY) === "1";
    }
  } catch {
    // ignore
  }
  confirmInputsChk?.addEventListener("change", () => {
    try {
      localStorage.setItem(CONFIRM_INPUTS_KEY, confirmInputsChk.checked ? "1" : "0");
    } catch {
      // ignore
    }
  });

  function syncRecModeUi() {
    for (const b of recModeBtns) b.classList.toggle("is-active", b.dataset.recMode === recMode);
    for (const b of recPrecBtns) b.classList.toggle("is-active", b.dataset.recPrec === recPrec);
  }
  syncRecModeUi();
  for (const b of recModeBtns) {
    b.addEventListener("click", () => {
      recMode = b.dataset.recMode === "subroutine" ? "subroutine" : "inline";
      syncRecModeUi();
      try {
        localStorage.setItem(REC_MODE_KEY, recMode);
      } catch {
        // ignore
      }
    });
  }
  for (const b of recPrecBtns) {
    b.addEventListener("click", () => {
      const val = b.dataset.recPrec;
      recPrec = val === "simple" || val === "precision" ? val : "replay";
      syncRecModeUi();
      try {
        localStorage.setItem(REC_PREC_KEY, recPrec);
      } catch {
        // ignore
      }
    });
  }

  function applyRecordState(state) {
    if (!state) return;
    const recording = Boolean(state.recording);
    const recBadgeEl = recActiveEl.querySelector(".rec-badge");
    if (recording) {
      runIdleEl.hidden = true;
      runActiveEl.hidden = true;
      recActiveEl.hidden = false;
      if (state.contaminated) {
        if (recBadgeEl) recBadgeEl.textContent = "● 記録中（外部混入）";
        inspector.setDebugState("記録中（外部混入）", true);
        if (!recordContaminatedNotified) {
          recordContaminatedNotified = true;
          inspector.appendLog(
            "記録中に手動以外の入力が混入した可能性があります（終了後に Ctrl+Z で取り消せます）。",
            "warn"
          );
          showToast("⚠ 記録中に外部入力の混入を検知しました");
        }
      } else {
        recordContaminatedNotified = false;
        if (recBadgeEl) recBadgeEl.textContent = "● 記録中";
        inspector.setDebugState("記録中", true);
      }
    } else {
      recordContaminatedNotified = false;
      if (recBadgeEl) recBadgeEl.textContent = "● 記録中";
      recActiveEl.hidden = true;
      if (currentRunId === 0) {
        runIdleEl.hidden = false;
        inspector.setDebugState("待機中", false);
      }
    }
  }

  function applyTrialState(state) {
    if (!state) return;
    const running = Boolean(state.running);
    trialPaused = Boolean(state.paused);
    if (running) {
      currentRunId = state.runId || currentRunId;
      runIdleEl.hidden = true;
      recActiveEl.hidden = true;
      runActiveEl.hidden = false;
      pauseIcoEl.textContent = trialPaused ? "▶" : "⏸";
      pauseLblEl.textContent = trialPaused ? "再開" : "一時停止";
      inspector.setDebugState(trialPaused ? "一時停止中" : "実行中", trialPaused);
      inspector.setRunningBlock(state.blockId || null);
      inspector.setWaitProgress(state.waitProgress || null);
    } else {
      currentRunId = 0;
      trialPaused = false;
      runActiveEl.hidden = true;
      recActiveEl.hidden = true;
      runIdleEl.hidden = false;
      inspector.setRunningBlock(null);
      inspector.setWaitProgress(null);
      const label = state.result || (state.status === "error" ? "エラー" : "待機中");
      inspector.setDebugState(label, state.status === "error" || state.status === "timeout");
    }
    if (Array.isArray(state.vars)) inspector.renderWatch(state.vars);
    if (Array.isArray(state.logs)) {
      for (const item of state.logs) {
        if (item.seq > lastTrialCursor) {
          lastTrialCursor = item.seq;
          inspector.appendLog(item.text, item.kind === "warn" ? "warn" : item.kind === "ok" ? "ok" : "");
        }
      }
    }
  }

  function collectCurrentInputValues() {
    const out = {};
    for (const inp of currentDoc.inputs || []) {
      if (inp?.key) out[inp.key] = inp.default;
    }
    return out;
  }

  async function startTrial(inputsMap, { runTo = "" } = {}) {
    liveSync.cancelPending();
    lastTrialCursor = 0;
    const doc = snapshotDocument();
    try {
      const res = await apiPost("/api/trial/start", {
        document: doc,
        inputs: inputsMap || {},
        breakpoints: [...breakpoints],
        runTo,
        maxSeconds: 0,
      });
      applyTrialState(res);
    } catch (err) {
      inspector.appendLog(`試し実行を開始できません: ${err.message}`, "warn");
      showToast(`開始失敗: ${err.message}`);
    }
  }

  function triggerTrialRun(opts = {}) {
    const inputs = currentDoc.inputs || [];
    if (confirmInputsChk?.checked && inputs.length > 0) {
      runInputsModal.open(inputs, opts);
      return;
    }
    startTrial(collectCurrentInputValues(), opts);
  }

  function insertRecordedResult(res) {
    if (!workspace || !res) return;
    Blockly.Events.setGroup("record_insert");
    try {
      const prog = workspace.getBlocksByType?.("pokecon_program", false)?.[0];
      if (res.insertMode === "subroutine" && res.subDef && res.subCall) {
        const defBlk = Blockly.serialization.blocks.append(res.subDef, workspace);
        if (defBlk) defBlk.moveBy(420, 40);
        const callBlk = Blockly.serialization.blocks.append(res.subCall, workspace);
        if (callBlk && prog) {
          const doConn = prog.getInput("DO")?.connection;
          if (doConn) {
            let tail = doConn.targetBlock();
            while (tail?.nextConnection?.targetBlock()) tail = tail.nextConnection.targetBlock();
            if (tail?.nextConnection) tail.nextConnection.connect(callBlk.previousConnection);
            else doConn.connect(callBlk.previousConnection);
          }
        }
      } else if (res.chain) {
        const created = Blockly.serialization.blocks.append(res.chain, workspace);
        if (created && prog) {
          const doConn = prog.getInput("DO")?.connection;
          if (doConn) {
            let tail = doConn.targetBlock();
            while (tail?.nextConnection?.targetBlock()) tail = tail.nextConnection.targetBlock();
            if (tail?.nextConnection) tail.nextConnection.connect(created.previousConnection);
            else doConn.connect(created.previousConnection);
          }
        }
      }
    } finally {
      Blockly.Events.setGroup(false);
    }
    liveSync.scheduleSync();
  }

  document.getElementById("btn-run")?.addEventListener("click", () => triggerTrialRun());
  document.getElementById("btn-pause")?.addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/trial/control", {
        runId: currentRunId || null,
        action: trialPaused ? "resume" : "pause",
      });
      applyTrialState(res);
    } catch (err) {
      showToast(`制御失敗: ${err.message}`);
    }
  });
  document.getElementById("btn-step")?.addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/trial/control", {
        runId: currentRunId || null,
        action: "step",
      });
      applyTrialState(res);
    } catch (err) {
      showToast(`ステップ実行失敗: ${err.message}`);
    }
  });
  document.getElementById("btn-stop")?.addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/trial/control", {
        runId: currentRunId || null,
        action: "stop",
      });
      applyTrialState(res);
    } catch (err) {
      showToast(`停止失敗: ${err.message}`);
    }
  });

  // 入力記録（.pinput）トリム / 分割 / ブロック展開モーダル
  function replaceBlockWithStates(targetBlock, blockStates) {
    if (!targetBlock || !Array.isArray(blockStates) || !blockStates.length) return;
    const prevConn = targetBlock.previousConnection?.targetConnection || null;
    const nextConn = targetBlock.nextConnection?.targetConnection || null;
    const xy = targetBlock.getRelativeToSurfaceXY();
    Blockly.Events.setGroup(true);
    try {
      const created = blockStates.map((st) =>
        Blockly.serialization.blocks.append(st, workspace)
      );
      for (let i = 0; i < created.length - 1; i += 1) {
        if (created[i].nextConnection && created[i + 1].previousConnection) {
          created[i].nextConnection.connect(created[i + 1].previousConnection);
        }
      }
      const first = created[0];
      const last = created[created.length - 1];
      targetBlock.dispose(false);
      if (prevConn && first.previousConnection) {
        prevConn.connect(first.previousConnection);
      } else {
        first.moveBy(xy.x, xy.y);
      }
      if (nextConn && last.nextConnection) {
        last.nextConnection.connect(nextConn);
      }
    } finally {
      Blockly.Events.setGroup(false);
    }
    liveSync.scheduleSync();
  }

  const inputTrackModal = createInputTrackModal({
    apiPost,
    showToast,
    inspector,
    replaceBlockWithStates,
  });

  async function openInputTrackModal(block) {
    await inputTrackModal.open(block);
  }

  async function expandInputPlayBlock(block) {
    const relPath = String(block?.getFieldValue?.("PATH") || "").trim();
    if (!relPath) {
      showToast("再生ファイルが指定されていません。");
      return;
    }
    try {
      const res = await apiPost("/api/input-track/expand", { path: relPath });
      if (!Array.isArray(res.blocks) || !res.blocks.length) {
        showToast("展開できる操作がありませんでした。");
        return;
      }
      replaceBlockWithStates(block, res.blocks);
      inspector.appendLog(`${relPath} を ${res.blocks.length} 個のブロックへ展開しました。`, "ok");
    } catch (err) {
      showToast(`展開失敗: ${err.message}`);
    }
  }

  document.getElementById("btn-record")?.addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/record/start", {
        mode: recPrec === "replay" ? "replay" : "blocks",
        precisionGyro: recPrec === "precision",
        autoTrim: true,
      });
      applyRecordState(res);
      const msg =
        recPrec === "replay"
          ? "忠実リプレイ記録（.pinput）を開始しました。"
          : recPrec === "precision"
            ? "精密・ジャイロ記録を開始しました。"
            : "シンプル記録を開始しました。";
      inspector.appendLog(msg, "ok");
    } catch (err) {
      inspector.appendLog(`記録を開始できません: ${err.message}`, "warn");
      showToast(`記録開始失敗: ${err.message}`);
    }
  });

  document.getElementById("btn-record-stop")?.addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/record/stop", {
        scope: scopeParam(currentDoc.meta.scope),
        insertMode: recMode,
      });
      applyRecordState({ recording: false });
      insertRecordedResult(res);
      inspector.appendLog(`記録を終了し、${res.blockCount || 0} 個のブロックを挿入しました。`, "ok");
      if (Array.isArray(res.warnings)) {
        for (const w of res.warnings) inspector.appendLog(w, "warn");
      }
    } catch (err) {
      inspector.appendLog(`記録停止失敗: ${err.message}`, "warn");
      showToast(`記録停止失敗: ${err.message}`);
    }
  });

  function setPanelOpen(open) {
    inspectorEl.hidden = !open;
    splitterEl.hidden = !open;
    togglePanelBtn.textContent = open ? "⇥" : "⇤";
    togglePanelBtn.setAttribute("aria-expanded", String(open));
    Blockly.svgResize(workspace);
  }
  togglePanelBtn?.addEventListener("click", () => setPanelOpen(inspectorEl.hidden));
  if (globalThis.innerWidth < 1120) setPanelOpen(false);

  let resizing = false;
  splitterEl?.addEventListener("pointerdown", (ev) => {
    resizing = true;
    splitterEl.setPointerCapture(ev.pointerId);
  });
  splitterEl?.addEventListener("pointermove", (ev) => {
    if (!resizing) return;
    const width = Math.max(280, Math.min(680, globalThis.innerWidth - ev.clientX));
    inspectorEl.style.flexBasis = `${width}px`;
    inspectorEl.style.width = `${width}px`;
    Blockly.svgResize(workspace);
  });
  splitterEl?.addEventListener("pointerup", () => {
    resizing = false;
  });

  document.addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
      ev.preventDefault();
      saveCurrent(false);
    } else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
      ev.preventDefault();
      quickModal.open(buildQuickIndex(catalog));
    } else if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
      ev.preventDefault();
      if (currentRunId === 0) triggerTrialRun();
    } else if (ev.key === "F10" && currentRunId > 0) {
      ev.preventDefault();
      document.getElementById("btn-step")?.click();
    } else if (ev.shiftKey && ev.key === "F5" && currentRunId > 0) {
      ev.preventDefault();
      document.getElementById("btn-stop")?.click();
    }
  });
  globalThis.addEventListener("resize", () => Blockly.svgResize(workspace));
}

boot();
