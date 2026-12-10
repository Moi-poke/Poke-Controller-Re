"""Vision/image helper CLI subcommands (frame/template/match/color)."""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path
from typing import Any

from blockly_cli.common import (
    EXIT_OK,
    EXIT_USAGE,
    _app_dir,
    _editor_client,
    _fail,
    _print_json,
)


def _read_image(path: str, match_mod: Any) -> tuple[bytes | None, str | None]:
    """画像ファイルを読む（サイズ上限つき）。失敗時は日本語の理由を返す。"""
    try:
        raw = Path(path).read_bytes()
    except OSError as e:
        return None, f"画像を読めません: {path}（{e}）"
    if len(raw) > match_mod.MAX_UPLOAD_BYTES:
        limit = match_mod.MAX_UPLOAD_BYTES // (1024 * 1024)
        return None, f"画像が大きすぎます（{limit}MBまで）: {path}"
    return raw, None


def _decode(raw: bytes, match_mod: Any) -> tuple[Any, str | None]:
    """PNG 等のバイト列を BGR 画像にする。壊れていれば理由を返す。"""
    try:
        return match_mod.decode_frame_png(raw), None
    except ValueError as e:
        return None, str(e)


def _write_new(path: str, data: bytes) -> str | None:
    """既存を上書きせずに書き出す。書けなければ日本語の理由を返す。"""
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as fp:
            fp.write(data)
    except FileExistsError:
        return f"既にファイルがあります（上書きしません）: {path}"
    except OSError as e:
        return f"書き出せません: {path}（{e}）"
    return None


def _parse_ratio(value: object) -> float:
    """一致率（0〜1）を検査する。おかしければ ValueError。"""
    try:
        ratio = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError("一致率（--ratio）は0〜1の数値で書いてください") from None
    if not math.isfinite(ratio) or not 0 <= ratio <= 1:
        raise ValueError("一致率（--ratio）は0〜1の数値で書いてください")
    return ratio


def _preview_best_match(img: Any, result: Any, crop: list[int] | None) -> Any:
    """元画像の複写に検索範囲と最良一致の矩形を描く（座標系は元のまま）。"""
    import cv2

    canvas = img.copy()
    if crop is not None:
        x1, y1, x2, y2 = crop
        cv2.rectangle(canvas, (x1, y1), (x2 - 1, y2 - 1), (255, 255, 0), 2)
    color = (0, 255, 0) if result.matched else (0, 0, 255)
    x = int(result.rect.get("x", 0))
    y = int(result.rect.get("y", 0))
    w = max(1, int(result.rect.get("width", 1)))
    h = max(1, int(result.rect.get("height", 1)))
    cv2.rectangle(canvas, (x, y), (x + w - 1, y + h - 1), color, 2)
    return canvas


def _png_of(img: Any) -> bytes | None:
    """BGR 画像を PNG バイト列にする。符号化できなければ None。"""
    import cv2

    ok, buf = cv2.imencode(".png", img)
    return bytes(buf) if ok else None


def _cmd_frame(args: argparse.Namespace) -> int:
    if Path(args.output).exists():
        return _fail(args, f"既にファイルがあります（上書きしません）: {args.output}")
    from pokecon.runtime import blockly_match

    try:
        client = _editor_client(args.server)
    except ValueError as e:
        return _fail(args, str(e), code=EXIT_USAGE)
    try:
        png = client.frame()
    except ValueError as e:
        return _fail(args, str(e))
    img, error = _decode(png, blockly_match)
    if error is not None:
        return _fail(args, error)
    write_error = _write_new(args.output, png)
    if write_error is not None:
        return _fail(args, write_error)
    height, width = int(img.shape[0]), int(img.shape[1])
    message = f"フレームを保存しました: {args.output}"
    if args.json:
        _print_json(
            {
                "ok": True,
                "message": message,
                "image": args.output,
                "width": width,
                "height": height,
            }
        )
    else:
        sys.stdout.write(message + "\n")
    return EXIT_OK


def _cmd_template(args: argparse.Namespace) -> int:
    from pokecon.runtime import blockly_capture, blockly_match

    raw, error = _read_image(args.image, blockly_match)
    if error is not None:
        return _fail(args, error)
    assert raw is not None
    img, error = _decode(raw, blockly_match)
    if error is not None:
        return _fail(args, error)
    height, width = int(img.shape[0]), int(img.shape[1])
    try:
        rect = blockly_match.parse_crop(list(args.rect), width, height)
    except ValueError as e:
        return _fail(args, f"切出し範囲が不正です: {e}")
    if rect is None:  # --rect は必須なので届かない
        return _fail(args, "切出し範囲が不正です: 範囲がありません")
    x1, y1, x2, y2 = rect
    normalized = {
        "x": x1 / width,
        "y": y1 / height,
        "width": (x2 - x1) / width,
        "height": (y2 - y1) / height,
    }
    result = blockly_capture.save_template(_app_dir(args), args.name, raw, normalized)
    if result.status != "saved":
        return _fail(args, result.message)
    saved_path = _app_dir(args) / "Template" / result.rel
    saved_raw, error = _read_image(str(saved_path), blockly_match)
    if error is not None:
        return _fail(args, error)
    assert saved_raw is not None
    saved_img, error = _decode(saved_raw, blockly_match)
    if error is not None:
        return _fail(args, error)
    saved_height, saved_width = int(saved_img.shape[0]), int(saved_img.shape[1])
    message = f"保存しました: Template/{result.rel}"
    if args.json:
        _print_json(
            {
                "ok": True,
                "message": message,
                "template": result.rel,
                "width": saved_width,
                "height": saved_height,
                "rect": [x1, y1, x2, y2],
            }
        )
    else:
        sys.stdout.write(message + "\n")
    return EXIT_OK


