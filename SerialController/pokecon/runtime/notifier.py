#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""notifier.py - 異常停止・引き継ぎ通知フック（Tk 非依存・runtime 層）。

層境界を守るため `app/DiscordNotify.py` は import せず、
既存の `discord.yml` Webhook 設定を直接読んで通知する。
未設定・送信失敗時は安全に no-op として扱い、実行を壊さない。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import requests
import yaml
from loguru import logger

#: Discord Webhook 本文上限（2000 文字制限に対する安全マージン）。
_DISCORD_MAX_CONTENT = 1990

#: 既定で通知を送るイベント種別（通常完了 finished は notify_on_finish=True 時のみ）。
DEFAULT_NOTIFY_EVENTS: frozenset[str] = frozenset(
    {"error", "timeout", "watch_abort", "stopped"}
)


@dataclass(frozen=True, slots=True)
class NotificationPayload:
    """人への引き継ぎ通知（3 点要約: 何が起きたか / どこまで進んだか / 何を試したか）。"""

    event: str
    job_id: str
    command: str
    reason: str = ""
    checkpoint: dict[str, Any] = field(default_factory=dict)
    watch_attempts: dict[str, int] = field(default_factory=dict)
    frame_path: str | None = None


def format_handoff_message(payload: NotificationPayload) -> str:
    """引き継ぎ 3 点要約メッセージを生成する。"""
    lines = [
        f"[Poke-Controller Re:] {payload.command or '(unknown)'} ({payload.event})",
        f"- 何が起きたか: {payload.reason or payload.event}"
        + (f" / 証拠: {payload.frame_path}" if payload.frame_path else ""),
        f"- どこまで進んだか: job={payload.job_id or '-'}"
        + (
            f" checkpoint={payload.checkpoint}"
            if payload.checkpoint
            else " checkpoint=(なし)"
        ),
        f"- 何を試したか: {payload.watch_attempts if payload.watch_attempts else '(回復試行なし)'}",
    ]
    return "\n".join(lines)


class Notifier(Protocol):
    """通知送信契約。"""

    def notify(self, payload: NotificationPayload) -> bool: ...


class NullNotifier:
    """何もしない既定通知器（テスト・未設定時用）。"""

    def __init__(self, *, record: bool = False) -> None:
        self.sent: list[NotificationPayload] = []
        self._record = record

    def notify(self, payload: NotificationPayload) -> bool:
        if self._record:
            self.sent.append(payload)
        return False


class DiscordNotifier:
    """既存 discord.yml Webhook へ通知を送るランタイム通知器。"""

    def __init__(
        self,
        config_path: str | Path,
        *,
        webhook_index: int = 0,
        notify_on_finish: bool = False,
        timeout_s: float = 5.0,
        sync: bool = False,
    ) -> None:
        self._config_path = Path(config_path)
        self._webhook_index = int(webhook_index)
        self._notify_on_finish = bool(notify_on_finish)
        self._timeout_s = float(timeout_s)
        self._sync = bool(sync)

    def _send_webhook(self, url: str, content: str) -> bool:
        try:
            resp = requests.post(
                url,
                json={"content": content},
                timeout=self._timeout_s,
            )
            if 200 <= resp.status_code < 300:
                return True
            logger.warning(
                f"notifier: Discord 送信が HTTP {resp.status_code} で失敗しました"
            )
            return False
        except Exception as exc:
            logger.warning(f"notifier: Discord 送信に失敗しました: {exc}")
            return False

    def _resolve_webhook_url(self) -> str | None:
        if not self._config_path.is_file():
            return None
        try:
            data = yaml.safe_load(self._config_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            logger.debug(f"notifier: discord.yml 読込失敗: {exc}")
            return None
        if not isinstance(data, dict):
            return None
        hooks = data.get("webhooks")
        if not isinstance(hooks, list) or not (0 <= self._webhook_index < len(hooks)):
            return None
        entry = hooks[self._webhook_index]
        url = entry.get("url") if isinstance(entry, dict) else None
        return str(url).strip() if url else None

    def should_notify(self, event: str) -> bool:
        ev = str(event or "").strip().lower()
        if ev == "finished":
            return self._notify_on_finish
        return ev in DEFAULT_NOTIFY_EVENTS

    def notify(self, payload: NotificationPayload) -> bool:
        if not self.should_notify(payload.event):
            return False
        url = self._resolve_webhook_url()
        if not url:
            return False
        content = format_handoff_message(payload)
        if len(content) > _DISCORD_MAX_CONTENT:
            content = content[: _DISCORD_MAX_CONTENT - 3] + "..."
        if self._sync:
            return self._send_webhook(url, content)
        # GUI スレッドをブロックしないようバックグラウンドで送信する
        threading.Thread(
            target=self._send_webhook,
            args=(url, content),
            name="pokecon-discord-notify",
            daemon=True,
        ).start()
        return True
