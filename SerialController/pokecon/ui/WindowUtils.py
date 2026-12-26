"""WindowUtils.py - Window.py から切り出した小道具.

ここに置くのは「画面の状態（self）を一切見ない関数」だけ。入力を与えると
出力が決まるだけの処理で、GUI と混ぜておく理由が無いものを集めている。

逆に言うと、self を見る必要が出た関数はここへ置いてはいけない。置いた
時点で Window を import し返すことになり、分離した意味が消える。
"""

from __future__ import annotations

import hashlib
import inspect
import os
import re
import subprocess
import tkinter as tk
import tkinter.ttk as ttk
from tkinter.scrolledtext import ScrolledText
from typing import Any

from loguru import logger
from pokecon import paths
from pokecon.domain.display_mode import SHOW_SIZES

# アプリの場所。このファイルの位置から決める（起動場所に依存しない）。
APP_DIR = paths.BASE_DIR

OPEN_DIR_ICON_PATH = os.path.join(APP_DIR, "assets", "icons8-OpenDir-16.png")

# 選択肢の候補値。画面に書き並べず、ここを唯一の表にする。
# 候補に無い値の扱いは読む側が決める（矯正すると利用者の設定が壊れる）。
FPS_VALUES = [60, 45, 30, 15, 5]
BAUD_RATE_VALUES = [9600, 4800, 19200, 38400, 57600, 115200]
# プレビューの固定サイズ。実体は core.display_mode が正（表は複製せず変換だけ）。
SHOW_SIZE_VALUES = list(SHOW_SIZES)
# sdl: GPU（Windows は D3D11 / Linux は OpenGL、SDL2 経由）。auto はこれを第一候補にする。
RENDERER_VALUES = ["auto", "sdl", "gdi", "photo"]
COM_PORT_NOT_FOUND = "(ポートが見つかりません)"


def listComPorts() -> list[tuple[str, str]]:
    """接続されているシリアルポートを (デバイス名, 表示名) で返す。

    pyserial 同梱の list_ports を使う。カメラ名の列挙と違って
    OS ごとの分岐が要らず、Windows / macOS / Linux で同じに書ける。
    """
    try:
        from serial.tools import list_ports
    except ImportError:
        logger.error("pyserial の list_ports が見つかりません")
        return []

    ports = []
    for port in sorted(list_ports.comports(), key=lambda p: p.device):
        desc = (port.description or "").strip()
        # 説明が device と同じだと 'COM3: COM3' と重複するので省く
        if desc and desc != port.device:
            label = f"{port.device}: {desc}"
        else:
            label = port.device
        ports.append((port.device, label))
    return ports


def portToNumber(device: str) -> int:
    """'COM3' から 3 を取り出す。COM 形式でなければ 0。

    settings.ini の com_port(int) を保つためだけの変換。
    /dev/tty.usbserial-A5 のような名前から末尾の数字を取ると
    別のデバイスを指してしまうため、COM<数字> のときだけ変換する。
    """
    matched = re.fullmatch(r"COM(\d+)", (device or "").strip(), re.IGNORECASE)
    return int(matched.group(1)) if matched else 0


def deviceKey(device_path: str) -> str:
    """DevicePath から短い識別子を作る。

    DevicePath は100文字を超えることがあり、そのままでは一覧に出せない。
    USB のインスタンス ID を含めてハッシュし、先頭6桁だけを使う。
    """
    if not device_path:
        return ""
    digest = hashlib.md5(device_path.encode("utf-8", "ignore")).hexdigest()
    return digest[:6]


def cameraLabel(cam_id: int, name: str, key: str) -> str:
    """'0: ボード名 [a1b2c3]' の形にする。同名でも見分けられる。"""
    return f"{cam_id}: {name}" + (f" [{key}]" if key else "")


def selectCombobox(combobox: ttk.Combobox, value: str) -> None:
    """設定値が候補に無くても落ちないようにする。

    ウィジェットは触るが、触るのは引数で渡されたものだけ。画面全体の
    状態は見ないので、ここへ置いても Window へ依存しない。
    """
    values = list(combobox["values"])
    if value in values:
        combobox.current(values.index(value))
    else:
        logger.warning(f"'{value}' is not in {values}. fallback to the first item.")
        combobox.current(0)


