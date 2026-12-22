"""Audio device discovery, probing, and display formatting."""

from __future__ import annotations

import re
import sys
from typing import Any

from loguru import logger
from pokecon.domain import audio_dsp

AUDIO_RATE = audio_dsp.SAMPLE_RATE
AUDIO_CHANNELS = 1
AUDIO_CHUNK = 512
AUDIO_LATENCY = "low"


def _import_sounddevice() -> Any | None:
    """sounddevice を読む。無い・壊れている環境では None。"""
    try:
        import sounddevice as sd

        return sd
    except Exception as e:
        logger.debug(f"音声機能は無効です（sounddevice: {e}）")
        return None


def _resolve_sd() -> Any | None:
    """AudioCapture 側の monkeypatch を尊重して sounddevice を取得する。"""
    facade = sys.modules.get("pokecon.domain.AudioCapture")
    importer = (
        getattr(facade, "_import_sounddevice", _import_sounddevice)
        if facade is not None
        else _import_sounddevice
    )
    return importer()


def native_rate(sd: Any, want_input: bool, index: int | None) -> int:
    """デバイスの自レート。分からなければ内部レートへ落とす。"""
    try:
        if index is None:
            default = sd.default.device
            index = default[0] if want_input else default[1]
        index = int(index)
        if index < 0:
            return AUDIO_RATE
        rate = int(float(sd.query_devices()[index].get("default_samplerate") or 0))
        if rate > 0:
            return rate
    except Exception:
        pass
    return AUDIO_RATE


def audio_available() -> bool:
    """音声I/Oが使えるか。バックエンドの有無だけを見る。"""
    return _resolve_sd() is not None


def _device_names(want_input: bool) -> list[str]:
    """入力／出力に出せるデバイス名の一覧。失敗時は空リスト。"""
    return [name for _, name in device_entries(want_input)]


def device_entries(want_input: bool) -> list[tuple[int, str]]:
    """(番号, 名前) の一覧。番号は sounddevice のデバイス番号そのもの。"""
    sd = _resolve_sd()
    if sd is None:
        return []
    return _device_entries_sd(sd, want_input)


def _device_entries_sd(sd: Any, want_input: bool) -> list[tuple[int, str]]:
    """指定バックエンドから (番号, 名前) を集める。失敗時は空リスト。"""
    try:
        devices = sd.query_devices()
    except Exception as e:
        logger.warning(f"音声デバイスを列挙できません: {e}")
        return []
    found = []
    for index, dev in enumerate(devices):
        try:
            channels = (
                dev["max_input_channels"] if want_input else dev["max_output_channels"]
            )
            if int(channels or 0) > 0:
                found.append((index, str(dev["name"])))
        except (KeyError, TypeError, ValueError):
            continue
    return found


def format_display(index: int, name: str, est_ms: float = -1.0) -> str:
    """選択欄の表示名。推定遅延が分かれば "番号: 名前 [est. XXms]"。"""
    base = f"{index}: {name}"
    if est_ms is None or est_ms < 0:
        return base
    return f"{base} [est. {int(round(est_ms))}ms]"


def display_entries(entries: list[tuple[int, str]]) -> list[str]:
    """選択欄の表示名（"番号: 名前"）。番号で同名を区別する。"""
    return [format_display(index, name) for index, name in entries]


def parse_display(text: str) -> int | None:
    """表示名から番号を取り出す。形が違えば None。"""
    head, sep, _ = str(text).partition(":")
    if not sep:
        return None
    try:
        return int(head.strip())
    except ValueError:
        return None


def display_for(want_input: bool, spec: str | int | None) -> str:
    """設定値に対応する表示名。見つからなければ設定値そのまま。"""
    if spec is None:
        return ""
    text = str(spec).strip()
    if not text:
        return ""
    for index, name in device_entries(want_input):
        if text == str(index) or text == name:
            return f"{index}: {name}"
    return text


_GUESS_STOPWORDS = frozenset(
    {
        "usb",
        "video",
        "camera",
        "audio",
        "device",
        "devices",
        "microphone",
        "speaker",
        "input",
        "output",
        "hd",
        "the",
        "and",
        "or",
    }
)


def _guess_tokens(text: str) -> set[str]:
    """照合用の語集合。小文字化・3文字以上・汎用語除外。"""
    return {
        token
        for token in re.split(r"[^0-9a-z]+", str(text).lower())
        if len(token) >= 3 and token not in _GUESS_STOPWORDS
    }


def guess_capture_input(camera_name: str, entries: list[tuple[int, str]]) -> int | None:
    """カメラ名から取込口（キャプチャボード音声）の番号を推定する。"""
    wanted = _guess_tokens(camera_name)
    if not wanted:
        return None
    best: int | None = None
    best_score = 1
    for index, name in entries:
        score = len(wanted & _guess_tokens(name))
        if score > best_score:
            best_score = score
            best = index
    return best


def probe_details(want_input: bool) -> list[tuple[int, str, float]]:
    """開ける (番号, 名前, 推定遅延ms) だけを返す。重いので裏で回すこと。"""
    sd = _resolve_sd()
    if sd is None:
        return []
    found: list[tuple[int, str, float]] = []
    for index, name in _device_entries_sd(sd, want_input):
        try:
            rate = native_rate(sd, want_input, index)
            params = {
                "samplerate": rate,
                "channels": AUDIO_CHANNELS,
                "dtype": "float32",
                "blocksize": AUDIO_CHUNK,
                "device": index,
                "latency": AUDIO_LATENCY,
            }
            stream = (
                sd.InputStream(**params) if want_input else sd.OutputStream(**params)
            )
            try:
                est_ms: float = round(float(stream.latency) * 1000.0)
            except Exception:
                est_ms = -1.0
            try:
                stream.close()
            except Exception:
                pass
            found.append((index, name, est_ms))
        except Exception as e:
            logger.debug(f"音声デバイスを使えません [{index}]{name}: {e}")
    return found


def probe_openable(want_input: bool) -> list[tuple[int, str]]:
    """実際に開ける (番号, 名前) だけを返す。重いので裏で回すこと。"""
    return [(index, name) for index, name, _ in probe_details(want_input)]


def resolve_device(want_input: bool, spec: str | int | None) -> int | str | None:
    """設定値を open に渡せる形へ直す。空は既定（None）。"""
    if spec is None:
        return None
    if isinstance(spec, int):
        return spec
    text = str(spec).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    parsed = parse_display(text)
    if parsed is not None:
        return parsed
    for index, name in device_entries(want_input):
        if name == text:
            return index
    return text


def list_input_devices() -> list[str]:
    """録音に使えるデバイス名の一覧。"""
    return _device_names(True)


def list_output_devices() -> list[str]:
    """再生に使えるデバイス名の一覧。"""
    return _device_names(False)