def _cmd_match(args: argparse.Namespace) -> int:
    from pokecon.runtime import blockly_match

    try:
        threshold = blockly_match.parse_threshold(args.threshold)
    except ValueError as e:
        return _fail(args, str(e), code=EXIT_USAGE)
    raw, error = _read_image(args.image, blockly_match)
    if error is not None:
        return _fail(args, error)
    assert raw is not None
    img, error = _decode(raw, blockly_match)
    if error is not None:
        return _fail(args, error)
    height, width = int(img.shape[0]), int(img.shape[1])
    crop: list[int] | None = None
    if args.crop is not None:
        try:
            crop = blockly_match.parse_crop(list(args.crop), width, height)
        except ValueError as e:
            return _fail(args, f"検索範囲が不正です: {e}")
    if args.preview and Path(args.preview).exists():
        return _fail(args, f"既にファイルがあります（上書きしません）: {args.preview}")
    # 復号は1回だけ済ませ、ndarray のまま照合へ渡す。
    result = blockly_match.match_template(
        _app_dir(args),
        img,
        args.template,
        threshold,
        args.use_gray,
        crop,
    )
    if result.status != "ok":
        return _fail(args, result.message)
    preview_path: str | None = None
    if args.preview:
        canvas = _preview_best_match(img, result, crop)
        data = _png_of(canvas)
        if data is None:
            return _fail(args, "プレビュー画像を書き出せませんでした")
        write_error = _write_new(args.preview, data)
        if write_error is not None:
            return _fail(args, write_error)
        preview_path = args.preview
    if args.json:
        payload: dict[str, Any] = {
            "ok": True,
            "message": result.message,
            "score": float(result.score),
            "matched": bool(result.matched),
            "count": int(result.count),
            "rect": dict(result.rect),
            "width": width,
            "height": height,
            "template": args.template,
            "threshold": threshold,
            "use_gray": bool(args.use_gray),
            "crop": crop,
        }
        if preview_path is not None:
            payload["preview"] = preview_path
        _print_json(payload)
    else:
        sys.stdout.write(result.message + "\n")
    return EXIT_OK


def _cmd_color(args: argparse.Namespace) -> int:
    from pokecon.runtime import blockly_color, blockly_match

    try:
        ratio_limit = _parse_ratio(args.ratio)
    except ValueError as e:
        return _fail(args, str(e), code=EXIT_USAGE)
    try:
        lower, upper = blockly_color.parse_hsv_pair(list(args.lower), list(args.upper))
    except ValueError as e:
        return _fail(args, f"HSV が不正です: {e}", code=EXIT_USAGE)
    raw, error = _read_image(args.image, blockly_match)
    if error is not None:
        return _fail(args, error)
    assert raw is not None
    img, error = _decode(raw, blockly_match)
    if error is not None:
        return _fail(args, error)
    height, width = int(img.shape[0]), int(img.shape[1])
    crop: list[int] | None = list(args.crop) if args.crop is not None else None
    if args.preview and Path(args.preview).exists():
        return _fail(args, f"既にファイルがあります（上書きしません）: {args.preview}")
    measured, error = blockly_color.ratio_on_png(img, lower, upper, crop)
    if error is not None:
        return _fail(args, f"色の割合を測れません: {error}")
    matched = measured >= ratio_limit
    preview_path: str | None = None
    if args.preview:
        # crop を渡すとプレビューは ROI だけの画像になる（既存仕様のまま）。
        data, _, error = blockly_color.filter_png(img, lower, upper, "mask", crop)
        if error is not None or data is None:
            return _fail(args, f"プレビュー画像を作れません: {error or '不明な理由'}")
        write_error = _write_new(args.preview, data)
        if write_error is not None:
            return _fail(args, write_error)
        preview_path = args.preview
    message = (
        f"割合 {measured * 100:.1f}%（しきい値 {ratio_limit * 100:.1f}%）→"
        f" {'一致' if matched else '不一致'}"
    )
    if args.json:
        payload: dict[str, Any] = {
            "ok": True,
            "message": message,
            "ratio": float(measured),
            "matched": matched,
            "width": width,
            "height": height,
            "lower": lower,
            "upper": upper,
            "crop": crop,
        }
        if preview_path is not None:
            payload["preview"] = preview_path
        _print_json(payload)
    else:
        sys.stdout.write(message + "\n")
    return EXIT_OK


TRIAL_POLL_SECONDS = 0.2
#: サーバ側の上限に加える待ちの余裕。これを超えたら自分の runId に stop を1回送る。
TRIAL_GRACE_SECONDS = 5.0