def makeLogText(holder: Any) -> tk.Text:
    """ログ表示用の Text を作る（2つの欄で同じ設定を使う）。"""
    # 幅で単語折り返しする。長い行が来るたび折り返し計算で
    # レイアウトを取り直すが、右端カットより読みやすさを優先する。
    text = tk.Text(holder.container, wrap="word")
    text.config(blockcursor=True, height=10, insertunfocussed="none", maxundo=0)
    text.config(relief="flat", state="disabled", undo=False, width=50)
    text.pack(expand=True, fill="both", side="top")
    holder.add_child(text)
    holder.config(borderwidth="1", padding="1", relief="sunken")
    return text


def acceptsGuiArg(cmd_class: type) -> bool:
    """__init__ が gui（認識位置表示用）を受け取れるかを判定する。

    旧実装は except TypeError で握っていたため、コマンド内部で起きた
    TypeError まで「古い形式」と誤判定し引数1つで再生成していた。
    シグネチャを見て渡せる引数の数を先に決める。
    """
    try:
        params = inspect.signature(cmd_class).parameters
    except (TypeError, ValueError):
        return False

    # *args を持つなら何でも渡せる
    if any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params.values()):
        return True

    # self は signature() の対象外（生成時の引数だけが残る）。
    # cam を除いて、あと1つ以上受け取れるか
    positional = [
        p
        for p in params.values()
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]
    return len(positional) >= 2


def acceptsAudioArg(cmd_class: type) -> bool:
    """__init__ が audio（音声源）を受け取れるかを判定する。

    acceptsGuiArg と同じくシグネチャで先に決める（except TypeError
    での握りは、コマンド内部の例外を誤判定するため使わない）。
    """
    try:
        params = inspect.signature(cmd_class).parameters
    except (TypeError, ValueError):
        return False

    # *args を持つなら何でも渡せる
    if any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params.values()):
        return True

    # self は signature() の対象外。1つ以上受け取れるか
    positional = [
        p
        for p in params.values()
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]
    return len(positional) >= 1


_TOKEN_QUERY = 0x0008
_TOKEN_INTEGRITY_LEVEL = 25
_SECURITY_MANDATORY_MEDIUM_RID = 0x2000


