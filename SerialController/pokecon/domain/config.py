#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""config.py - settings.ini の書式知識（Tkなし・純粋関数）。

Settings.GuiSettings は Tk 変数の鏡とファイル入出力の手順だけを持ち、
既定値・補正・移行の判断はここへ委ねる。ここは tkinter も loguru も
読まないので、ヘッドレスの検証でそのまま動く。

ini の書式自体は変えない。利用者の既存ファイルがそのまま読めること。
"""

from __future__ import annotations

import configparser
import hashlib
import os
import re
from typing import Any

from pokecon.domain import config_schema
from pokecon.domain.display_mode import (
    DEFAULT_LAYOUT,
    DEFAULT_SHOW_MODE,
)
from pokecon.domain.pad_layout import AUTO as PAD_AUTO
from pokecon.domain.pane_arrangement import DEFAULT_ARRANGEMENT

# キーコンフィグが扱うセクション。KeyConfig / Keyboard の双方が参照する。
KEYMAP_SECTIONS: tuple = ("KeyMap-Button", "KeyMap-Direction", "KeyMap-Hat")


def sanitize_profile(name: Any) -> str:
    """プロファイル名をファイル名に使える形へ正規化する。

    利用者が任意の文字を渡せるため、素通しにすると
    --profile ../../foo のような指定でフォルダ外へ書けてしまう。
    英数字と _ - 以外は _ に潰し、全て落ちる名前（日本語のみ等）は
    ハッシュで代替して一意性を保つ。
    """
    if not name:
        return ""
    cleaned = re.sub(r"[^0-9A-Za-z_-]", "_", str(name)).strip("_")
    cleaned = re.sub(r"_+", "_", cleaned)
    if not cleaned:
        digest = hashlib.md5(str(name).encode("utf-8")).hexdigest()
        cleaned = "p" + digest[:8]
    return cleaned[:32]


def profile_path(setting_path: str, profile: str) -> str:
    """プロファイル名から settings ファイルのパスを作る。

    空文字列および 'default' は既定の settings.ini を指す（control_discovery の
    DEFAULT_PROFILE_KEY と意味を揃え、settings.default.ini の誤生成を防ぐ）。
    """
    cleaned = str(profile or "").strip()
    if not cleaned or cleaned.lower() == "default":
        return setting_path
    root, ext = os.path.splitext(setting_path)
    return f"{root}.{cleaned}{ext}"


def default_sections() -> dict[str, dict[str, Any]]:
    """既定値。呼び出すたびに新しい辞書を返す（書き換えてよい）。"""
    return {
        "General Setting": {
            "camera_id": 0,
            "camera_key": "",
            "com_port": 0,
            "com_port_name": "",
            "baud_rate": 9600,
            # bcon 系の通信速度（BAUD_TABLE の index 0-4）。レガシーは
            # baud_rate を使い、こちらは bcon のときだけ読む。
            "bcon_baud_index": 3,
            "fps": 60,
            "show_size": "640x360",
            # プレビューの表示モード。fixed … プリセットで固定 /
            # fit … ウィンドウに合わせて拡大縮小。候補は core.display_mode
            "show_mode": DEFAULT_SHOW_MODE,
            # 描画方式。候補は WindowUtils.RENDERER_VALUES が正
            "renderer": "auto",
            "is_show_realtime": True,
            "is_show_serial": False,
            "is_use_keyboard": True,
            "is_use_gamepad": False,
            "gamepad_index": 0,
            # ゲームパッドのスティック遊び（0〜16383、既定1638=最大値の5%）。
            # XInput 既定 7849・約24% より浅く、Pro コン実測ブレ（1600前後）を抑える。
            "gamepad_deadzone": 1638,
            # 仮想コントローラの形。auto は接続中のパッド名に合わせる。
            # 候補は core.pad_layout.LAYOUTS が正。
            "controller_layout": PAD_AUTO,
            "is_use_left_stick_mouse": False,
            "is_use_right_stick_mouse": False,
            "is_take_stick_log": False,
        },
        "Window": {
            # 空文字なら OS 任せ（従来どおりの位置に出る）
            "geometry": "",
            "restore_geometry": True,
            # ログ欄の仕切り位置(0.0〜1.0)。上側の占める割合
            "log_sash_ratio": 0.6,
            # ウィンドウのレイアウト。standard / compact / preview のいずれか。
            # 複数台を 1 画面に並べるときに compact / preview を選ぶ。
            # 候補は core.display_mode.LAYOUTS が正。
            "layout": DEFAULT_LAYOUT,
            # プロファイルごとの色（#RRGGBB）。空文字なら色を出さない。
            # 候補は core.display_mode.PROFILE_COLORS が正。
            "profile_color": "",
            # 欄の並べ方。tabs_right（タブを右・全高）/ log_right（ログを右）/
            # log_bottom（ログを下）。旧値 side / stack は読込時に自動移行する。
            # 候補は core.pane_arrangement.ARRANGEMENTS が正。
            "arrangement": DEFAULT_ARRANGEMENT,
            # 設定タブとログ欄の表示（False で折りたたむ）。
            "show_tabs": True,
            "show_log": True,
            # 仕切り位置（形ごとの割合、JSON）。空なら既定の位置。
            "pane_sashes": "",
            # 下端の状態バーに常時表示する項目（カンマ区切り）。
            # state/target/input/bcon/camera/fps。表示(V)メニューで選ぶ。
            "status_items": "state,target,input,bcon,camera,fps",
            # 外観テーマ（light / dark）。既定は落ち着いたライトテーマ。
            "theme": "light",
        },
        "Input Log": {
            # プリセット名（simple / detail / compact / csv / command / raw）
            # かテンプレート文字列そのもの。詳細は InputLog.py の冒頭
            "format": "simple",
            "enabled": True,
            "log_stick_change": False,
            # 記録する操作。PRESS,RELEASE,CHANGE をカンマ区切りで。
            # 空なら書式ごとの既定に従う（command は RELEASE のみ）。
            "actions": "",
            # スティック変化の間引き閾値（0 にすると全変化を記録）
            "stick_change_min_deg": 15.0,
            "stick_change_min_mag": 0.25,
            "stick_deadzone": 0.05,
        },
        "Log View": {
            # ログ欄の表示。絞り込み（どの水準を出すか）は保存しない
            # （次の起動で「行が出ない」と迷わせないため）。
            # 各行の先頭に時刻（時:分:秒.ミリ秒）を出す
            "show_time": True,
            # 長い行を欄の幅で折り返す（False なら横スクロール）
            "wrap": True,
            # 同じ行の連続を1行にまとめて「×N」を添える
            "group_similar": True,
            # エラーと警告を下の欄（結果とエラー）にも集める
            "collect_problems": True,
        },
        "Transport": {
            # 通信方式のプリセット名。Transport.py の登録簿にある名前。
            # 組み込みは legacy_text（従来と同じテキスト行）・switch-bcon。
            # 旧名 bcon は別名として受け付ける。
            # 既定は legacy_text のまま（既存の設定ファイルを変えない）。
            "name": "legacy_text",
            # 自作の Transport を置くフォルダ（ブックの場所からの
            # 相対でも絶対でもよい）。各 .py は register(register)
            # という関数を持つこと。空なら読み込まない。
            "plugin_dir": "",
            # ライブ入力の最低保持ミリ秒。40ms間隔の連打を滞留なく
            # 通す上限が16ms（8msスロット量子化で実効16ms×2状態=32ms）。
            # 8〜64以外は補正で既定へ戻す。
            "live_min_dwell_ms": 16,
        },
        "Arbitration": {
            # 入力調停。off / human / script のいずれか。
            #   off    … 調停しない（本家と同じ挙動。既定）
            #   human  … 人の操作を優先する
            #   script … スクリプトを優先し、実行中の手操作を断る
            "mode": "off",
            # 優先された側が書いてから、反対側を断る秒数。
            "cooldown": "2.0",
        },
        "Audio": {
            # 音声入力の指定。空なら既定の入力を使う。番号（列挙の
            # "番号: 名前" の番号）が確実。同名重複があるため名前より
            # 番号を推奨する。旧来の名前も読める（先頭一致へ解決する）。
            "input_device": "",
            # モニター再生の出力先。書式は入力と同じ。
            "output_device": "",
            # ゲーム音のモニター再生。既定OFF（ハウリング・遅延・
            # 無音環境の混乱を避けるため、使う人だけが入れる）。
            "monitor_enabled": False,
            # モニター音量。0.0〜1.0。範囲外は補正で既定へ戻す。
            "monitor_volume": 0.8,
        },
        "PreviewFilter": {
            # メイン画面の表示専用フィルタ（OBSの色補正に相当）。
            # 認識・保存には影響しない。ON/OFF自体は持たず、起動時は
            # 常にOFF（不意の加工表示を避ける）。補正5項目の既定は
            # core.preview_filter.DEFAULT_CORRECTION と揃えること。
            # ガンマ 0.1〜3.0。
            "gamma": 1.0,
            # コントラスト 0起点±2.0（倍率=1.0+値）。
            "contrast": 0.0,
            # 輝度 -100〜100。
            "brightness": 0,
            # 彩度 0.0〜3.0。
            "saturation": 1.0,
            # 色相シフト -90〜90。
            "hue_shift": 0,
            # 色抽出のHSV範囲（H 0〜179、S・V 0〜255）。
            "lower_h": 0,
            "lower_s": 0,
            "lower_v": 0,
            "upper_h": 179,
            "upper_s": 255,
            "upper_v": 255,
            # 抽出の見せ方。gray_out … 対象外グレー / mask … 白黒。
            "mode": "gray_out",
        },
        "Pokemon Home": {
            "Season": 1,
            "Single or Double": "シングル",
        },
        "KeyMap-Button": {
            "Button.Y": "y",
            "Button.B": "b",
            "Button.X": "x",
            "Button.A": "a",
            "Button.L": "l",
            "Button.R": "r",
            "Button.ZL": "k",
            "Button.ZR": "e",
            "Button.MINUS": "m",
            "Button.PLUS": "p",
            "Button.LCLICK": "q",
            "Button.RCLICK": "w",
            "Button.HOME": "h",
            "Button.CAPTURE": "c",
        },
        "KeyMap-Direction": {
            # 左スティック。斜めは上下と左右の同時押しで入るため、
            # 既定では斜めに専用キーを割り当てない（空 = 未割当）。
            "Direction.UP": "Key.up",
            "Direction.RIGHT": "Key.right",
            "Direction.DOWN": "Key.down",
            "Direction.LEFT": "Key.left",
            "Direction.UP_RIGHT": "",
            "Direction.DOWN_RIGHT": "",
            "Direction.DOWN_LEFT": "",
            "Direction.UP_LEFT": "",
        },
        "KeyMap-Hat": {
            # 十字キー。既定では割り当てない（左スティックと同じキーに
            # なると重複するため、必要な人がキーコンフィグで設定する）。
            # 旧既定値 10000 などは Keyboard 側が int として解釈し、
            # キーボードのどのキーとも一致しないため機能していなかった。
            "Hat.TOP": "",
            "Hat.TOP_RIGHT": "",
            "Hat.RIGHT": "",
            "Hat.BTM_RIGHT": "",
            "Hat.BTM": "",
            "Hat.BTM_LEFT": "",
            "Hat.LEFT": "",
            "Hat.TOP_LEFT": "",
            "Hat.CENTER": "",
        },
        "IMU": {
            # ジャイロ入力源。hid … ProCon USB HID直結（既定） /
            # sensor … 実コントローラのSDLセンサー / sine … SINE波形 /
            # step … STEP波形 / rest … 静止値 / manual … 手動入力。
            "source": "hid",
            # センサー用パッド番号（SdlPadReaderと同じ番号空間）。
            "pad_index": 0,
            # SINE波形のgyro軸（0..2）・振幅raw・周期秒。
            "sine_axis": 2,
            "sine_amp": 4096,
            "sine_period_s": 2.0,
            # STEP波形のgyro軸（0..2）・値raw・継続秒。
            "step_axis": 2,
            "step_raw": 5899,
            "step_duration_s": 4.0,
            # 静止加速度Z（Switch生値。既定4096=1g）。
            "acc_z": 4096,
            # 静止値ソースの加速度X/Y（Switch生値）。実入力の静止ベクトルを
            # 再現し、値そのものと入力経路を切り分けるための診断用。
            "acc_x": 0,
            "acc_y": 0,
            # 手動入力ソースのジャイロ6軸（加速度はacc_x/y/zを共用）。
            "manual_gx": 0,
            "manual_gy": 0,
            "manual_gz": 0,
            # 軸変換（SDL→Switch）。既定はSDLのSwitch→SDL変換の逆写像
            # （Sw_X=-SDL_Z・Sw_Y=-SDL_X・Sw_Z=+SDL_Y）。
            "accel_axes": "2,0,1",
            "accel_signs": "-1,-1,1",
            "gyro_axes": "2,0,1",
            "gyro_signs": "-1,-1,1",
            # HID直結用の軸変換。HIDの生値は既にSwitchフレームなので恒等が
            # 正しい。接頭辞なしの accel_axes/… は SDL センサー用。
            "hid_accel_axes": "0,1,2",
            "hid_accel_signs": "1,1,1",
            "hid_gyro_axes": "0,1,2",
            "hid_gyro_signs": "1,1,1",
            # HID直結のジャイロ軸別倍率（3要素・0.01〜4.0）。既定は等倍。
            # 軸ごとの感度差を実測で補正するためのトリム。SDL経路には
            # 適用しない（gyro_scale が全経路の倍率）。
            "hid_gyro_scale": "1.0,1.0,1.0",
            # ジャイロバイアス（rad/s・3要素）。補正値の永続先。
            "gyro_bias": "0.0,0.0,0.0",
            # ジャイロの不感帯（dps）。既定0（無効）にして小さい動きを
            # 残す。必要なら 1〜3 程度を入れる。
            "gyro_dead_dps": 0.0,
            # ジャイロ出力の倍率。1.0で生値そのまま。コンソール側の
            # スケール解釈が想定と違う場合の実測用トリム（0.01〜4.0）。
            "gyro_scale": 1.0,
            # ジャイロの記録と再生（.pgyro）。record_path は送出値を保存する
            # 先、play_path は「記録の再生」で読むファイル。BASE_DIR 起点の
            # 相対パスも可（起動時に os.chdir(BASE_DIR) される）。
            "record_path": "records/motion.pgyro",
            "play_path": "",
            # マウスでジャイロを操作する入力源。移動量 [count] を角度へ
            # 直し、未送出分を次のサンプルへ繰り越す。
            # sensitivity は deg/count（800DPIで約23cm/360°が0.05）。
            "mouse_sensitivity": 0.05,
            "mouse_ratio_y": 1.0,
            "mouse_invert_x": False,
            "mouse_invert_y": False,
            # ヨー/ピッチを載せるジャイロ軸（0..2）と符号（+1/-1）。
            # 既定は機体座標の Z=ヨー・Y=ピッチ、右移動で右向き。
            "mouse_yaw_axis": 2,
            "mouse_yaw_sign": -1,
            "mouse_pitch_axis": 1,
            "mouse_pitch_sign": 1,
            # 未送出角度の上限 [度]。速いフリックの遅れを抑える。
            "mouse_backlog_deg": 30.0,
            # 1サンプルに出す割合（0.05..1.0）。1.0で全量。
            "mouse_smoothing": 1.0,
            # 送出台の姿勢に合わせて加速度（重力）を回す。ゲームが
            # 重力でピッチを水平へ戻すのを防ぐ。0で固定重力。
            "mouse_gravity_follow": True,
            # 感度補助。DPIと「マウス何cmで360°」から感度を逆算する。
            "mouse_dpi": 800,
            "mouse_cm_per_360": 20.0,
            # ジャイロ係数 [dps/LSB]。実機のSPI較正で確定させるまでの
            # 上書き口（既定は0x30の公称値）。
            "mouse_deg_per_lsb": 0.06103,
            # PC→Picoのサンプル周期 [ms]。0x30の5ms×3に合わせる。
            "mouse_interval_ms": 5,
            # ピッチの上限 [度]。真上・真下でヨー軸が定まらないのを避ける。
            "mouse_pitch_limit_deg": 89.0,
            # ロール操作の修飾。none / right（右ボタン中） / shift。
            # ロール軸は機体X（前後）が既定。
            "mouse_roll_modifier": "none",
            "mouse_roll_axis": 0,
            "mouse_roll_sign": 1,
            # 姿勢を水平・正面へ戻すホットキー。
            "mouse_reset_hotkey": "ctrl+alt+r",
            # キャプチャ解除のグローバルホットキー（修飾キー必須）。
            "mouse_hotkey": "ctrl+alt+m",
        },
    }


def _parse_bool(value: Any) -> bool | None:
    """configparser が受ける真偽値表記を bool へ直す。読めなければ None。

    表そのものは configparser に任せる（1/yes/true/on/0/no/false/off、
    大小文字を問わない）。保存時は True / False の正規形へ揃える。
    """
    if not isinstance(value, str):
        return None
    return configparser.ConfigParser.BOOLEAN_STATES.get(value.strip().lower())


def _parse_axis_map(text: str, valid: tuple[int, ...]) -> tuple[int, int, int] | None:
    """軸変換の3要素を読む。読めなければNone。"""
    try:
        parts = [int(v.strip()) for v in str(text).split(",")]
    except (TypeError, ValueError, AttributeError):
        return None
    if len(parts) != 3 or any(v not in valid for v in parts):
        return None
    return (parts[0], parts[1], parts[2])


def _parse_bias(text: str) -> tuple[float, float, float] | None:
    """バイアスの3要素を読む。読めなければNone。"""
    try:
        parts = [float(v.strip()) for v in str(text).split(",")]
    except (TypeError, ValueError, AttributeError):
        return None
    if len(parts) != 3:
        return None
    import math

    if not all(math.isfinite(v) for v in parts):
        return None
    return (parts[0], parts[1], parts[2])


def parse_imu_axis_map(
    text: str, valid: tuple[int, ...]
) -> tuple[int, int, int] | None:
    """UI側から軸変換を読む口（バリデーションと同一規則）。"""
    return _parse_axis_map(text, valid)


def parse_imu_bias(text: str) -> tuple[float, float, float] | None:
    """UI側からバイアスを読む口（バリデーションと同一規則）。"""
    return _parse_bias(text)


def parse_imu_scale(text: str) -> tuple[float, float, float] | None:
    """HID直結の軸別倍率を読む口（0.01〜4.0の3要素）。"""
    scale = _parse_bias(text)
    if scale is None or any(not 0.01 <= v <= 4.0 for v in scale):
        return None
    return scale


def complete_missing(
    parser: configparser.ConfigParser, *, legacy_arrangement: bool = False
) -> list[str]:
    """不足項目と不正値を既定値へ補正する。直した箇所の一覧を返す。

    legacy_arrangement は、設定ファイルが既に存在したのに arrangement
    キーが無い場合に使う。新規既定の tabs_right ではなく、旧既定の
    log_right を入れて既存利用者の見た目を変えない。
    書き出しは呼び出し側が行う（ここは辞書を直すだけ）。
    """
    had_arrangement = parser.has_option("Window", "arrangement")
    defaults = default_sections()
    changed: list[str] = []
    for section, values in defaults.items():
        if not parser.has_section(section):
            parser[section] = {k: str(v) for k, v in values.items()}
            changed.append(section)
            continue
        for key, value in values.items():
            if key not in parser[section]:
                parser[section][key] = str(value)
                changed.append(f"{section}.{key}")
    changed.extend(
        config_schema.validate_sections(
            parser,
            defaults,
            had_arrangement=had_arrangement,
            legacy_arrangement=legacy_arrangement,
            parse_bool=_parse_bool,
            parse_axis_map=_parse_axis_map,
            parse_bias=_parse_bias,
            parse_scale=parse_imu_scale,
        )
    )
    return changed


def migrate_legacy_keymap(parser: configparser.ConfigParser) -> list[str]:
    """KeyMap に残った旧プレースホルダ（10000 等の数値）を未割当に直す。

    旧版は Hat/Direction の既定値に 10000・20001 といった数値を入れて
    いた。これはキーボードのどのキーとも対応しない見せかけの値で、
    Keyboard 側は解釈できず毎回 WARNING を出す（実害は無いが、起動の
    たび13行流れて本当の警告が埋もれる）。complete_missing は「無い
    キー」しか補わないため、既に値がある以上そのまま残ってしまう。
    数値だけの値は未割当（空文字）とみなして書き換える。利用者が
    自分で割り当てた値は "a" や "Key.up" の形なので巻き込まない。
    直した箇所の一覧を返す。書き出しは呼び出し側が行う。
    """
    changed = []
    for section in KEYMAP_SECTIONS:
        if not parser.has_section(section):
            continue
        for key, value in parser.items(section):
            stripped = value.strip()
            # "1" のような1文字の数字は実際に押せるキーなので残す。
            # 旧プレースホルダは 10000・20001 のように複数桁だけ。
            if len(stripped) > 1 and stripped.isdigit():
                parser[section][key] = ""
                changed.append(f"{section}.{key}")
    return changed


def str_values(values: dict[str, Any]) -> dict[str, str]:
    """ini へ書けるよう値を文字列へ揃える（generate と同じ規則）。"""
    return {k: str(v) for k, v in values.items()}


def write_defaults(path: str) -> None:
    """既定値だけで settings.ini を作る（Tk を使わない）。

    Keyboard（tkinter を持たない層）が「既定の場所に ini が無い」ときに
    呼ぶ。GuiSettings を呼ぶと runtime → app の依存ができ、Tk の無い
    環境でも設定を用意できなくなるため、書式の知識を持つここへ置く。
    """
    parser = configparser.ConfigParser()
    # キー名の大文字小文字を保つ（既存の settings.ini と同じ扱い）。
    # typeshed は optionxform をメソッドとして型付けしているため代入は無視する。
    parser.optionxform = str  # type: ignore[method-assign,assignment]
    for section, values in default_sections().items():
        parser[section] = str_values(values)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as file:
        parser.write(file)
    os.replace(tmp_path, path)
    if os.name == "posix":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def update_section(path: str, section: str, values: dict[str, Any]) -> None:
    """settings.ini の特定セクションだけを部分更新する（他セクションの未保存値を壊さない）。"""
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # type: ignore[method-assign,assignment]
    if os.path.isfile(path):
        parser.read(path, encoding="utf-8")
    if not parser.has_section(section):
        parser.add_section(section)
    for key, value in values.items():
        parser[section][str(key)] = str(value)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as file:
        parser.write(file)
    os.replace(tmp_path, path)
