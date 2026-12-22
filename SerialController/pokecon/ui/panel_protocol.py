"""独立 UI パネルが実装する最小ライフサイクル契約。

``PanelHostProxy`` による双方向 ``__getattr__`` 委譲をやめ、
Window 側は設定の読み書き・終了時の後始末をこれらの契約経由で呼ぶ。
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ClosablePanel(Protocol):
    """終了時に自身のタイマー・購読・子資源を解放できるパネル。"""

    def close(self) -> None: ...


@runtime_checkable
class SettingsAwarePanel(Protocol):
    """設定ファイルとの値の受け渡しを自己完結するパネル。"""

    def apply_settings(self, settings: Any) -> None: ...

    def collect_settings(self, settings: Any) -> None: ...