def is_windows_low_integrity() -> bool:
    """現在のプロセスが Windows の Medium 未満（Low 整合性レベル以下）で動作しているかを返す。

    Low IL のプロセスから ``explorer.exe`` やブラウザを起動すると、
    OS 側で ``0xC0000142`` やプロファイル書込拒否で無言失敗するため事前検知する。
    非 Windows 環境や取得失敗時は例外を出さず ``False`` を返す。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class _SidAndAttributes(ctypes.Structure):
            _fields_ = [
                ("sid", ctypes.c_void_p),
                ("attributes", wintypes.DWORD),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(),
            _TOKEN_QUERY,
            ctypes.byref(token),
        ):
            return False
        try:
            needed = wintypes.DWORD(0)
            advapi32.GetTokenInformation(
                token,
                _TOKEN_INTEGRITY_LEVEL,
                None,
                0,
                ctypes.byref(needed),
            )
            if needed.value == 0:
                return False
            buf = (ctypes.c_ubyte * needed.value)()
            if not advapi32.GetTokenInformation(
                token,
                _TOKEN_INTEGRITY_LEVEL,
                buf,
                needed.value,
                ctypes.byref(needed),
            ):
                return False
            label = ctypes.cast(buf, ctypes.POINTER(_SidAndAttributes)).contents
            if not label.sid:
                return False
            count_ptr = advapi32.GetSidSubAuthorityCount(label.sid)
            if not count_ptr or count_ptr.contents.value == 0:
                return False
            rid_ptr = advapi32.GetSidSubAuthority(
                label.sid, count_ptr.contents.value - 1
            )
            if not rid_ptr:
                return False
            return int(rid_ptr.contents.value) < _SECURITY_MANDATORY_MEDIUM_RID
        finally:
            kernel32.CloseHandle(token)
    except Exception:
        return False


def openDirectory(
    directory: str, os_name: str, *, create_if_missing: bool = False
) -> None:
    """OS のファイラでフォルダを開く。

    os_name は platform.system() の値。self を見ないよう引数で受け取る。
    create_if_missing=True のときは未存在フォルダを作成してから開く。
    無い場所を開こうとしたり起動に失敗しても落とさず、警告ログと GUI ログへ案内を出す。
    """
    norm_dir = os.path.normpath(directory)
    logger.debug(f"Open folder: '{norm_dir}'")
    if not os.path.isdir(norm_dir):
        if create_if_missing:
            try:
                os.makedirs(norm_dir, exist_ok=True)
            except OSError as exc:
                msg = f"フォルダを作成できませんでした: {norm_dir} ({exc})"
                logger.warning(msg)
                print(msg)
                return
        else:
            msg = f"フォルダが見つかりませんでした: {norm_dir}"
            logger.warning(msg)
            print(msg)
            return
    if os_name == "Windows":
        if is_windows_low_integrity():
            msg = (
                "Windows の整合性レベルが Low のためフォルダを開けません。"
                f"パス: {norm_dir}（フォルダの整合性レベル設定を確認してください）"
            )
            logger.warning(msg)
            print(msg)
            return
        startfile = getattr(os, "startfile", None)
        if callable(startfile):
            try:
                startfile(norm_dir)
                return
            except OSError as exc:
                logger.warning(f"os.startfile failed for '{norm_dir}': {exc}")
        try:
            rc = subprocess.call(["explorer", norm_dir])
        except OSError as exc:
            msg = f"フォルダを開けませんでした: {norm_dir} ({exc})"
            logger.warning(msg)
            print(msg)
            return
        if rc not in (0, 1):
            msg = (
                f"フォルダを開けませんでした（explorer 終了コード "
                f"0x{rc & 0xFFFFFFFF:08X}）。パス: {norm_dir}"
            )
            logger.warning(msg)
            print(msg)
    elif os_name == "Darwin":
        try:
            subprocess.run(["open", norm_dir])
        except OSError as exc:
            msg = f"フォルダを開けませんでした: {norm_dir} ({exc})"
            logger.warning(msg)
            print(msg)
    else:
        try:
            subprocess.run(["xdg-open", norm_dir])
        except OSError as exc:
            msg = f"フォルダを開けませんでした: {norm_dir} ({exc})"
            logger.warning(msg)
            print(msg)


def openFile(file_path: str, os_name: str) -> None:
    """OS の既定アプリでファイルを開く（存在しなければ警告のみ）。"""
    norm_file = os.path.normpath(file_path)
    logger.debug(f"Open file: '{norm_file}'")
    if not os.path.isfile(norm_file):
        logger.warning(f"File not found: '{norm_file}'")
        return
    if os_name == "Windows":
        if is_windows_low_integrity():
            msg = (
                "Windows の整合性レベルが Low のためファイルを開けません。"
                f"パス: {norm_file}（フォルダの整合性レベル設定を確認してください）"
            )
            logger.warning(msg)
            print(msg)
            return
        startfile = getattr(os, "startfile", None)
        if callable(startfile):
            try:
                startfile(norm_file)
                return
            except OSError as exc:
                msg = f"ファイルを開けませんでした: {norm_file} ({exc})"
                logger.warning(msg)
                print(msg)
                return
    elif os_name == "Darwin":
        try:
            subprocess.run(["open", norm_file])
        except OSError as exc:
            logger.warning(f"ファイルを開けませんでした: {norm_file} ({exc})")
    else:
        try:
            subprocess.run(["xdg-open", norm_file])
        except OSError as exc:
            logger.warning(f"ファイルを開けませんでした: {norm_file} ({exc})")


class MyScrolledText(ScrolledText):
    """flush を持つ ScrolledText（標準出力のリダイレクト先用）。"""

    def flush(self) -> None:
        pass
