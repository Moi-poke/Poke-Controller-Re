// input_track_modal.mjs - イベントドリブンな .pinput トリム / 分割 + ブラウザ内バーチャル再生モーダル

const HAT_ACTIVE_MAP = {
  TOP: ["UP"],
  TOP_RIGHT: ["UP", "RIGHT"],
  RIGHT: ["RIGHT"],
  BTM_RIGHT: ["DOWN", "RIGHT"],
  BTM: ["DOWN"],
  BTM_LEFT: ["DOWN", "LEFT"],
  LEFT: ["LEFT"],
  TOP_LEFT: ["UP", "LEFT"],
  CENTER: [],
};

const STICK_CENTER_L = { cx: 64, cy: 64, r: 11 };
const STICK_CENTER_R = { cx: 184, cy: 118, r: 11 };

function fmtTime(ms) {
  const sec = Math.max(0, Number(ms) || 0) / 1000;
  return sec >= 10 ? `${sec.toFixed(1)}s` : `${sec.toFixed(2)}s`;
}

function shortTrackPath(rawPath) {
  const parts = String(rawPath || "").replace(/\\/g, "/").split("/").filter(Boolean);
  if (parts.length <= 2) return parts.join("/");
  return `…/${parts[parts.length - 1]}`;
}

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

function findFrameAt(frames, tMs) {
  if (!frames.length) return null;
  let lo = 0;
  let hi = frames.length - 1;
  let ans = 0;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (frames[mid].t <= tMs) {
      ans = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return frames[ans];
}

export function createInputTrackModal({
  apiPost,
  showToast,
  inspector,
  replaceBlockWithStates,
}) {
  const modalEl = document.getElementById("input-track-modal");
  const summaryEl = document.getElementById("it-summary");
  const listEl = document.getElementById("it-event-list");
  const errorEl = document.getElementById("it-error");
  const startEl = document.getElementById("it-start-ms");
  const endEl = document.getElementById("it-end-ms");
  const splitEl = document.getElementById("it-split-ms");
  const trimMsGroupEl = document.getElementById("it-ms-trim-group");
  const splitMsGroupEl = document.getElementById("it-ms-split-group");
  const trimBtn = document.getElementById("btn-it-trim");
  const splitBtn = document.getElementById("btn-it-split");
  const autoTrimBtn = document.getElementById("btn-it-autotrim");
  const playBtn = document.getElementById("btn-it-play");
  const restartBtn = document.getElementById("btn-it-restart");
  const speedEl = document.getElementById("it-play-speed");
  const timeEl = document.getElementById("it-play-time");
  const progressBarEl = document.getElementById("it-progress-bar");
  const progressFillEl = document.getElementById("it-progress-fill");
  const progressRangeEl = document.getElementById("it-progress-range");
  const activeBadgeEl = document.getElementById("it-pad-readout");
  const padSvg = document.getElementById("it-pad-svg");
  const lKnobEl = document.getElementById("it-stick-l-knob");
  const rKnobEl = document.getElementById("it-stick-r-knob");
  const tabBtns = [...document.querySelectorAll("[data-it-tab]")];

  let activeBlock = null;
  let activePath = "";
  let trackInfo = null;
  let mode = "trim"; // "trim" | "split"
  let startMs = 0;
  let endMs = 0;
  let splitMs = 0;
  let selectedIdleIdx = -1;
  let idleBias = "center"; // "start" | "center" | "end"

  let playTimeMs = 0;
  let playing = false;
  let rafId = 0;
  let lastTs = 0;
  let lastHighlightIdx = -1;

  const padBtnMap = new Map();
  const padHatMap = new Map();
  if (padSvg) {
    for (const el of padSvg.querySelectorAll("[data-pad-btn]")) {
      padBtnMap.set(el.getAttribute("data-pad-btn"), el);
    }
    for (const el of padSvg.querySelectorAll("[data-pad-hat]")) {
      padHatMap.set(el.getAttribute("data-pad-hat"), el);
    }
  }

  function showError(msg) {
    if (!errorEl) return;
    if (!msg) {
      errorEl.hidden = true;
      errorEl.textContent = "";
    } else {
      errorEl.textContent = msg;
      errorEl.hidden = false;
    }
  }

  function getDuration() {
    return Math.max(0, Number(trackInfo?.durationMs || 0));
  }

  function syncInputs() {
    if (startEl) startEl.value = String(Math.round(startMs));
    if (endEl) endEl.value = String(Math.round(endMs));
    if (splitEl) splitEl.value = String(Math.round(splitMs));
  }

    function updateSummary() {
    if (!summaryEl || !trackInfo) return;
    const dur = getDuration();
    const labelPath = shortTrackPath(trackInfo.path);
    summaryEl.title = String(trackInfo.path || "");
    if (mode === "trim") {
      const selDur = Math.max(0, endMs - startMs);
      summaryEl.textContent = `${labelPath} ・ 全体 ${fmtTime(dur)} → 残す範囲 ${fmtTime(selDur)}`;
    } else {
      summaryEl.textContent = `${labelPath} ・ 全体 ${fmtTime(dur)} ・ 前半 ${fmtTime(splitMs)} / 後半 ${fmtTime(Math.max(0, dur - splitMs))}`;
    }
  }

  function updatePad(frame) {
    const activeBtns = new Set(Array.isArray(frame?.b) ? frame.b : []);
    for (const [name, el] of padBtnMap.entries()) {
      el.classList.toggle("is-on", activeBtns.has(name));
    }
    const hatCode = String(frame?.h || "CENTER");
    const activeHats = new Set(HAT_ACTIVE_MAP[hatCode] || []);
    for (const [name, el] of padHatMap.entries()) {
      el.classList.toggle("is-on", activeHats.has(name));
    }
    const lx = clamp(Number(frame?.lx ?? 128), 0, 255);
    const ly = clamp(Number(frame?.ly ?? 128), 0, 255);
    const rx = clamp(Number(frame?.rx ?? 128), 0, 255);
    const ry = clamp(Number(frame?.ry ?? 128), 0, 255);
    if (lKnobEl) {
      lKnobEl.setAttribute("cx", String(STICK_CENTER_L.cx + ((lx - 128) / 128) * STICK_CENTER_L.r));
      lKnobEl.setAttribute("cy", String(STICK_CENTER_L.cy + ((ly - 128) / 128) * STICK_CENTER_L.r));
    }
    if (rKnobEl) {
      rKnobEl.setAttribute("cx", String(STICK_CENTER_R.cx + ((rx - 128) / 128) * STICK_CENTER_R.r));
      rKnobEl.setAttribute("cy", String(STICK_CENTER_R.cy + ((ry - 128) / 128) * STICK_CENTER_R.r));
    }
    if (activeBadgeEl) {
      const parts = [];
      if (activeBtns.size) parts.push([...activeBtns].join("+"));
      if (hatCode !== "CENTER") parts.push(`十字:${hatCode}`);
      if (Math.abs(lx - 128) > 19 || Math.abs(ly - 128) > 19) parts.push(`L(${lx},${ly})`);
      if (Math.abs(rx - 128) > 19 || Math.abs(ry - 128) > 19) parts.push(`R(${rx},${ry})`);
      activeBadgeEl.textContent = parts.length ? parts.join(" / ") : "ニュートラル";
    }
  }

  function updatePlaybackUI(scrollIntoView = false) {
    const dur = getDuration();
    if (timeEl) timeEl.textContent = `${fmtTime(playTimeMs)} / ${fmtTime(dur)}`;
    if (progressFillEl) {
      const pct = dur > 0 ? clamp((playTimeMs / dur) * 100, 0, 100) : 0;
      progressFillEl.style.width = `${pct}%`;
    }
    if (progressRangeEl) {
      const sPct = dur > 0 ? clamp((startMs / dur) * 100, 0, 100) : 0;
      const ePct = dur > 0 ? clamp((endMs / dur) * 100, 0, 100) : 100;
      if (mode === "trim") {
        progressRangeEl.style.left = `${sPct}%`;
        progressRangeEl.style.width = `${Math.max(0, ePct - sPct)}%`;
      } else {
        const spPct = dur > 0 ? clamp((splitMs / dur) * 100, 0, 100) : 0;
        progressRangeEl.style.left = `${spPct}%`;
        progressRangeEl.style.width = "2px";
      }
    }
    const frames = Array.isArray(trackInfo?.previewFrames) ? trackInfo.previewFrames : [];
    updatePad(findFrameAt(frames, playTimeMs));

    const events = Array.isArray(trackInfo?.events) ? trackInfo.events : [];
    let hiIdx = -1;
    for (let i = 0; i < events.length; i += 1) {
      const ev = events[i];
      const inRange =
        playTimeMs >= ev.startMs &&
        (playTimeMs < ev.endMs || (i === events.length - 1 && playTimeMs <= ev.endMs));
      if (inRange) {
        hiIdx = i;
        break;
      }
    }
    if (listEl && hiIdx !== lastHighlightIdx) {
      const prev = listEl.querySelector(".it-ev.is-playing");
      if (prev) prev.classList.remove("is-playing");
      if (hiIdx >= 0) {
        const row = listEl.querySelector(`[data-ev-idx="${hiIdx}"]`);
        if (row) {
          row.classList.add("is-playing");
          if (scrollIntoView) row.scrollIntoView({ block: "nearest" });
        }
      }
      lastHighlightIdx = hiIdx;
    }
  }

  function stopPlayback() {
    playing = false;
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
    if (playBtn) playBtn.textContent = "▶ 再生";
  }

  function tick(ts) {
    if (!playing) return;
    if (!lastTs) lastTs = ts;
    const speed = Number.parseFloat(speedEl?.value || "1") || 1;
    const dt = Math.max(0, ts - lastTs) * speed;
    lastTs = ts;
    const rangeStart = mode === "trim" ? startMs : 0;
    const rangeEnd = mode === "trim" ? Math.max(startMs, endMs) : getDuration();
    playTimeMs += dt;
    if (playTimeMs >= rangeEnd) {
      playTimeMs = rangeEnd;
      updatePlaybackUI(true);
      stopPlayback();
      return;
    }
    if (playTimeMs < rangeStart) playTimeMs = rangeStart;
    updatePlaybackUI(true);
    rafId = requestAnimationFrame(tick);
  }

  function startPlayback() {
    if (!trackInfo || getDuration() <= 0) return;
    const rangeStart = mode === "trim" ? startMs : 0;
    const rangeEnd = mode === "trim" ? Math.max(startMs, endMs) : getDuration();
    if (playTimeMs < rangeStart || playTimeMs >= rangeEnd) {
      playTimeMs = rangeStart;
    }
    playing = true;
    lastTs = 0;
    if (playBtn) playBtn.textContent = "⏸ 一時停止";
    rafId = requestAnimationFrame(tick);
  }

  function validateInputs() {
    const dur = getDuration();
    if (mode === "trim") {
      const ok = Number.isFinite(startMs) && Number.isFinite(endMs) && endMs >= startMs;
      if (trimBtn) trimBtn.disabled = !ok;
      if (splitBtn) splitBtn.disabled = false;
      showError(ok ? "" : "終了(ms)は開始(ms)以上で指定してください。");
      return ok;
    }
    const maxSplit = Math.max(1, dur);
    const ok = Number.isFinite(splitMs) && splitMs > 0 && splitMs < maxSplit;
    if (splitBtn) splitBtn.disabled = !ok;
    if (trimBtn) trimBtn.disabled = false;
    showError(ok ? "" : `分割位置(ms)は 1〜${Math.max(1, dur - 1)} の範囲で指定してください。`);
    return ok;
  }

  function applyIdleBias(ev) {
    if (!ev) return;
    if (idleBias === "start") {
      splitMs = ev.startMs;
    } else if (idleBias === "end") {
      splitMs = ev.endMs;
    } else {
      splitMs = Math.round((ev.startMs + ev.endMs) / 2);
    }
    splitMs = clamp(splitMs, 1, Math.max(1, getDuration() - 1));
  }

  function renderEventList() {
    if (!listEl) return;
    listEl.textContent = "";
    lastHighlightIdx = -1;
    const events = Array.isArray(trackInfo?.events) ? trackInfo.events : [];
    if (!events.length) {
      const empty = document.createElement("div");
      empty.className = "it-empty";
      empty.textContent = "要約できる操作イベントがありません（詳細 ms から調整できます）。";
      listEl.appendChild(empty);
      updateSummary();
      updatePlaybackUI(false);
      return;
    }

    events.forEach((ev, idx) => {
      const isIdle = ev.kind === "idle";
      const row = document.createElement("div");
      row.className = `it-ev it-ev-${ev.kind}`;
      row.setAttribute("data-ev-idx", String(idx));

      if (mode === "trim") {
        const outside = ev.endMs <= startMs || ev.startMs >= endMs;
        if (outside) row.classList.add("is-outside");
      } else if (isIdle && splitMs >= ev.startMs && splitMs <= ev.endMs) {
        row.classList.add("is-split-selected");
      }

      const main = document.createElement("div");
      main.className = "it-ev-main";

      const tSpan = document.createElement("span");
      tSpan.className = "it-ev-time";
      tSpan.textContent = fmtTime(ev.startMs);

      const badge = document.createElement("span");
      badge.className = `it-badge it-badge-${ev.kind}`;
      badge.textContent = ev.label;

      const durSpan = document.createElement("span");
      durSpan.className = "it-ev-dur";
      durSpan.textContent = fmtTime(ev.durationMs);

      main.append(tSpan, badge, durSpan);
      main.addEventListener("click", () => {
        playTimeMs = ev.startMs;
        updatePlaybackUI(false);
      });

      const actions = document.createElement("div");
      actions.className = "it-ev-actions";

      if (mode === "trim") {
        if (!isIdle) {
          const bStart = document.createElement("button");
          bStart.type = "button";
          bStart.className = "btn it-mini-btn";
          bStart.textContent = "ここから";
          bStart.title = "この操作の先頭を開始位置にする";
          bStart.addEventListener("click", (e) => {
            e.stopPropagation();
            startMs = ev.startMs;
            if (endMs <= startMs) endMs = Math.max(startMs, ev.endMs);
            playTimeMs = startMs;
            syncInputs();
            renderEventList();
          });
          const bEnd = document.createElement("button");
          bEnd.type = "button";
          bEnd.className = "btn it-mini-btn";
          bEnd.textContent = "ここまで";
          bEnd.title = "この操作の末尾を終了位置にする";
          bEnd.addEventListener("click", (e) => {
            e.stopPropagation();
            endMs = ev.endMs;
            if (startMs >= endMs) startMs = Math.min(startMs, ev.startMs);
            syncInputs();
            renderEventList();
          });
          actions.append(bStart, bEnd);
        } else {
          const hint = document.createElement("span");
          hint.className = "it-safe-hint";
          hint.textContent = "空白";
          actions.append(hint);
        }
      } else if (ev.safeCut) {
        const bCut = document.createElement("button");
        bCut.type = "button";
        bCut.className = "btn it-mini-btn it-cut-btn";
        bCut.textContent = "✂ ここで分割";
        bCut.addEventListener("click", (e) => {
          e.stopPropagation();
          selectedIdleIdx = idx;
          applyIdleBias(ev);
          playTimeMs = splitMs;
          syncInputs();
          renderEventList();
        });
        actions.append(bCut);
      } else {
        const hint = document.createElement("span");
        hint.className = "it-unsafe-hint";
        hint.textContent = "操作中";
        actions.append(hint);
      }

      row.append(main, actions);

      if (mode === "split" && isIdle && idx === selectedIdleIdx && ev.durationMs >= 300) {
        const biasBar = document.createElement("div");
        biasBar.className = "it-bias-bar";
        for (const [val, label] of [
          ["start", "空白を後半へ"],
          ["center", "真ん中"],
          ["end", "空白を前半へ"],
        ]) {
          const bb = document.createElement("button");
          bb.type = "button";
          bb.className = `it-bias-btn${idleBias === val ? " is-active" : ""}`;
          bb.textContent = label;
          bb.addEventListener("click", (e) => {
            e.stopPropagation();
            idleBias = val;
            applyIdleBias(ev);
            playTimeMs = splitMs;
            syncInputs();
            renderEventList();
          });
          biasBar.appendChild(bb);
        }
        row.appendChild(biasBar);
      }

      listEl.appendChild(row);
    });

    updateSummary();
    updatePlaybackUI(false);
    validateInputs();
  }

  function setMode(nextMode) {
    mode = nextMode === "split" ? "split" : "trim";
    for (const btn of tabBtns) {
      const on = btn.getAttribute("data-it-tab") === mode;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-selected", String(on));
    }
    if (trimBtn) trimBtn.hidden = mode !== "trim";
    if (splitBtn) splitBtn.hidden = mode !== "split";
    if (autoTrimBtn) autoTrimBtn.hidden = mode !== "trim";
    if (trimMsGroupEl) trimMsGroupEl.hidden = mode !== "trim";
    if (splitMsGroupEl) splitMsGroupEl.hidden = mode !== "split";
    showError("");
    renderEventList();
  }

  tabBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      setMode(btn.getAttribute("data-it-tab") || "trim");
    });
  });

  autoTrimBtn?.addEventListener("click", () => {
    if (!trackInfo) return;
    startMs = Number(trackInfo.autoTrimStartMs || 0);
    endMs = Number(trackInfo.autoTrimEndMs ?? getDuration());
    if (endMs < startMs) endMs = startMs;
    playTimeMs = startMs;
    syncInputs();
    renderEventList();
  });

  playBtn?.addEventListener("click", () => {
    if (playing) stopPlayback();
    else startPlayback();
  });

  restartBtn?.addEventListener("click", () => {
    stopPlayback();
    playTimeMs = mode === "trim" ? startMs : 0;
    updatePlaybackUI(true);
  });

  progressBarEl?.addEventListener("click", (e) => {
    const dur = getDuration();
    if (!dur) return;
    const rect = progressBarEl.getBoundingClientRect();
    if (rect.width <= 0) return;
    const ratio = clamp((e.clientX - rect.left) / rect.width, 0, 1);
    playTimeMs = ratio * dur;
    updatePlaybackUI(true);
  });

  startEl?.addEventListener("input", () => {
    const v = Number.parseInt(startEl.value || "0", 10);
    if (Number.isFinite(v)) {
      startMs = v;
      renderEventList();
    }
  });
  startEl?.addEventListener("change", () => {
    const v = Number.parseInt(startEl.value || "0", 10);
    startMs = Number.isFinite(v) ? clamp(v, 0, getDuration()) : 0;
    startEl.value = String(Math.round(startMs));
    renderEventList();
  });

  endEl?.addEventListener("input", () => {
    const v = Number.parseInt(endEl.value || "0", 10);
    if (Number.isFinite(v)) {
      endMs = v;
      renderEventList();
    }
  });
  endEl?.addEventListener("change", () => {
    const dur = getDuration();
    const v = Number.parseInt(endEl.value || "0", 10);
    endMs = Number.isFinite(v) ? clamp(v, 0, dur) : dur;
    endEl.value = String(Math.round(endMs));
    renderEventList();
  });

  splitEl?.addEventListener("input", () => {
    const v = Number.parseInt(splitEl.value || "0", 10);
    if (Number.isFinite(v)) {
      splitMs = v;
      selectedIdleIdx = -1;
      renderEventList();
    }
  });
  splitEl?.addEventListener("change", () => {
    const maxS = Math.max(1, getDuration() - 1);
    const v = Number.parseInt(splitEl.value || "0", 10);
    splitMs = Number.isFinite(v) ? clamp(v, 1, maxS) : Math.max(1, Math.floor(getDuration() / 2));
    splitEl.value = String(Math.round(splitMs));
    selectedIdleIdx = -1;
    renderEventList();
  });

  trimBtn?.addEventListener("click", async () => {
    if (!activePath) return;
    if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs < startMs) {
      showError("終了(ms)は開始(ms)以上で指定してください。");
      return;
    }
    try {
      stopPlayback();
      const res = await apiPost("/api/input-track/trim", {
        path: activePath,
        startMs: Math.round(startMs),
        endMs: Math.round(endMs),
      });
      if (modalEl) modalEl.hidden = true;
      inspector.appendLog(
        `トリム完了: ${res.path}（${res.durationMs} ms / ${res.frameCount} フレーム）`,
        "ok"
      );
    } catch (err) {
      showError(err.message);
    }
  });

  splitBtn?.addEventListener("click", async () => {
    if (!activePath || !activeBlock) return;
    if (!Number.isFinite(splitMs) || splitMs <= 0) {
      showError("分割位置(ms)は 1 以上で指定してください。");
      return;
    }
    try {
      stopPlayback();
      const res = await apiPost("/api/input-track/split", {
        path: activePath,
        splitMs: Math.round(splitMs),
      });
      replaceBlockWithStates(activeBlock, res.blocks);
      if (modalEl) modalEl.hidden = true;
      inspector.appendLog(`分割完了: ${res.part1Path} / ${res.part2Path}`, "ok");
    } catch (err) {
      showError(err.message);
    }
  });

  if (modalEl && typeof MutationObserver !== "undefined") {
    const mo = new MutationObserver(() => {
      if (modalEl.hidden) stopPlayback();
    });
    mo.observe(modalEl, { attributes: true, attributeFilter: ["hidden"] });
  }

  async function open(block) {
    const relPath = String(block?.getFieldValue?.("PATH") || "").trim();
    if (!relPath) {
      showToast("再生ファイルが指定されていません。");
      return;
    }
    stopPlayback();
    activeBlock = block;
    activePath = relPath;
    showError("");
    try {
      const info = await apiPost("/api/input-track/info", { path: relPath });
      trackInfo = info;
      const dur = getDuration();
      startMs = 0;
      endMs = dur;
      const events = Array.isArray(info.events) ? info.events : [];
      const firstSafeIdx = events.findIndex(
        (ev) => ev.safeCut && ev.startMs > 0 && ev.endMs < dur
      );
      if (firstSafeIdx >= 0) {
        selectedIdleIdx = firstSafeIdx;
        idleBias = "center";
        applyIdleBias(events[firstSafeIdx]);
      } else {
        selectedIdleIdx = -1;
        splitMs = Math.max(1, Math.floor(dur / 2));
      }
      playTimeMs = 0;
      syncInputs();
      setMode("trim");
      if (modalEl) modalEl.hidden = false;
    } catch (err) {
      showToast(`入力記録の読込失敗: ${err.message}`);
    }
  }

  return { open };
}
