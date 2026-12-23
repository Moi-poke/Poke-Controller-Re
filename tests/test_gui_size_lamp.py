"""メインGUIの表示・ランプ・bcon行のhostベクタ（実機不要・Tkを作らない）。

窓自体は作らない（ヘッドレス）。Tkを起こさず、源の静的検査と
公開口の有無だけ見る。実機の見た目確認は手動QAで行う。
"""

from pathlib import Path


def test_menubar_view_menu_has_size_presets() -> None:
    """表示メニューに全体サイズの指定と比率固定がある。"""
    from pokecon.ui.Menubar import PokeController_Menubar

    assert hasattr(PokeController_Menubar, "applyWindowSize")
    assert hasattr(PokeController_Menubar, "lockAspect")
    src = Path("SerialController/pokecon/ui/Menubar.py").read_text(encoding="utf-8")
    assert "表示" in src
    assert "1280x720" in src
    assert "1920x1080" in src
    assert "16:9" in src
    assert "WindowAspectLock" in src


def test_the_preview_size_combobox_is_gone_from_the_camera_panel() -> None:
    """表示サイズ欄はダイアログへ移し、コンボボックスと確認ダイアログは無い。"""
    from pokecon.ui.camera_panel import CameraPanel

    assert hasattr(CameraPanel, "applyDisplaySettings")
    assert not hasattr(CameraPanel, "applyWindowSize"), (
        "コンボボックス前提の applyWindowSize が残っている"
    )
    src = Path("SerialController/pokecon/ui/camera_panel.py").read_text(
        encoding="utf-8"
    )
    assert "show_size_cb" not in src
    assert "show_size_tmp" not in src
    assert "askokcancel" not in src, "拡大縮小でモーダル確認している"
    assert "preview_layout" in src


