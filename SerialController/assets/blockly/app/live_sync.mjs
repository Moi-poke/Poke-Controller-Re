// live_sync.mjs - ブラウザ編集⇔EditSession 同期（デバウンス・409 再同期・複数タブ同期）＋ SSE

import { ApiError, apiPost, openEventStream } from "./api.mjs";

export function createLiveSync({
  getCurrentDocument,
  getRevision,
  setRevision,
  setDirty,
  onPreviewResult,
  onAiPatchReceived,
  onRemoteSessionSynced,
  onRemoteSessionSaved,
  onRevisionConflict,
  onExtensionReloaded,
  onAssetsChanged,
  onTrialState,
  onRecordState,
  onConnectionChange,
}) {
  const clientId = `tab_${Math.random().toString(36).slice(2, 10)}_${Date.now()}`;
  let debounceTimer = null;
  let suppressCount = 0;
  let closeStream = null;
  let subId = "";
  let pendingFocus = null;

  function setSuppress(flag) {
    if (flag) {
      suppressCount += 1;
    } else {
      suppressCount = Math.max(0, suppressCount - 1);
    }
  }

  function cancelPending() {
    if (debounceTimer) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
  }

  async function reportFocus(scope, stem) {
    pendingFocus = { scope, stem };
    if (!subId) return;
    try {
      await apiPost("/api/session/focus", {
        subId,
        scope: scope || "standalone",
        stem: stem || "",
      });
    } catch {
      // ignore focus reporting failure
    }
  }

  function scheduleSync() {
    if (suppressCount > 0) return;
    setDirty?.(true);
    cancelPending();
    debounceTimer = setTimeout(async () => {
      debounceTimer = null;
      const doc = getCurrentDocument?.();
      if (!doc) return;
      try {
        const preview = await apiPost("/api/workspace/preview", { document: doc });
        onPreviewResult?.(preview);
      } catch {
        // プレビュー失敗は UI を止めない
      }
      if (doc.meta?.stem) {
        try {
          const synced = await apiPost("/api/session/sync", {
            document: doc,
            baseRevision: getRevision?.(),
            clientId,
          });
          if (synced && typeof synced.revision === "number") {
            setRevision?.(synced.revision);
          }
        } catch (err) {
          if (err instanceof ApiError && err.code === "revision_conflict") {
            onRevisionConflict?.(err.payload);
          }
        }
      }
    }, 300);
  }

  function startStream() {
    if (closeStream) closeStream();
    closeStream = openEventStream(
      (eventName, data) => {
        if (eventName === "ready") {
          subId = String(data?.subId || "");
          if (pendingFocus) reportFocus(pendingFocus.scope, pendingFocus.stem);
        } else if (eventName === "patch_applied") {
          onAiPatchReceived?.(data);
        } else if (eventName === "session_synced") {
          if (data?.clientId && data.clientId === clientId) return;
          onRemoteSessionSynced?.(data);
        } else if (eventName === "session_saved") {
          onRemoteSessionSaved?.(data);
        } else if (eventName === "extension_reloaded") {
          onExtensionReloaded?.(data);
        } else if (eventName === "assets_changed") {
          onAssetsChanged?.(data);
        } else if (eventName === "trial_state") {
          onTrialState?.(data);
        } else if (eventName === "record_state") {
          onRecordState?.(data);
        }
      },
      (online) => onConnectionChange?.(online)
    );
  }

  function stopStream() {
    cancelPending();
    if (closeStream) {
      closeStream();
      closeStream = null;
    }
    subId = "";
  }

  return {
    clientId,
    scheduleSync,
    cancelPending,
    reportFocus,
    startStream,
    stopStream,
    setSuppress,
  };
}
