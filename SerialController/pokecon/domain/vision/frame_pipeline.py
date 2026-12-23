"""Frame acquisition, crop/validation, recovery, CUDA & source cache pipeline."""

from __future__ import annotations

import os
import sys
import time
import traceback
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar

import cv2
import numpy as np
from loguru import logger
from pokecon.domain.Camera import BASE_DIR, imread
from pokecon.domain.recovery import (
    CameraUnavailableError,
    RecoveryAdvice,
    TemplateImageError,
    retry_with_recovery,
)
from pokecon.domain.vision.crop import normalize_crop
from pokecon.domain.vision.template_cache import (
    _get_template_filespec,
    _imread_or_raise,
    _resolve_template_path,
    clear_template_cache,
)

if TYPE_CHECKING:
    from pokecon.domain.gemini_decision import GeminiDecisionClient

_T = TypeVar("_T")


class VisionFramePipelineMixin:
    """Camera frame capture, validation, recovery, and src/template caching."""

    if TYPE_CHECKING:
        wait: Callable[[float], None]
        _deadline: Callable[[float], Callable[[], bool]]
        _runElapsed: Callable[[], float]

    def _initVision(self, cam: Any, gui: Any = None) -> None:
        """画像認識に使う状態を用意する。継承側の __init__ から呼ぶ。

        cv2.cuda_GpuMat() は CUDA 無効ビルドでは AttributeError になる。
          ここで無条件に生成すると、GPU を使わない全コマンドまで起動不能に
          なるため、実際に GPU 版を呼んだときだけ確保する。
        """
        import threading as _threading

        self.camera: Any = cam
        self.gui: Any = gui
        self.gsrc: Any = None
        self.gtmpl: Any = None
        self.gresult: Any = None
        # GPU 版のキャッシュ。matcher は (dtype, method)、テンプレートは
        # (path, use_gray) をキーにする
        self._cuda_matchers: dict[tuple[int, int], Any] = {}
        self._cuda_templates: dict[tuple[str, bool], Any] = {}
        # 額縁キャッシュ用。seq が同じ間は cvt+match を繰り返さない。
        # clear() で seq が進むため、旧世代を使い回すことはない。
        self._tls = _threading.local()
        # 共有 cache の錠。_src_cache/_match_cache は複数スレッドから当たる
        # ため、dict の読み書き・seq の世代切り替えはこの錠の中で行う。
        # 借用契約: 非 retain の命中は cache 本体の別名（読み取り専用の借用、
        # read-only borrow）であり、書き換えると以降の判定に影響する。
        # 保持が必要なら retain=True で copy を受けること。性能のため非
        # retain は copy しない（現状の振る舞いを保つ）。
        self._vision_cache_lock = _threading.Lock()
        self._src_cache: dict[tuple[Any, ...], Any] = {}
        self._match_cache: dict[tuple[Any, ...], Any] = {}
        self._cached_seq: int | None = None
        self._template_dir: str | None = None
        self.template_path_name: str = _resolve_template_path()
        self._gemini_decision_client: GeminiDecisionClient | None = None

    def _ensure_cuda(self) -> bool:
        """CUDA が使えるかを判定し、使えれば GpuMat を用意する。"""
        if self.gsrc is not None:
            return True
        if not hasattr(cv2, "cuda_GpuMat") or not hasattr(cv2, "cuda"):
            return False
        try:
            if cv2.cuda.getCudaEnabledDeviceCount() < 1:
                return False
            self.gsrc = cv2.cuda_GpuMat()
            self.gtmpl = cv2.cuda_GpuMat()
            self.gresult = cv2.cuda_GpuMat()
        except Exception:
            logger.warning(f"CUDA is unavailable: {traceback.format_exc(limit=1)}")
            return False
        return True

    def _cudaMatcher(self, dtype: int, method: int) -> Any:
        """テンプレートマッチャを (dtype, method) 単位でキャッシュする。

        呼び出しのたびに createTemplateMatching すると、GPU 版の利点
        （生成と転送の削減）を自分で打ち消すことになる。
        """
        key = (dtype, method)
        matcher = self._cuda_matchers.get(key)
        if matcher is None:
            # CUDA 系は実行時にだけ存在する（スタブに無い）。
            matcher = cv2.cuda.createTemplateMatching(dtype, method)  # type: ignore[attr-defined]
            self._cuda_matchers[key] = matcher
        return matcher

    def _cudaTemplate(self, template_path: Any, use_gray: bool) -> Any:
        """テンプレートを GpuMat にしてキャッシュする（転送を1度だけにする）。"""
        if isinstance(template_path, np.ndarray):
            template = self._readImageOrArray(
                template_path,
                cv2.IMREAD_GRAYSCALE if use_gray else cv2.IMREAD_COLOR,
            )
            gtmpl = cv2.cuda_GpuMat()  # type: ignore[attr-defined]
            gtmpl.upload(template)
            return gtmpl
        resolved = self._templateReadArg(template_path)
        key = (resolved, bool(use_gray))
        gtmpl = self._cuda_templates.get(key)
        if gtmpl is None:
            template = self._readTemplateWithRecovery(
                template_path,
                cv2.IMREAD_GRAYSCALE if use_gray else cv2.IMREAD_COLOR,
            )
            gtmpl = cv2.cuda_GpuMat()  # type: ignore[attr-defined]
            gtmpl.upload(template)
            self._cuda_templates[key] = gtmpl
        return gtmpl

    def clearCudaCache(self) -> None:
        """GPU 側のキャッシュを捨てる。

        単独で呼ばないこと。CPU 側（clear_template_cache）と
        別管理のため、片方だけ捨てると両者で違う画像を使う。
        差し替え時は clearTemplateCaches() を使う。
        """
        self._cuda_matchers.clear()
        self._cuda_templates.clear()

    def clearTemplateCaches(self) -> None:
        """テンプレートのキャッシュを CPU・GPU まとめて捨てる。

        実行中に画像を差し替えたときは必ずこちらを呼ぶ。片方だけ
        捨てると、CPU 版は新しい画像・GPU 版は古い画像で判定し、
        「差し替えたのに直らない」形でしか症状が出ない。
        """
        clear_template_cache()
        self.clearCudaCache()
        # 照合結果の cache も捨てる。template mtime を鍵に含めてはいるが、
        # 差し替え直後の stat 競合で古 mtime が当たる余地を残さない。
        # 判定スレッドと競合するため錠の中で捨てる。
        with self._vision_cache_lock:
            for name in ("_src_cache", "_match_cache"):
                cache = getattr(self, name, None)
                if isinstance(cache, dict):
                    cache.clear()
            self._cached_seq = None

    # -- 回復（人が直してから同じ操作をやり直す） ---------------------------

    def _recoverySleep(self, seconds: float) -> None:
        """再試行の間隔を待つ。wait があれば停止・一時停止を見る。"""
        wait = getattr(self, "wait", None)
        if callable(wait):
            wait(seconds)
        else:
            time.sleep(seconds)

    def _askRecoveryMidOperation(
        self, exc: BaseException, advice: RecoveryAdvice
    ) -> bool | None:
        """操作の途中で人に尋ねる。ask_recovery が無ければ None（尋ねない）。"""
        ask = getattr(self, "ask_recovery", None)
        if not callable(ask):
            return None
        pause = getattr(self, "pause", None)
        resume = getattr(self, "resume", None)
        is_paused = getattr(self, "isPaused", None)
        paused_here = False
        # 押しっぱなしのまま人へ渡さない。既に利用者が止めている場合は
        # その状態を respect する（勝手に再開しない）。
        if callable(pause) and callable(is_paused):
            try:
                if not bool(is_paused()):
                    pause()
                    paused_here = True
            except Exception:
                logger.debug(
                    "回復ダイアログの前に一時停止できませんでした", exc_info=True
                )
        try:
            decision = ask(advice)
            # None は「尋ねられない」。False に潰すと、GUI の無い環境で
            # 元の例外ではなく「中止」扱いになって診断情報が消える。
            return None if decision is None else bool(decision)
        finally:
            if paused_here and callable(resume):
                try:
                    resume()
                except Exception:
                    logger.debug(
                        "回復ダイアログの後に再開できませんでした", exc_info=True
                    )

    def _resolveBaseDir(self) -> str:
        facade = sys.modules.get("pokecon.domain.CommandVision")
        if facade is not None and hasattr(facade, "BASE_DIR"):
            return str(facade.BASE_DIR)
        return BASE_DIR

    def _resolveCaptureDir(self) -> str:
        return os.path.normpath(os.path.join(self._resolveBaseDir(), "Captures"))

    def _resolveTemplatePath(self, template_path: str | os.PathLike[str]) -> str:
        """テンプレートパスを実パスへ解決する（setTemplateDir を反映）。"""
        raw = os.fspath(template_path)
        if os.path.isabs(raw):
            return os.path.normpath(raw)
        custom_dir = getattr(self, "_template_dir", None)
        if custom_dir:
            return os.path.normpath(os.path.join(custom_dir, raw))
        return _get_template_filespec(raw)

    def _templateReadArg(self, template_path: str | os.PathLike[str]) -> str:
        """_imread_or_raise へ渡すパス引数。setTemplateDir 設定時のみ絶対パス化する。"""
        raw = os.fspath(template_path)
        if getattr(self, "_template_dir", None):
            return self._resolveTemplatePath(raw)
        return raw

    def setTemplateDir(self, path: str | os.PathLike[str] | None) -> str:
        """テンプレート探索ディレクトリをインスタンス単位で切り替える（ext 互換）.

        - ``None`` または空文字を渡すと既定の ``Template/`` へ戻す。
        - 相対パスは既定の ``Template/`` を基準に解決し、絶対パスはそのまま使う。
        """
        if path is None or str(os.fspath(path)).strip() == "":
            self._template_dir = None
            resolved = _resolve_template_path()
        else:
            raw = os.fspath(path)
            if os.path.isabs(raw):
                resolved = os.path.normpath(raw)
            else:
                resolved = os.path.normpath(os.path.join(_resolve_template_path(), raw))
            self._template_dir = resolved
        self.template_path_name = resolved

        # 同名相対ファイルで旧ディレクトリの照合結果・GPU テンプレートを返さないよう掃除する
        cuda_templates = getattr(self, "_cuda_templates", None)
        if isinstance(cuda_templates, dict):
            cuda_templates.clear()
        lock = getattr(self, "_vision_cache_lock", None)
        if lock is not None:
            with lock:
                match_cache = getattr(self, "_match_cache", None)
                if isinstance(match_cache, dict):
                    match_cache.clear()
        return resolved

    def get_filespec(self, filename: str | os.PathLike[str], mode: str = "t") -> str:
        """Template('t') または Captures('c') 基準の実ファイルパスを返す（ext 互換）."""
        raw = os.fspath(filename)
        mode_key = str(mode).strip().lower()
        if mode_key not in ("t", "c"):
            raise ValueError(
                f"mode は 't'（Template）または 'c'（Captures）を指定してください: {mode!r}"
            )
        if os.path.isabs(raw):
            return os.path.normpath(raw)
        if mode_key == "t":
            return self._resolveTemplatePath(raw)
        return os.path.normpath(os.path.join(self._resolveCaptureDir(), raw))

    def openImage(
        self,
        filename: str | os.PathLike[str],
        mode: str = "t",
        flags: int = cv2.IMREAD_COLOR,
    ) -> np.ndarray:
        """画像ファイルを非 ASCII パス対応で読み込んで返す（ext 互換）."""
        filespec = self.get_filespec(filename, mode=mode)
        facade = sys.modules.get("pokecon.domain.CommandVision")
        reader = getattr(facade, "imread", imread) if facade is not None else imread
        image: Any = reader(filespec, flags)
        if image is None:
            root = (
                self._resolveTemplatePath("")
                if str(mode).strip().lower() == "t"
                else self._resolveCaptureDir()
            )
            if not os.path.isfile(filespec):
                reason = "ファイルがありません"
                hint = "Template または Captures 配下の相対パス、または実在する絶対パスを指定してください。"
            else:
                reason = "ファイルはありますが画像として読めません（破損・形式違い）"
                hint = "別の画像ビューアで開けるか確かめてから再実行してください。"
            raise TemplateImageError(
                f"画像を読み込めませんでした（{reason}）: {filespec}"
                f"（指定: {filename!r}, mode={mode!r}）",
                hint=hint,
                path=filespec,
                root=root,
                reason=reason,
            )
        return np.array(image, copy=True)

    def getCameraImage(self, crop_fmt: Any = "", crop: Any = None) -> np.ndarray:
        """最新のカメラフレーム（BGR）を取得し、必要なら切り抜いてコピーを返す（ext 互換）."""
        norm_crop = normalize_crop(crop, crop_fmt)
        frame = self._readFrameOrRaise()
        cropped = self._cropOrRaise(frame, norm_crop)
        return cropped.copy()

    @staticmethod
    def _coerceArrayImage(image: np.ndarray, flags: int) -> np.ndarray:
        """直接渡された numpy.ndarray を要求チャンネル形式（Gray/BGR）のコピーへ揃える."""
        if image.size == 0:
            raise ValueError("画像データ（numpy.ndarray）が空です。")
        if flags == cv2.IMREAD_GRAYSCALE:
            if image.ndim == 2:
                return np.array(image, copy=True)
            if image.ndim == 3 and image.shape[2] == 3:
                return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            if image.ndim == 3 and image.shape[2] == 4:
                return cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)
            raise ValueError(
                f"グレースケール変換できない画像形状です: shape={image.shape}"
            )
        # カラー（BGR 3ch）
        if image.ndim == 3 and image.shape[2] == 3:
            return np.array(image, copy=True)
        if image.ndim == 3 and image.shape[2] == 4:
            return cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
        if image.ndim == 2:
            return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        raise ValueError(f"カラー変換できない画像形状です: shape={image.shape}")

    def _readImageOrArray(self, source: Any, flags: int) -> np.ndarray:
        """パス（str/PathLike）または numpy.ndarray から画像を読み込む（ext 互換）."""
        if isinstance(source, np.ndarray):
            return self._coerceArrayImage(source, flags)
        return self._readTemplateWithRecovery(os.fspath(source), flags)

    def _readTemplateWithRecovery(self, template_path: str, flags: int) -> np.ndarray:
        """テンプレートを読む。失敗したら人が直してから同じ読みをやり直す。"""
        read_arg = self._templateReadArg(template_path)
        return retry_with_recovery(
            lambda: _imread_or_raise(read_arg, flags),
            ask=self._askRecoveryMidOperation,
            sleep=self._recoverySleep,
        )

    @staticmethod
    def _readCameraFrame(camera: Any) -> np.ndarray:
        frame = camera.readFrame()
        if frame is None or getattr(frame, "size", 0) == 0:
            raise CameraUnavailableError(
                "カメラから画像を取得できません"
                "（未接続 / Disable / 取得スレッド停止）。"
            )
        return frame

    @staticmethod
    def _readCameraFrameWithSeq(read_seq: Any) -> tuple[np.ndarray, int]:
        frame, seq = read_seq()
        if frame is None or getattr(frame, "size", 0) == 0:
            raise CameraUnavailableError(
                "カメラから画像を取得できません"
                "（未接続 / Disable / 取得スレッド停止）。"
            )
        return frame, int(seq)

    # -- 入力の検証（画像認識の共通前処理） ---------------------------------

    def _readFrameOrRaise(self) -> np.ndarray:
        """現在のフレームを返す。取得できなければ RuntimeError にする。

        readFrame() は未接続・Disable 中・取得スレッド停止のいずれでも
        None を返す。そのまま crop すると TypeError: NoneType is not
        subscriptable、crop 無しなら cvtColor で cv2.error になり、
        どちらもメッセージから原因（カメラなのか crop 指定なのか）が
        読み取れない。ここで止めて言い切る。
        """
        camera = getattr(self, "camera", None)
        if camera is None:
            # カメラの割り当てが無いのは設定・コードの誤り。回復可能にはしない。
            raise RuntimeError("カメラが割り当てられていません。")
        return retry_with_recovery(
            lambda: self._readCameraFrame(camera),
            ask=self._askRecoveryMidOperation,
            sleep=self._recoverySleep,
        )

    @staticmethod
    def _cropOrRaise(src: np.ndarray, crop: Any) -> np.ndarray:
        """crop を検査してから切り出す。おかしければ ValueError。

        numpy のスライスは範囲外でも例外を出さず、黙って狭い配列を返す。
        crop の指定ミスが「別の場所を照合し続ける」形で表面化するため、
        閾値をいくら下げても直らない。これがこの一連で最も危ない。
        切り詰めて続行せず、その場で止めるのが要点。
        """
        if not crop:
            return src
        if len(crop) != 4:
            raise ValueError(f"crop は [x1, y1, x2, y2] の4要素です: {crop}")
        x1, y1, x2, y2 = (int(v) for v in crop)
        height, width = src.shape[0], src.shape[1]
        if x1 >= x2 or y1 >= y2:
            raise ValueError(f"crop の左右または上下が逆です: {crop}")
        if x1 < 0 or y1 < 0 or x2 > width or y2 > height:
            raise ValueError(f"crop が画面({width}x{height})の外を指しています: {crop}")
        return src[y1:y2, x1:x2]

    @staticmethod
    def _checkThreshold(threshold: Any) -> None:
        """しきい値を 0.0〜1.0 に限定する。

        0.7 を 70 と書く取り違えが最も多い。そのまま比較すると
        「一度も一致しない」まま待ち続け、原因が画像側に見える。
        照合の直前に落として、値の誤りだと分かる文言を返す。
        """
        try:
            value = float(threshold)
        except (TypeError, ValueError):
            raise ValueError(
                f"threshold は 0.0〜1.0 の数値です: {threshold!r}"
            ) from None
        if not 0.0 <= value <= 1.0:
            raise ValueError(
                f"threshold は 0.0〜1.0 の数値です: {threshold!r}"
                "（0.7 は 70% の意味。パーセントでは書かない）"
            )

    @staticmethod
    def _checkTemplate(src: np.ndarray, template: Any, mask: Any = None) -> None:
        """テンプレートとマスクの整合を見る。合わなければ ValueError。

        いずれも cv2.error になる条件だが、cv2 のメッセージは行列の
        次元しか語らないため、use_gray の指定漏れなのかテンプレートの
        取り違えなのかが分からない。
        """
        if template is None or getattr(template, "size", 0) == 0:
            raise ValueError("テンプレート画像が空です。")
        if template.ndim != src.ndim:
            raise ValueError(
                f"色の形式が違います（画面 ndim={src.ndim} /"
                f" テンプレート ndim={template.ndim}）。use_gray を揃えてください。"
            )
        if src.ndim == 3 and template.shape[2] != src.shape[2]:
            # ndim が同じでもチャンネル数は違いうる。アルファ付き PNG を
            # IMREAD_COLOR 以外で読むと 4ch になり、画面(3ch)と食い違う。
            raise ValueError(
                f"チャンネル数が違います（画面 {src.shape[2]}ch /"
                f" テンプレート {template.shape[2]}ch）。"
                "アルファ付きの画像は mask_path で渡してください。"
            )
        if template.shape[0] > src.shape[0] or template.shape[1] > src.shape[1]:
            raise ValueError(
                f"テンプレート({template.shape[1]}x{template.shape[0]})が"
                f"照合範囲({src.shape[1]}x{src.shape[0]})より大きいです。"
                "crop の指定を見直してください。"
            )
        if mask is not None and mask.shape[:2] != template.shape[:2]:
            raise ValueError(
                f"マスク({mask.shape[1]}x{mask.shape[0]})とテンプレート"
                f"({template.shape[1]}x{template.shape[0]})の大きさが違います。"
            )

    @staticmethod
    def _cropKey(crop: Any) -> tuple[Any, ...]:
        """cache 鍵用の crop 正規化。4要素以外は空扱い。"""
        try:
            if crop and len(crop) == 4:
                return (int(crop[0]), int(crop[1]), int(crop[2]), int(crop[3]))
        except Exception:
            pass
        return ()

    def _readFrameWithSeq(self) -> tuple[np.ndarray, int | None]:
        """frame と seq をまとめて返す。seq 不明のカメラでは None。

        新 API（readFrameWithSeq / frame_seq）があれば使い、無ければ
        従来の readFrame だけを使う。seq が無いときは cache しない。
        """
        camera = getattr(self, "camera", None)
        if camera is None:
            raise RuntimeError("カメラが割り当てられていません。")
        read_seq = getattr(camera, "readFrameWithSeq", None)
        if callable(read_seq):
            return retry_with_recovery(
                lambda: self._readCameraFrameWithSeq(read_seq),
                ask=self._askRecoveryMidOperation,
                sleep=self._recoverySleep,
            )
        frame = retry_with_recovery(
            lambda: self._readCameraFrame(camera),
            ask=self._askRecoveryMidOperation,
            sleep=self._recoverySleep,
        )
        seq_getter = getattr(camera, "frame_seq", None)
        seq_val: int | None = None
        if callable(seq_getter):
            try:
                seq_val = int(seq_getter())
            except Exception:
                seq_val = None
        return frame, seq_val

    def _grayScratch(self, h: int, w: int) -> np.ndarray:
        """thread-local な gray 作業 buffer を返す（確保を使い回す）。

        GuiAssets._convert と同じ発想。毎 poll で確保すると GC が走り、
        p95 が跳ねる。返る配列は作業用であり、保持してはならない。
        保持が必要なら呼び出し側で copy すること（retain=True）。
        """
        tls = getattr(self, "_tls", None)
        if tls is None:
            import threading as _threading

            self._tls = _threading.local()
            tls = self._tls
        buf = getattr(tls, "gray_buf", None)
        if buf is None or getattr(buf, "shape", None) != (h, w):
            buf = np.empty((h, w), dtype=np.uint8)
            tls.gray_buf = buf
        return buf

    def _templateMtime(self, template_path: Any) -> float:
        """照合 cache 鍵用の mtime。取れなければ 0。"""
        try:
            filespec = self._resolveTemplatePath(str(template_path))
            return float(os.path.getmtime(filespec))
        except Exception:
            return 0.0

    def _prepareSrc(
        self, crop: Any = None, use_gray: bool = True, retain: bool = False
    ) -> np.ndarray:
        """readFrame → crop → 色変換 をまとめて行う（検証つき）。

        crop を先に切ってから色変換する。逆にすると使わない領域まで
        変換することになり、crop が全体の 1/9 でも 1280x720 の全面を
        変換してしまう（判定ループでは毎回この無駄が乗る）。

        同じ seq では結果を使い回す。5〜10fps の機器では wait の
        interval より frame が変わらないことが多く、cvt+match の
        冗長再計算が 3〜9 倍に膨らむ。鍵は (seq, crop, use_gray) とし、
        clear() で seq が進むため旧世代を使い回すことはない。

        借用契約（borrow）: retain=False の命中は cache 本体の別名
        （読み取り専用の借用、read-only borrow）であり、copy しない。
        書き換えると以降の判定に影響するため、保持が必要なら
        retain=True で copy を受けること。性能のため現状の振る舞いを保つ。

        cache の読み書きは _vision_cache_lock の下で行う（スレッド安全）。
        cvt 自体は thread-local の scratch へ書くため錠の外でよい。

        retain=True のときは保持用 copy を返す。scratch / cache 本体を
        そのまま渡すと次 poll で上書きされ、waitStable の f1/f2/f3 が
        同一配列を指して差分が 0 になり続ける。
        """
        frame, seq = self._readFrameWithSeq()
        cropped = self._cropOrRaise(frame, crop)
        if not use_gray:
            if seq is None:
                return cropped.copy() if retain else cropped
            key = (seq, self._cropKey(crop), False)
            with self._vision_cache_lock:
                cache = getattr(self, "_src_cache", None)
                if cache is None:
                    self._src_cache = {}
                    cache = self._src_cache
                if self._cached_seq is not None and seq != self._cached_seq:
                    cache.clear()
                    match_cache = getattr(self, "_match_cache", None)
                    if isinstance(match_cache, dict):
                        match_cache.clear()
                self._cached_seq = seq
                hit = cache.get(key)
                if hit is not None:
                    return hit.copy() if retain else hit
                # カラーは view のままでは次 frame で上書きされる恐れがある。
                # 保持・cache のため copy して所有する。
                owned = cropped.copy()
                cache[key] = owned
                return owned.copy() if retain else owned
        # gray 経路は scratch へ変換してから cache へ所有コピーする。
        if seq is None:
            # seq 不明の旧カメラでは cache せず、scratch に書いて返す。
            # 保持が必要なら copy する。
            dst = self._grayScratch(cropped.shape[0], cropped.shape[1])
            cv2.cvtColor(cropped, cv2.COLOR_BGR2GRAY, dst=dst)
            return dst.copy() if retain else dst
        key = (seq, self._cropKey(crop), True)
        with self._vision_cache_lock:
            cache = getattr(self, "_src_cache", None)
            if cache is None:
                self._src_cache = {}
                cache = self._src_cache
            if self._cached_seq is not None and seq != self._cached_seq:
                cache.clear()
                match_cache = getattr(self, "_match_cache", None)
                if isinstance(match_cache, dict):
                    match_cache.clear()
            self._cached_seq = seq
            hit = cache.get(key)
            if hit is not None:
                return hit.copy() if retain else hit
        # cvtColor は thread-local scratch に書くため錠の外で実行する。
        dst = self._grayScratch(cropped.shape[0], cropped.shape[1])
        cv2.cvtColor(cropped, cv2.COLOR_BGR2GRAY, dst=dst)
        owned = dst.copy()
        with self._vision_cache_lock:
            if self._cached_seq == seq:
                cache = getattr(self, "_src_cache", None)
                if cache is not None:
                    cache[key] = owned
        return owned.copy() if retain else owned

    # Judge if current screenshot contains an image using template matching
    # It's recommended that you use gray_scale option unless the template color wouldn't be cared for performace
    # 現在のスクリーンショットと指定した画像のテンプレートマッチングを行います
    # 色の違いを考慮しないのであればパフォーマンスの点からuse_grayをTrueにしてグレースケール画像を使うことを推奨します