def test_the_display_settings_dialog_offers_two_modes_and_one_size_picker() -> None:
    """ダイアログは表示モード2つと固定サイズ欄だけを持つ。Tkは作らず源を見る。"""
    import ast

    from pokecon.ui.display_settings import DisplaySettingsDialog

    src = Path("SerialController/pokecon/ui/display_settings.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(src)
    modes = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    assert "固定サイズ" in modes
    assert "ウィンドウに合わせる" in modes
    assert "ウィンドウに合わせる（16:9 を維持）" not in modes
    # fit の意味（枠に合わせた拡大縮小と縦横比の維持）はラベルの下の 1 行で補う。
    assert any("縦横比" in value for value in modes)
    for label in ("適用", "OK", "キャンセル"):
        assert label in modes, f"{label} ボタンが無い"
    assert "disabled" in modes, "fit 時に固定サイズ欄を無効化する文字列が無い"
    # Window 本体は読まない（循環になる）
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert "Window" not in imported
    assert callable(DisplaySettingsDialog)


def test_window_moves_the_show_mode_between_the_setting_and_the_panel() -> None:
    """読込・保存の両方で show_mode を設定ファイルへ往復させる（片道だと残る）。"""
    window = Path("SerialController/pokecon/app/Window.py").read_text(encoding="utf-8")
    camera_panel = Path("SerialController/pokecon/ui/camera_panel.py").read_text(
        encoding="utf-8"
    )
    assert "self.camera_panel.apply_settings(self.settings)" in window
    assert "self.camera_panel.collect_settings(self.settings)" in window
    assert "self.show_mode.set(settings.show_mode.get())" in camera_panel
    assert "settings.show_mode.set(self.show_mode.get())" in camera_panel
    # 消したコンボボックス経路は残さない
    assert "show_size_cb" not in window
    assert "show_size_tmp" not in window
    settings = Path("SerialController/pokecon/app/Settings.py").read_text(
        encoding="utf-8"
    )
    assert 'self.show_mode = tk.StringVar(value=general.get("show_mode"))' in settings
    assert '"show_mode": self.show_mode.get()' in settings


def test_menubar_has_no_wake_setup() -> None:
    """wakeconは非推奨でメニューに出さない。bconは残す。"""
    from pokecon.ui.Menubar import PokeController_Menubar

    assert not hasattr(PokeController_Menubar, "OpenWakeSetup")
    assert hasattr(PokeController_Menubar, "OpenBconSetup")
    src = Path("SerialController/pokecon/ui/Menubar.py").read_text(encoding="utf-8")
    assert "Switch2 Wake設定" not in src
    assert "WakeSetup" not in src


def test_window_has_minimum_size() -> None:
    """最小サイズは小さい下限だけ。収まらない設定タブは欄の中でスクロールする。

    中身の要求寸法を下限にすると、複数台を 1 画面に並べられない。見切れは
    ScrollHost が受け持つ（tests/test_scroll_host_contract.py）。
    """
    from pokecon.app.Window import (
        MIN_COMPACT_WIDTH,
        MIN_WINDOW_WIDTH,
        PokeControllerApp,
    )

    assert hasattr(PokeControllerApp, "_apply_content_minsize")
    assert MIN_COMPACT_WIDTH < MIN_WINDOW_WIDTH
    src = Path("SerialController/pokecon/app/Window.py").read_text(encoding="utf-8")
    assert ".minsize(" in src
    # 窓全体ではなく、設定タブ内だけ ScrollableFrame でスクロールさせる。
    assert "ScrollableFrame(" in src
    assert "ScrollableFrame(self.root" not in src
    # レイアウトが確定してからでないと下限を誤る。構築時厳禁。
    assert src.index("_build_preview()") < src.index("self._apply_content_minsize()")
    build_ui = src[src.index("def _build_ui") : src.index("def _build_setting_tabs")]
    assert "self._apply_content_minsize()" not in build_ui


def test_window_puts_the_three_areas_on_draggable_panes() -> None:
    """プレビュー・ログ・右ドックはドラッグ可能な PanedWindow に載せる。"""
    src = Path("SerialController/pokecon/app/Window.py").read_text(encoding="utf-8")
    assert "self.h_pane = ttk.PanedWindow(" in src
    assert "self.left_pane = ttk.PanedWindow(" in src
    for area in (
        "self.left_pane.add(self.preview_card",
        "self.left_pane.add(self._log_card_host",
        "self.h_pane.add(self.right_dock",
    ):
        assert area in src


def test_transport_list_has_switch_bcon_without_pico() -> None:
    """Transport候補はswitch-bcon（別プロセス標準）とlegacy_textでpico_uart無し。旧名も通る。"""
    from pokecon.domain.transport import list_transports, resolve_transport_name

    assert list_transports() == ["legacy_text", "switch-bcon"]
    assert "switch-bcon-proc" not in list_transports()
    assert "pico_uart" not in list_transports()
    assert resolve_transport_name("bcon") == "switch-bcon"
    assert resolve_transport_name("switch-bcon-proc") == "switch-bcon"


def test_setting_tab_change_releases_focus() -> None:
    """タブ切替でフォーカスをタブ枠へ戻す（矢印キー奪取防止）。"""
    from pokecon.app.Window import PokeControllerApp

    assert hasattr(PokeControllerApp, "_unfocus_setting_tab")
    src = Path("SerialController/pokecon/app/Window.py").read_text(encoding="utf-8")
    assert "on_tab_changed=lambda _k: self._unfocus_setting_tab()" in src
    assert "focus_set" in src


def test_setting_tabs_separate_four_sections() -> None:
    """実行/操作/接続/機器の 4 タブへ分離する。"""
    from pokecon.app import Window

    assert hasattr(Window.PokeControllerApp, "_build_setting_tabs")
    chrome_src = Path("SerialController/pokecon/ui/shell/chrome.py").read_text(
        encoding="utf-8"
    )
    for tab in ("実行", "操作", "接続", "機器"):
        assert tab in chrome_src
    for path, frame in (
        ("SerialController/pokecon/ui/serial_panel.py", "tab_serial"),
        ("SerialController/pokecon/ui/controller_panel.py", "tab_controller"),
        ("SerialController/pokecon/ui/audio_panel.py", "tab_audio"),
        ("SerialController/pokecon/ui/command_panel.py", "tab_command"),
    ):
        assert frame in Path(path).read_text(encoding="utf-8")


def test_audio_tab_has_no_diagnostic_record_or_latency_buttons() -> None:
    """Test Rec と遅延計測は外した。Monitor と Level で疎通は確かめられ、
    実測値はどこからも使われていなかったため（計測本体は tools 用に core に残す）。
    """
    from pokecon.ui.audio_panel import AudioPanel

    assert not hasattr(AudioPanel, "recordAudioTest")
    assert not hasattr(AudioPanel, "measureLatency")
    src = Path("SerialController/pokecon/ui/audio_panel.py").read_text(encoding="utf-8")
    assert "Test Rec" not in src
    assert "遅延計測" not in src
