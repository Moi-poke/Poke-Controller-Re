"""Template matching, polling wait helpers, multi-match, and frame capture."""

from __future__ import annotations

import datetime
import os
import random
import re
import sys
import time
from collections.abc import Callable, Sequence
from os import path
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np
from loguru import logger
from pokecon.domain.Camera import BASE_DIR, imwrite
from pokecon.domain.preview_renderer import colorref_from_name
from pokecon.domain.vision.crop import (
    apply_bgr_range,
    apply_binary_threshold,
    normalize_crop,
    parse_bgr_range,
    parse_binary_threshold,
    resolve_rect_colors,
)
from pokecon.domain.vision.template_cache import (
    _imread_or_raise,
)


def _resolve_base_dir() -> str:
    facade = sys.modules.get("pokecon.domain.CommandVision")
    if facade is not None and hasattr(facade, "BASE_DIR"):
        return str(facade.BASE_DIR)
    return BASE_DIR


class VisionTemplateMatchingMixin:
    """Template matching, waitTemplate/press_until, findAllTemplates, and saveFrame."""

    if TYPE_CHECKING:
        camera: Any
        gui: Any
        gsrc: Any
        gtmpl: Any
        gres: Any
        _cuda_enabled: bool | None
        _vision_cache_lock: Any
        _cached_seq: int | None
        _match_cache: dict[Any, Any]
        wait: Callable[[float], None]
        press: Callable[..., None]
        _deadline: Callable[[float], Callable[[], bool]]
        _runElapsed: Callable[[], float]

        def _ensure_cuda(self) -> bool: ...
        def _cudaMatcher(self, dtype: int, method: int) -> Any: ...
        def _cudaTemplate(self, template_path: str, use_gray: bool) -> Any: ...
        def _readTemplateWithRecovery(
            self, template_path: str, flags: int
        ) -> np.ndarray: ...
        def _readImageOrArray(self, source: Any, flags: int) -> np.ndarray: ...
        def _readFrameOrRaise(self) -> np.ndarray: ...
        def _cropOrRaise(self, frame: np.ndarray, crop: Any) -> np.ndarray: ...
        def _checkThreshold(
            self, threshold: float, name: str = "threshold"
        ) -> float: ...
        def _checkTemplate(
            self, src: np.ndarray, template: Any, mask: Any = None
        ) -> None: ...
        def _cropKey(self, crop: Any) -> Any: ...
        def _templateMtime(self, template_path: str) -> float: ...
        def _templateReadArg(self, template_path: str | os.PathLike[str]) -> str: ...
        def get_filespec(
            self, filename: str | os.PathLike[str], mode: str = "t"
        ) -> str: ...
        def _prepareSrc(
            self, crop: Any = None, use_gray: bool = True, retain: bool = False
        ) -> np.ndarray: ...

    @staticmethod
    def _describeImageSource(source: Any) -> str:
        """show_value ログ出力用にパスまたは ndarray の表示名を返す。"""
        if isinstance(source, np.ndarray):
            return f"<ndarray shape={source.shape}>"
        return str(source)

    @staticmethod
    def _toBgrCopy(image: np.ndarray) -> np.ndarray:
        """デバッグ表示用に任意の Gray/BGR 画像を 3ch BGR コピーへ揃える。"""
        if image.ndim == 2:
            return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        return np.array(image, copy=True)

    @staticmethod
    def _bgrTupleFromColorName(
        color: str, default: tuple[int, int, int]
    ) -> tuple[int, int, int]:
        """Tk 色名等を OpenCV BGR タプルへ変換する。"""
        default_cref = (default[0] << 16) | (default[1] << 8) | default[2]
        cref = colorref_from_name(color, default=default_cref)
        return ((cref >> 16) & 0xFF, (cref >> 8) & 0xFF, cref & 0xFF)

    def _showDebugImage(self, image: np.ndarray, title: str = "image") -> None:
        """show_image=True 時のデバッグ画像を GUI へ表示する（ヘッドレス安全）。"""
        gui = getattr(self, "gui", None)
        popup_fn = getattr(gui, "popupImage", None) if gui is not None else None
        if callable(popup_fn):
            popup_fn(self._toBgrCopy(image), title=title)
        else:
            logger.info(f"GUI が無いため show_image({title!r}) の表示を省略しました。")

    def _prepareMatchSource(
        self,
        norm_crop: list[int],
        *,
        use_gray: bool,
        bgr_bounds: tuple[np.ndarray, np.ndarray] | None,
        bin_params: tuple[float, float] | None,
    ) -> np.ndarray:
        """照合ソース画像を準備し、BGR 色抽出・二値化を適用する。"""
        if bgr_bounds is not None:
            raw_bgr = self._prepareSrc(norm_crop, use_gray=False)
            src = apply_bgr_range(raw_bgr, bgr_bounds, as_gray=bool(use_gray))
        elif bin_params is not None:
            src = self._prepareSrc(norm_crop, use_gray=True)
        else:
            return self._prepareSrc(norm_crop, use_gray)
        if bin_params is not None:
            src = apply_binary_threshold(src, bin_params)
        return src

    def _prepareMatchTemplate(
        self,
        template_path: Any,
        *,
        use_gray: bool,
        bgr_bounds: tuple[np.ndarray, np.ndarray] | None,
        bin_params: tuple[float, float] | None,
        crop_template: Any,
        crop_fmt: Any,
    ) -> np.ndarray:
        """テンプレート画像（パスまたは ndarray）を読み込み、切り抜き・BGR 色抽出・二値化を適用する。"""
        need_color = bgr_bounds is not None or (not use_gray and bin_params is None)
        flags = cv2.IMREAD_COLOR if need_color else cv2.IMREAD_GRAYSCALE
        template = self._readImageOrArray(template_path, flags)
        norm_t_crop = normalize_crop(crop_template, crop_fmt)
        if norm_t_crop:
            template = self._cropOrRaise(template, norm_t_crop)
        if bgr_bounds is not None:
            template = apply_bgr_range(template, bgr_bounds, as_gray=bool(use_gray))
        if bin_params is not None:
            template = apply_binary_threshold(template, bin_params)
        return template

    def isContainTemplate(
        self,
        template_path,
        threshold=0.7,
        use_gray=True,
        show_value=False,
        show_position=True,
        show_only_true_rect=True,
        ms=2000,
        crop=None,
        mask_path=None,
        crop_fmt="",
        BGR_range=None,
        threshold_binary=None,
        crop_template=None,
        color=None,
        not_show_false=None,
        use_gpu=False,
        show_image=False,
    ):
        self._checkThreshold(threshold)
        norm_crop = normalize_crop(crop, crop_fmt)
        bgr_bounds = parse_bgr_range(BGR_range)
        bin_params = parse_binary_threshold(threshold_binary)
        hit_color, miss_color = resolve_rect_colors(color)
        only_true_rect = (
            bool(show_only_true_rect)
            if not_show_false is None
            else bool(not_show_false)
        )

        # use_gpu=True かつ GPU 対応条件を満たすときのみ CUDA 経路を使う。
        # CUDA 無効環境では CPU 経路へフォールバックしてスクリプトを落とさない。
        if (
            use_gpu
            and use_gray
            and mask_path is None
            and bgr_bounds is None
            and bin_params is None
            and not crop_template
        ):
            if self._ensure_cuda():
                return self.isContainTemplateGPU(
                    template_path,
                    threshold=threshold,
                    use_gray=True,
                    show_value=show_value,
                    not_show_false=only_true_rect,
                    show_position=show_position,
                    show_only_true_rect=only_true_rect,
                    ms=ms,
                    crop_fmt="",
                    crop=norm_crop,
                    color=(hit_color, miss_color),
                    show_image=show_image,
                )
            logger.warning(
                "use_gpu=True が指定されましたが CUDA を利用できないため CPU で照合します。"
            )

        src = self._prepareMatchSource(
            norm_crop,
            use_gray=bool(use_gray),
            bgr_bounds=bgr_bounds,
            bin_params=bin_params,
        )
        template = self._prepareMatchTemplate(
            template_path,
            use_gray=bool(use_gray),
            bgr_bounds=bgr_bounds,
            bin_params=bin_params,
            crop_template=crop_template,
            crop_fmt=crop_fmt,
        )

        # mask用画像読み込み（パスまたは ndarray）
        if mask_path is None:
            mask = None
            method = cv2.TM_CCOEFF_NORMED
        else:
            mask = self._readImageOrArray(mask_path, cv2.IMREAD_GRAYSCALE)
            norm_t_crop = normalize_crop(crop_template, crop_fmt)
            if norm_t_crop:
                mask = self._cropOrRaise(mask, norm_t_crop)
            method = cv2.TM_CCORR_NORMED

        self._checkTemplate(src, template, mask)
        w, h = template.shape[1], template.shape[0]

        if mask is None:
            res = cv2.matchTemplate(src, template, method)
        else:
            res = cv2.matchTemplate(src, template, method, mask=mask)
        # マスク併用の TM_CCORR_NORMED は分母0の領域で NaN を返しうる。
        # NaN が混じると minMaxLoc の結果が不定になるため潰しておく。
        res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)

        if show_value:
            print(f"{self._describeImageSource(template_path)} ZNCC value: {max_val}")

        if show_image:
            self._showDebugImage(src, title="isContainTemplate")

        # crop したときは切り出した中の座標なので、画面全体の座標へ戻す。
        # 足さないと矩形が crop の左上ぶん左上へずれて描かれる。
        dx = norm_crop[0] if len(norm_crop) == 4 else 0
        dy = norm_crop[1] if len(norm_crop) == 4 else 0
        top_left = (max_loc[0] + dx, max_loc[1] + dy)
        bottom_right = (top_left[0] + w + 1, top_left[1] + h + 1)
        tag = str(time.perf_counter()) + str(random.random())
        if max_val >= threshold:
            if self.gui is not None and show_position:
                # self.gui.delete("ImageRecRect")
                self.gui.ImgRect(
                    *top_left, *bottom_right, outline=hit_color, tag=tag, ms=ms
                )
            return True
        else:
            if self.gui is not None and show_position and not only_true_rect:
                # self.gui.delete("ImageRecRect")
                self.gui.ImgRect(
                    *top_left, *bottom_right, outline=miss_color, tag=tag, ms=ms
                )
            return False

    def isContainedImage(
        self,
        image_path,
        threshold=0.7,
        use_gray=True,
        show_value=False,
        show_position=True,
        show_only_true_rect=True,
        ms=2000,
        crop_fmt="",
        crop=None,
        mask_path=None,
        BGR_range=None,
        threshold_binary=None,
        crop_template=None,
        color=None,
        not_show_false=None,
        show_image=False,
    ) -> bool:
        """事前画像の中に現在のカメラ画像が含まれるかを判定する（ext 互換逆方向照合）.

        - ``image_path``: 検索対象となる事前画像（ファイルパスまたは ``np.ndarray``）。
          ``crop`` / ``crop_fmt`` はこちら（事前画像側）のトリミング範囲。
        - カメラ画像がテンプレート側となる。``crop_template`` / ``crop_fmt`` は
          カメラ画像側のトリミング範囲。
        - ``show_image=True`` で事前画像（検出枠つき）を別窓デバッグ表示する。
        """
        self._checkThreshold(threshold)
        norm_src_crop = normalize_crop(crop, crop_fmt)
        norm_tmpl_crop = normalize_crop(crop_template, crop_fmt)
        bgr_bounds = parse_bgr_range(BGR_range)
        bin_params = parse_binary_threshold(threshold_binary)
        hit_color, miss_color = resolve_rect_colors(color)
        only_true_rect = (
            bool(show_only_true_rect)
            if not_show_false is None
            else bool(not_show_false)
        )
        _ = ms  # シグネチャ互換のため受理

        # 検索対象（事前画像）の前処理
        src = self._prepareMatchTemplate(
            image_path,
            use_gray=bool(use_gray),
            bgr_bounds=bgr_bounds,
            bin_params=bin_params,
            crop_template=norm_src_crop,
            crop_fmt="",
        )
        # テンプレート（現在のカメラ画像）の前処理
        template = self._prepareMatchSource(
            norm_tmpl_crop,
            use_gray=bool(use_gray),
            bgr_bounds=bgr_bounds,
            bin_params=bin_params,
        )

        if mask_path is None:
            mask = None
            method = cv2.TM_CCOEFF_NORMED
        else:
            mask = self._readImageOrArray(mask_path, cv2.IMREAD_GRAYSCALE)
            if norm_tmpl_crop and (
                mask.shape[0] > template.shape[0] or mask.shape[1] > template.shape[1]
            ):
                mask = self._cropOrRaise(mask, norm_tmpl_crop)
            method = cv2.TM_CCORR_NORMED

        self._checkTemplate(src, template, mask)
        w, h = template.shape[1], template.shape[0]

        if mask is None:
            res = cv2.matchTemplate(src, template, method)
        else:
            res = cv2.matchTemplate(src, template, method, mask=mask)
        res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        matched = bool(max_val >= threshold)

        if show_value:
            print(f"{self._describeImageSource(image_path)} ZNCC value: {max_val}")

        if show_image:
            debug_img = self._toBgrCopy(src)
            if show_position and (matched or not only_true_rect):
                rect_bgr = self._bgrTupleFromColorName(
                    hit_color if matched else miss_color,
                    default=(255, 0, 0) if matched else (0, 0, 255),
                )
                cv2.rectangle(
                    debug_img,
                    (int(max_loc[0]), int(max_loc[1])),
                    (int(max_loc[0] + w), int(max_loc[1] + h)),
                    rect_bgr,
                    2,
                )
            self._showDebugImage(debug_img, title="isContainedImage")

        return matched

    # 現在のスクリーンショットと指定した複数の画像のテンプレートマッチングを行います
    # 相関値が最も大きい値となった画像のインデックス、各画像のテンプレートマッチングの閾値、閾値判定結果を返します。
    # 色の違いを考慮しないのであればパフォーマンスの点からuse_grayをTrueにしてグレースケール画像を使うことを推奨します
    def isContainTemplate_max(
        self,
        template_path_list,
        threshold=0.7,
        use_gray=True,
        show_value=False,
        show_position=True,
        show_only_true_rect=True,
        ms=2000,
        crop=None,
        break_on_hit=False,
        crop_fmt="",
        mask_path=None,
        BGR_range=None,
        threshold_binary=None,
        crop_template=None,
        color=None,
        not_show_false=None,
        show_image=False,
    ):
        """複数テンプレートのうち相関が最大のものを返す。

        break_on_hit=True にすると、閾値を超えたものを見つけた時点で
        残りを評価せずに返す。「どれか1つに一致したか」を見たいだけの
        用途では全件回す必要がないため。戻り値の互換のため既定は False
        （既定のままなら従来どおり全件を評価し、最大値を返す）。
        打ち切った場合、未評価のテンプレートの相関値は 0.0 で埋める。
        """
        if not template_path_list:
            raise ValueError("template_path_list が空です。")
        self._checkThreshold(threshold)
        norm_crop = normalize_crop(crop, crop_fmt)
        bgr_bounds = parse_bgr_range(BGR_range)
        bin_params = parse_binary_threshold(threshold_binary)
        hit_color, miss_color = resolve_rect_colors(color)
        only_true_rect = (
            bool(show_only_true_rect)
            if not_show_false is None
            else bool(not_show_false)
        )

        # mask_path は単一（パスまたは ndarray）またはリスト/タプル指定に対応
        mask_paths: list[Any]
        if mask_path is None:
            mask_paths = [None] * len(template_path_list)
        elif isinstance(mask_path, np.ndarray):
            mask_paths = [mask_path] * len(template_path_list)
        elif isinstance(mask_path, (str, os.PathLike)):
            mask_paths = [os.fspath(mask_path)] * len(template_path_list)
        elif isinstance(mask_path, Sequence):
            if len(mask_path) != len(template_path_list):
                raise ValueError(
                    "mask_path の件数が template_path_list と一致しません"
                    f"（{len(mask_path)} != {len(template_path_list)}）。"
                )
            mask_paths = [
                m if (m is None or isinstance(m, np.ndarray)) else os.fspath(m)
                for m in mask_path
            ]
        else:
            raise ValueError(
                f"mask_path は文字列・ndarray またはシーケンスで指定してください: {mask_path!r}"
            )

        src = self._prepareMatchSource(
            norm_crop,
            use_gray=bool(use_gray),
            bgr_bounds=bgr_bounds,
            bin_params=bin_params,
        )
        if show_image:
            self._showDebugImage(src, title="isContainTemplate_max")
        # crop したときは切り出した中の座標になるので、矩形を描く前に
        # 画面全体の座標へ戻す。足さないと crop の左上ぶんずれる。
        dx = norm_crop[0] if len(norm_crop) == 4 else 0
        dy = norm_crop[1] if len(norm_crop) == 4 else 0

        max_val_list = []
        judge_threshold_list = []
        for template_path, current_mask_path in zip(
            template_path_list, mask_paths, strict=True
        ):
            template = self._prepareMatchTemplate(
                template_path,
                use_gray=bool(use_gray),
                bgr_bounds=bgr_bounds,
                bin_params=bin_params,
                crop_template=crop_template,
                crop_fmt=crop_fmt,
            )
            if current_mask_path is None:
                mask = None
                method = cv2.TM_CCOEFF_NORMED
            else:
                mask = self._readImageOrArray(current_mask_path, cv2.IMREAD_GRAYSCALE)
                norm_t_crop = normalize_crop(crop_template, crop_fmt)
                if norm_t_crop:
                    mask = self._cropOrRaise(mask, norm_t_crop)
                method = cv2.TM_CCORR_NORMED

            self._checkTemplate(src, template, mask)
            w, h = template.shape[1], template.shape[0]

            if mask is None:
                res = cv2.matchTemplate(src, template, method)
            else:
                res = cv2.matchTemplate(src, template, method, mask=mask)
            # 他の照合と同じく NaN を潰す。TM_CCOEFF_NORMED は分母に
            # 「テンプレートの平均からの偏差の二乗和」を持つため、真っ白・
            # 真っ黒など定数のテンプレートでは分母が 0 になり NaN が出る。
            # minMaxLoc の結果が不定になるうえ、np.argmax は NaN を最大と
            # 見なすので、1枚でも定数テンプレートが混ざるとそれが常に
            # 勝者になり、他がどれだけ一致していても無視される。
            res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)

            if show_value:
                print(
                    f"{self._describeImageSource(template_path)} ZNCC value: {max_val}"
                )

            top_left = (max_loc[0] + dx, max_loc[1] + dy)
            bottom_right = (top_left[0] + w + 1, top_left[1] + h + 1)
            tag = str(time.perf_counter()) + str(random.random())
            max_val_list.append(max_val)
            judge_threshold_list.append(max_val >= threshold)

            if max_val >= threshold:
                if self.gui is not None and show_position:
                    # self.gui.delete("ImageRecRect")
                    self.gui.ImgRect(
                        *top_left, *bottom_right, outline=hit_color, tag=tag, ms=ms
                    )
            else:
                if self.gui is not None and show_position and not only_true_rect:
                    # self.gui.delete("ImageRecRect")
                    self.gui.ImgRect(
                        *top_left, *bottom_right, outline=miss_color, tag=tag, ms=ms
                    )

            if break_on_hit and judge_threshold_list[-1]:
                # 一致が1つ見つかれば十分な用途では、残りを評価しない。
                # 戻り値の形を保つため、未評価分は 0.0 / False で埋める。
                rest = len(template_path_list) - len(max_val_list)
                max_val_list.extend([0.0] * rest)
                judge_threshold_list.extend([False] * rest)
                break

        return np.argmax(max_val_list), max_val_list, judge_threshold_list

    def isContainTemplateGPU(
        self,
        template_path,
        threshold=0.7,
        use_gray=True,
        show_value=False,
        not_show_false=True,
        show_position=True,
        show_only_true_rect=True,
        ms=2000,
        crop_fmt="",
        crop=None,
        color=None,
        show_image=False,
    ):
        """CUDA を使ったテンプレートマッチング（グレースケール専用）。

        マッチャを CV_8UC1 で作るため、カラー(3ch)の GpuMat を渡すと
        アサーション失敗になる。CUDA の TM_CCOEFF_NORMED は多チャンネル
        非対応で、dtype を変えるだけでは解決しない手法側の制約のため、
        use_gray=False はここで断る。黙って誤った結果を返すより、
        「この関数では出来ない」と言い切って CPU 版へ誘導する。
        """
        self._checkThreshold(threshold)
        if not use_gray:
            raise ValueError(
                "isContainTemplateGPU はグレースケールのみ対応です。"
                "カラーで照合する場合は isContainTemplate() を"
                "使ってください。"
            )
        norm_crop = normalize_crop(crop, crop_fmt)
        hit_color, miss_color = resolve_rect_colors(color)
        only_true_rect = bool(show_only_true_rect) and bool(not_show_false)

        if not self._ensure_cuda():
            raise RuntimeError(
                "CUDA 対応の OpenCV が見つかりません。"
                "isContainTemplate() を使ってください。"
            )

        src = self._prepareSrc(norm_crop, use_gray)
        if show_image:
            self._showDebugImage(src, title="isContainTemplateGPU")

        self.gsrc.upload(src)

        # CPU 版と同じ入力検証を通す。GPU 側だけ検証が無いと、
        # テンプレートが照合範囲より大きい場合に cv2 のアサーション
        # メッセージだけが出て、原因が crop なのか画像なのか分からない。
        # 検証には CPU 上のテンプレートが要るので、キャッシュと同じ
        # 読み方でもう一度読む（lru_cache が効くので実費は無い）。
        template = self._readImageOrArray(
            template_path,
            cv2.IMREAD_GRAYSCALE if use_gray else cv2.IMREAD_COLOR,
        )
        self._checkTemplate(src, template)
        w, h = template.shape[1], template.shape[0]
        gtmpl = self._cudaTemplate(template_path, use_gray)

        method = cv2.TM_CCOEFF_NORMED
        matcher = self._cudaMatcher(cv2.CV_8UC1, method)
        gresult = matcher.match(self.gsrc, gtmpl)
        resultg = gresult.download()
        # CPU 版と同じく NaN を潰す。定数テンプレート（真っ白・真っ黒）
        # では TM_CCOEFF_NORMED の分母が 0 になり NaN が出るため。
        resultg = np.nan_to_num(resultg, nan=0.0, posinf=0.0, neginf=0.0)
        _, max_val, _, max_loc = cv2.minMaxLoc(resultg)

        if show_value:
            print(f"{self._describeImageSource(template_path)} ZNCC value: {max_val}")

        dx = norm_crop[0] if len(norm_crop) == 4 else 0
        dy = norm_crop[1] if len(norm_crop) == 4 else 0
        top_left = (max_loc[0] + dx, max_loc[1] + dy)
        bottom_right = (top_left[0] + w + 1, top_left[1] + h + 1)
        tag = str(time.perf_counter()) + str(random.random())
        if max_val >= threshold:
            if self.gui is not None and show_position:
                self.gui.ImgRect(
                    *top_left, *bottom_right, outline=hit_color, tag=tag, ms=ms
                )
            return True
        if self.gui is not None and show_position and not only_true_rect:
            self.gui.ImgRect(
                *top_left, *bottom_right, outline=miss_color, tag=tag, ms=ms
            )
        return False

    # Get interframe difference binarized image
    # フレーム間差分により2値化された画像を取得
    def _matchOnce(
        self,
        template_path,
        threshold=0.7,
        use_gray=True,
        crop=None,
        mask_path=None,
        show_value=False,
    ):
        """1回だけ照合し、(判定, 相関値, 中心座標) をまとめて返す。

        readFrame → crop → 色変換 → matchTemplate までの手順は
        isContainTemplate と同じ。同じ前処理が方々へ散らばると、crop と
        色変換の順序を入れ替えたときのような修正が、その全部に要る。
        ここへ寄せて、公開メソッドはこれを呼ぶだけにする。

        中心座標は crop の左上を足して画面全体の座標へ直して返す。
        切り出した中の座標のまま返すと、呼び出し側が毎回 crop[0] を
        足すことになり、足し忘れがいつか必ず起きる。

        同じ seq では照合結果を使い回す。wait 系は interval ごとに
        _matchOnce を呼ぶが、frame が変わらなければ何度 match しても
        同じ答えになる。鍵は (seq, crop, use_gray, template mtime) とし、
        clear() で seq が進むため旧世代を使い回すことはない。
        """
        self._checkThreshold(threshold)
        crop = crop or []
        src = self._prepareSrc(crop, use_gray)
        seq = getattr(self, "_cached_seq", None)

        is_array_input = isinstance(template_path, np.ndarray) or isinstance(
            mask_path, np.ndarray
        )
        match_key = None
        cache: dict[Any, Any] | None = None
        if seq is not None and not is_array_input:
            tmpl_mtime = self._templateMtime(template_path)
            mask_mtime = self._templateMtime(mask_path) if mask_path else 0
            match_key = (
                seq,
                self._cropKey(crop),
                bool(use_gray),
                self._templateReadArg(template_path),
                self._templateReadArg(mask_path) if mask_path else "",
                float(tmpl_mtime or 0),
                float(mask_mtime or 0),
            )
            cache = getattr(self, "_match_cache", None)
            if cache is None:
                cache = {}
                self._match_cache = cache
            with self._vision_cache_lock:
                hit_cached = cache.get(match_key)
            if hit_cached is not None:
                max_val, max_loc, w, h = hit_cached
                dx = crop[0] if len(crop) == 4 else 0
                dy = crop[1] if len(crop) == 4 else 0
                center = (int(max_loc[0] + dx + w / 2), int(max_loc[1] + dy + h / 2))
                return bool(max_val >= threshold), float(max_val), center

        template = self._readImageOrArray(
            template_path,
            cv2.IMREAD_GRAYSCALE if use_gray else cv2.IMREAD_COLOR,
        )
        if mask_path is None:
            mask = None
            method = cv2.TM_CCOEFF_NORMED
        else:
            mask = self._readImageOrArray(mask_path, cv2.IMREAD_GRAYSCALE)
            method = cv2.TM_CCORR_NORMED

        self._checkTemplate(src, template, mask)
        h, w = template.shape[0], template.shape[1]
        if mask is None:
            res = cv2.matchTemplate(src, template, method)
        else:
            res = cv2.matchTemplate(src, template, method, mask=mask)
        res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)

        if show_value:
            print(f"{self._describeImageSource(template_path)} ZNCC value: {max_val}")

        if match_key is not None and cache is not None:
            try:
                with self._vision_cache_lock:
                    cache[match_key] = (
                        float(max_val),
                        (int(max_loc[0]), int(max_loc[1])),
                        int(w),
                        int(h),
                    )
            except Exception:
                pass

        dx = crop[0] if len(crop) == 4 else 0
        dy = crop[1] if len(crop) == 4 else 0
        center = (int(max_loc[0] + dx + w / 2), int(max_loc[1] + dy + h / 2))
        return bool(max_val >= threshold), float(max_val), center

    def _reportWaitProgress(self, payload: dict[str, Any] | None) -> None:
        """待機ループの進捗（残り秒数・現在一致度・目標値）を外部へ通知する（Blockly 試し実行等）。"""
        cb = getattr(self, "_pokecon_wait_progress", None)
        if not callable(cb):
            return
        try:
            cb(payload)
        except Exception:
            pass

    @staticmethod
    def _waitLabel(template_path: Any) -> str:
        if isinstance(template_path, str):
            return os.path.basename(template_path.replace("\\", "/")) or template_path
        return "画像"

    def waitTemplate(
        self,
        template_path,
        timeout=10.0,
        interval=0.2,
        threshold=0.7,
        use_gray=True,
        crop=None,
        mask_path=None,
        show_value=False,
    ) -> bool:
        """現れるまで待つ。見つかれば True、時間切れなら False。

        while not self.isContainTemplate(...): self.wait(0.5) と自前で
        書く形との違いは3つ。①必ず打ち切るので、想定外の画面へ入っても
        永久に回り続けない ②wait 経由なので停止要求で即座に抜ける
        ③時間切れを例外ではなく False で返すので、見つからなかった
        ときの分岐を呼び出し側で普通に書ける。
        """
        expired = self._deadline(timeout)
        t0 = time.monotonic()
        total_t = max(0.0, float(timeout or 0.0))
        label = self._waitLabel(template_path)
        try:
            while True:
                hit, score, _ = self._matchOnce(
                    template_path, threshold, use_gray, crop, mask_path, show_value
                )
                rem = (
                    max(0.0, total_t - (time.monotonic() - t0)) if total_t > 0 else 0.0
                )
                self._reportWaitProgress(
                    {
                        "label": label,
                        "mode": "appear",
                        "score": round(float(score), 4),
                        "threshold": float(threshold),
                        "remaining": round(rem, 2),
                        "timeout": round(total_t, 2),
                    }
                )
                if hit:
                    return True
                if expired():
                    logger.debug(f"waitTemplate timeout: {template_path}")
                    return False
                self.wait(interval)
        finally:
            self._reportWaitProgress(None)

    def waitTemplateGone(
        self,
        template_path,
        timeout=10.0,
        interval=0.2,
        threshold=0.7,
        use_gray=True,
        crop=None,
        mask_path=None,
    ) -> bool:
        """消えるまで待つ。消えれば True、時間切れなら False。

        ロード中の表示やメッセージ枠が抜けきるのを待つ用途。出現待ちと
        対で用意しておかないと、消える側の while だけが各コマンドへ
        残ることになる。
        """
        expired = self._deadline(timeout)
        t0 = time.monotonic()
        total_t = max(0.0, float(timeout or 0.0))
        label = self._waitLabel(template_path)
        try:
            while True:
                hit, score, _ = self._matchOnce(
                    template_path, threshold, use_gray, crop, mask_path
                )
                rem = (
                    max(0.0, total_t - (time.monotonic() - t0)) if total_t > 0 else 0.0
                )
                self._reportWaitProgress(
                    {
                        "label": label,
                        "mode": "gone",
                        "score": round(float(score), 4),
                        "threshold": float(threshold),
                        "remaining": round(rem, 2),
                        "timeout": round(total_t, 2),
                    }
                )
                if not hit:
                    return True
                if expired():
                    logger.debug(f"waitTemplateGone timeout: {template_path}")
                    return False
                self.wait(interval)
        finally:
            self._reportWaitProgress(None)

    def press_until(
        self,
        template_path,
        buttons: Any,
        timeout=10.0,
        interval=0.2,
        threshold=0.7,
        use_gray=True,
        crop=None,
        duration=0.1,
    ) -> bool:
        """出るまで押す。出たら True、時間切れなら False。

        A連打で戦闘開始を待つような定番形。waitTemplate と press を
        組み合わせたものを1つにし、打ち切りと停止対応をこぼさない。
        """
        expired = self._deadline(timeout)
        t0 = time.monotonic()
        total_t = max(0.0, float(timeout or 0.0))
        label = self._waitLabel(template_path)
        try:
            while True:
                hit, score, _ = self._matchOnce(
                    template_path, threshold, use_gray, crop
                )
                rem = (
                    max(0.0, total_t - (time.monotonic() - t0)) if total_t > 0 else 0.0
                )
                self._reportWaitProgress(
                    {
                        "label": label,
                        "mode": "press_until",
                        "score": round(float(score), 4),
                        "threshold": float(threshold),
                        "remaining": round(rem, 2),
                        "timeout": round(total_t, 2),
                    }
                )
                if hit:
                    return True
                if expired():
                    logger.debug(f"press_until timeout: {template_path}")
                    return False
                self.press(buttons, duration, interval)
        finally:
            self._reportWaitProgress(None)

    def press_until_gone(
        self,
        template_path,
        buttons: Any,
        timeout=10.0,
        interval=0.2,
        threshold=0.7,
        use_gray=True,
        crop=None,
        duration=0.1,
    ) -> bool:
        """消えるまで押す。消えたら True、時間切れなら False。

        press_until の逆。会話送りでメッセージ枠が抜けるのを待つ用途。
        """
        expired = self._deadline(timeout)
        t0 = time.monotonic()
        total_t = max(0.0, float(timeout or 0.0))
        label = self._waitLabel(template_path)
        try:
            while True:
                hit, score, _ = self._matchOnce(
                    template_path, threshold, use_gray, crop
                )
                rem = (
                    max(0.0, total_t - (time.monotonic() - t0)) if total_t > 0 else 0.0
                )
                self._reportWaitProgress(
                    {
                        "label": label,
                        "mode": "press_until_gone",
                        "score": round(float(score), 4),
                        "threshold": float(threshold),
                        "remaining": round(rem, 2),
                        "timeout": round(total_t, 2),
                    }
                )
                if not hit:
                    return True
                if expired():
                    logger.debug(f"press_until_gone timeout: {template_path}")
                    return False
                self.press(buttons, duration, interval)
        finally:
            self._reportWaitProgress(None)

    def getTemplatePosition(
        self,
        template_path,
        threshold=0.7,
        use_gray=True,
        crop=None,
        mask_path=None,
        show_value=False,
    ) -> tuple[int, int] | None:
        """一致位置の中心 (x, y) を画面全体の座標で返す。無ければ None。

        isContainTemplate も内部では max_loc を出しているが、GUI へ矩形を
        描くためだけに使って捨てている。戻り値の互換を壊さずに位置を
        取れるよう、別名のメソッドとして分ける。
        """
        hit, _, center = self._matchOnce(
            template_path, threshold, use_gray, crop, mask_path, show_value
        )
        return center if hit else None

    def preloadTemplates(
        self, template_paths: list[str], use_gray: bool = True
    ) -> list[str]:
        """先読みして、読めなかったパスの一覧を返す。

        _imread_or_raise が FileNotFoundError を投げるのは判定の瞬間なので、
        数時間走ったあとの分岐で初めてパスの打ち間違いが分かる。開始直後に
        読んでおけば、落ちるものは1秒で落ちる。lru_cache が効くため、
        そのまま暖機にもなる。
        """
        flags = cv2.IMREAD_GRAYSCALE if use_gray else cv2.IMREAD_COLOR
        missing = []
        for template_path in template_paths:
            try:
                _imread_or_raise(self._templateReadArg(template_path), flags)
            except FileNotFoundError:
                missing.append(template_path)
        if missing:
            logger.warning(f"読み込めないテンプレート: {missing}")
        return missing

    def saveCapture(
        self,
        filename: str | os.PathLike[str] | None = None,
        crop_fmt: Any = "",
        crop: Any = None,
        mode: bool = True,
    ) -> bool:
        """現在のカメラ画面（任意で切り抜き）を Captures フォルダへ保存する（ext 互換）.

        - ``filename=None`` / 空文字: 日時ベース ``YYYY-MM-DD_HH-MM-SS.png`` で保存。
        - ``filename`` 指定時: 拡張子が無ければ ``.png`` を補完。
          ``mode=True``（既定）は指定名そのまま、``mode=False`` は末尾に日時を付与して
          上書きを避ける。
        - 相対パスは ``Captures/`` 基準、絶対パスはそのまま使う（非 ASCII パス対応）。
        """
        norm_crop = normalize_crop(crop, crop_fmt)
        frame = self._cropOrRaise(self._readFrameOrRaise(), norm_crop)

        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        raw_name = "" if filename is None else str(os.fspath(filename)).strip()
        if not raw_name:
            target_name = f"{stamp}.png"
        else:
            stem, ext = path.splitext(raw_name)
            ext = ext or ".png"
            target_name = f"{stem}{ext}" if mode else f"{stem}_{stamp}{ext}"

        filespec = self.get_filespec(target_name, mode="c")
        parent = path.dirname(filespec)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if not imwrite(filespec, frame):
            logger.warning(f"キャプチャを保存できませんでした: {filespec}")
            return False
        logger.info(f"Capture succeeded: {filespec}")
        return True

    # -- 記録・複数検出・色 -------------------------------------------------

    def saveFrame(self, name: str = "frame", crop=None, folder: str = "") -> str:
        """いまの画面を日時つきで保存し、保存先のパスを返す。

        show_value=True は print するだけなので、放置運用ではログが
        流れて消える。閾値を割ったときの画面が残っていれば、実機を
        止めずに机上で閾値を詰められる。

        名前には日時をミリ秒まで入れる。同じ判定が連続で外れたとき、
        秒までだと後の1枚が前の1枚を上書きしてしまう。
        """
        crop = crop or []
        frame = self._cropOrRaise(self._readFrameOrRaise(), crop)

        # 保存先は BASE_DIR 基準にする（cwd 依存にしない）。Utility.ospath は
        # 区切りを直すだけなので、相対はここで BASE_DIR と結ぶ。
        target_dir = folder or path.join(_resolve_base_dir(), "Debug")
        if not path.isabs(target_dir):
            target_dir = path.join(_resolve_base_dir(), target_dir)
        os.makedirs(target_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        stamp += f"_{int((time.time() % 1) * 1000):03d}"
        safe = re.sub(r"[^0-9A-Za-z_.-]", "_", str(name))
        filespec = path.join(target_dir, f"{stamp}_{safe}.png")

        # 日本語を含む道でも書けるよう、Camera 側の imwrite を使い回す。
        # cv2.imwrite は非 ASCII の道で静かに False を返す。
        if not imwrite(filespec, frame):
            logger.warning(f"画面を保存できませんでした: {filespec}")
            return ""
        return filespec

    def isContainTemplateDump(
        self,
        template_path,
        threshold=0.7,
        use_gray=True,
        crop=None,
        mask_path=None,
        folder: str = "Debug",
    ) -> bool:
        """判定し、外れたときだけ相関値つきで画面を保存する。

        isContainTemplate と戻り値も使い方も同じ。外れた回の画面が残る
        ので、閾値が渋いのか画面そのものが違うのかを後から切り分け
        られる。当たった回まで保存すると1周で数百枚になり使えない。
        """
        hit, val, _ = self._matchOnce(
            template_path, threshold, use_gray, crop, mask_path
        )
        if not hit:
            stem = path.splitext(path.basename(str(template_path)))[0]
            saved = self.saveFrame(f"{stem}_{val:.3f}", crop, folder)
            logger.debug(f"NG {template_path} val={val:.3f} -> {saved}")
        return hit

    def findAllTemplates(
        self,
        template_path,
        threshold=0.7,
        use_gray=True,
        crop=None,
        max_count: int = 20,
        show_value=False,
    ) -> list[tuple[int, int]]:
        """閾値を超えた箇所すべての中心座標を、相関の高い順に返す。

        minMaxLoc は最大の1件しか返さないため、「並んでいる数」を数える
        用途には使えない。ここでは閾値を超えた点を全部拾う。

        ただし素直に拾うと、1つの対象に対して隣接する画素が数十件
        ヒットする。個数を数えるのが目的なら、これを間引かなければ
        答えが桁で狂う。テンプレートの幅・高さの半分より近い点は同じ
        対象とみなし、相関の高いほうだけを残す。
        """
        self._checkThreshold(threshold)
        try:
            max_count_value = int(max_count)
        except (TypeError, ValueError):
            raise ValueError(f"max_count は 1 以上の整数です: {max_count!r}") from None
        if max_count_value < 1:
            raise ValueError(f"max_count は 1 以上の整数です: {max_count!r}")
        crop = crop or []
        src = self._prepareSrc(crop, use_gray)

        template = self._readTemplateWithRecovery(
            template_path,
            cv2.IMREAD_GRAYSCALE if use_gray else cv2.IMREAD_COLOR,
        )
        self._checkTemplate(src, template)
        h, w = template.shape[0], template.shape[1]
        res = cv2.matchTemplate(src, template, cv2.TM_CCOEFF_NORMED)
        res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)

        ys, xs = np.where(res >= threshold)
        if len(xs) == 0:
            return []

        order = np.argsort(res[ys, xs])[::-1]  # 相関の高い順に見る
        dx = crop[0] if len(crop) == 4 else 0
        dy = crop[1] if len(crop) == 4 else 0
        near_x, near_y = max(1, w // 2), max(1, h // 2)

        found: list[tuple[int, int]] = []
        for i in order:
            x, y = int(xs[i]), int(ys[i])
            if any(abs(x - px) < near_x and abs(y - py) < near_y for px, py in found):
                continue
            found.append((x, y))
            if len(found) >= max_count:
                break

        if show_value:
            print(f"{template_path} hits: {len(found)}")
        return [(x + dx + w // 2, y + dy + h // 2) for x, y in found]

    def countTemplate(
        self,
        template_path,
        threshold=0.7,
        use_gray=True,
        crop=None,
        max_count: int = 20,
    ) -> int:
        """閾値を超えた箇所の個数を返す（findAllTemplates の件数）。"""
        return len(
            self.findAllTemplates(template_path, threshold, use_gray, crop, max_count)
        )

    def wait_count(
        self,
        template_path,
        count: int,
        timeout=10.0,
        interval=0.2,
        threshold=0.7,
        use_gray=True,
        crop=None,
    ) -> bool:
        """N個以上見つかるまで待つ。満たせば True、時間切れなら False。

        max_count は要求数以上に広げておく。既定20のまま N>20 を
        待つと永久に満たさない。
        """
        need = max(int(count), 1)
        expired = self._deadline(timeout)
        while True:
            if (
                self.countTemplate(template_path, threshold, use_gray, crop, need)
                >= need
            ):
                return True
            if expired():
                logger.debug(f"wait_count timeout: {template_path}")
                return False
            self.wait(interval)
