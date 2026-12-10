#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_journal_recorder.py - コマンド走行記録（ワイヤCSV・live統計・M計数）の記録器。

SerialService から走行診断の責務（ワイヤCSVの書き出し、送出タップの着脱、
live統計の前後差分、終了後のM計数取得）を切り出した構成部品。
"""

from __future__ import annotations

import csv
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from loguru import logger
from pokecon.runtime import run_journal
from pokecon.runtime.run_journal import read_m_counts


class RunJournalRecorder:
    """1走行分のワイヤ記録CSVと前後統計を管理する。

    記録の失敗でコマンド実行を壊さない（すべての例外は握ってログへ逃がす）。
    """

    # 1走のワイヤ記録の上限行数。125Hzで約13分ぶん。超えたら記録だけ止める。
    MAX_RUN_ROWS = 100000

    def __init__(
        self,
        get_sender: Callable[[], Any],
        get_code_version: Callable[[], str],
        log_dir: str,
    ) -> None:
        self._get_sender = get_sender
        self._get_code_version = get_code_version
        self._log_dir = str(log_dir)
        self._run_active = False
        self._run_name = ""
        self._run_t0 = 0.0
        self._run_stats_before: dict[str, Any] = {}
        self._run_csv_path = ""
        self._run_file: Any = None
        self._run_writer: Any = None
        self._run_rows = 0
        self._run_transport: Any = None
        # 走行 CSV の書き込みと close を直列化する（送出スレッドと終了処理が
        # 競合すると行が混ざる）。RLock なのは、書き込み失敗時に同じ錠の中で
        # _close_run_file を呼ぶ経路があるため。
        self._run_write_lock = threading.RLock()
        # 前走終了時のM計数。次走の差分の基準にする（初走は基準なし）。
        self.last_m: dict[str, int] | None = None

    def set_log_dir(self, path: str) -> None:
        """走行記録CSVの置き場を変える（検証用）。"""
        self._log_dir = str(path)

    @staticmethod
    def _ms(value: Any) -> Any:
        """秒→ミリ秒整数。取れなければ "—"."""
        try:
            return int(round(float(value) * 1000.0))
        except (TypeError, ValueError):
            return "—"

    def _live_stats(self) -> dict[str, Any]:
        """いまのlive統計の写し。取れなければ空辞書。"""
        try:
            sender = self._get_sender()
            if sender is None:
                return {}
            stats = sender.getLiveStats()
            return dict(stats) if isinstance(stats, dict) else {}
        except Exception:
            return {}

    def _unwrap_run_rows(self) -> None:
        """ワイヤ記録のフックを外す。無ければ何もしない。"""
        transport = self._run_transport
        self._run_transport = None
        if transport is None:
            return
        try:
            set_tap = getattr(transport, "set_wire_tap", None)
            if callable(set_tap):
                set_tap(None)
                return
            instance = getattr(transport, "__dict__", None)
            if isinstance(instance, dict):
                instance.pop("send_row", None)
        except Exception:
            logger.debug("ワイヤ記録の解除に失敗", exc_info=True)

    def _close_run_file(self) -> None:
        """記録CSVを閉じる。無ければ何もしない。"""
        with self._run_write_lock:
            try:
                if self._run_file is not None:
                    self._run_file.close()
            except Exception:
                logger.debug("記録CSVの close に失敗", exc_info=True)
            finally:
                self._run_file = None
                self._run_writer = None

    def begin_command_run(self, cmd_name: Any, profile: str = "") -> None:
        """走行記録を始める。runner が開始確定後に呼ぶ。

        live統計の基準・ワイヤ記録CSV・開始1行を残す。線が無くても
        開始行だけは残す（記録の欠落と実行の失敗を区別するため）。
        """
        try:
            if self._run_active:
                self._finish_run_rows("上書き終了")
            name = str(cmd_name)
            sender = self._get_sender()
            transport = getattr(sender, "transport", None) if sender else None
            tname = getattr(transport, "name", "?") if transport else "?"
            dwell = self._ms(getattr(sender, "_live_min_dwell_s", None))
            repeat = self._ms(getattr(type(sender), "LIVE_REPEAT_S", None))
            self._run_stats_before = self._live_stats()
            self._run_name = name
            self._run_t0 = time.perf_counter()
            self._run_rows = 0
            self._run_csv_path = ""
            csv_path = ""
            if transport is not None:
                handle = None
                try:
                    os.makedirs(self._log_dir, exist_ok=True)
                    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                    csv_path = os.path.join(
                        self._log_dir,
                        run_journal.run_csv_name(stamp, profile, name),
                    )
                    handle = open(  # noqa: SIM115  # end_command_run で閉じる
                        csv_path, "w", newline="", encoding="utf-8"
                    )
                    writer = csv.writer(handle)
                    writer.writerow(["t", "line"])
                    set_tap = getattr(transport, "set_wire_tap", None)
                    if callable(set_tap):
                        set_tap(
                            lambda started, row, _w=writer, _h=handle: (
                                self._record_wire_row(_w, _h, started, row)
                            )
                        )
                    else:
                        orig = transport.send_row

                        def _rec(
                            row: str,
                            measure_perf: bool = True,
                            _o: Any = orig,
                            _w: Any = writer,
                            _h: Any = handle,
                        ) -> Any:
                            started = time.perf_counter()
                            try:
                                return _o(row, measure_perf)
                            finally:
                                self._record_wire_row(_w, _h, started, row)

                        transport.send_row = _rec
                    self._run_file = handle
                    self._run_writer = writer
                    self._run_transport = transport
                    self._run_csv_path = csv_path
                except Exception:
                    logger.warning(
                        "ワイヤ記録の開始に失敗。記録なしで続行します", exc_info=True
                    )
                    self._run_csv_path = ""
                    if handle is not None:
                        try:
                            handle.close()
                        except Exception:
                            logger.debug("記録ファイルを閉じられません", exc_info=True)
                        self._run_file = None
                        self._run_writer = None
                    set_tap = getattr(transport, "set_wire_tap", None)
                    if callable(set_tap):
                        set_tap(None)
                    else:
                        instance = getattr(transport, "__dict__", None)
                        if isinstance(instance, dict):
                            instance.pop("send_row", None)
            self._run_active = True
            logger.info(
                run_journal.format_run_start(
                    cmd_name=name,
                    profile=profile,
                    transport=tname,
                    dwell_ms=dwell,
                    repeat_ms=repeat,
                    version=self._get_code_version(),
                )
            )
        except Exception:
            logger.debug("走行記録の開始に失敗", exc_info=True)
            self._run_active = False

    def _record_wire_row(self, writer: Any, handle: Any, at: float, row: Any) -> None:
        """送出1行をCSVへ写す。上限を超えたら記録だけ止める。"""
        try:
            with self._run_write_lock:
                if (
                    self._run_writer is not writer
                    or self._run_rows >= self.MAX_RUN_ROWS
                ):
                    if (
                        self._run_rows >= self.MAX_RUN_ROWS
                        and self._run_writer is writer
                    ):
                        self._run_writer = None
                        logger.warning("ワイヤ記録が上限に達したため記録を止めます")
                    return
                writer.writerow([f"{at:.6f}", str(row)])
                self._run_rows += 1
                if self._run_rows % 200 == 0:
                    handle.flush()
        except Exception:
            logger.debug("ワイヤ記録の書き出しに失敗", exc_info=True)

    def _finish_run_rows(self, reason: Any) -> dict[str, Any]:
        """記録の包み外しと集計。end_command_run の本体（同期部）。"""
        seconds = 0.0
        try:
            seconds = max(0.0, time.perf_counter() - self._run_t0)
        except Exception:
            seconds = 0.0
        self._unwrap_run_rows()
        self._close_run_file()
        after = self._live_stats()
        delta = run_journal.live_delta(self._run_stats_before, after)
        summary: dict[str, Any] = {
            "reason": str(reason),
            "seconds": seconds,
            "rows": int(self._run_rows),
            "csv_path": self._run_csv_path,
            "live_delta": delta,
            "m_thread": None,
        }
        self._run_active = False
        return summary

    def _finish_m_counts(self, name: str) -> None:
        """走行終了時のM計数を裏で読み、差分を残す。失敗は握る。"""
        try:
            sender = self._get_sender()
            transport = getattr(sender, "transport", None) if sender else None
            if transport is None:
                logger.debug("M取得なし（transportが無い）")
                return
            if run_journal.raw_serial_for_m(transport) is None:
                logger.debug("M取得なし（生シリアルを持たない方式）")
                return
            now = read_m_counts(transport)
            text = run_journal.format_m_delta(self.last_m, now if now else None)
            if now:
                self.last_m = now
            logger.info(f"M確定[{name}]: {text}")
        except Exception:
            logger.debug("M確定の取得に失敗", exc_info=True)

    def end_command_run(self, reason: Any = "完了") -> dict[str, Any]:
        """走行記録を閉じる。runner が後始末確定時に呼ぶ。

        終了1行（理由・秒数・live差分・M差分・CSV）を残す。M計数は
        裏スレッドで読む（表を固めない）。戻り値は集計辞書。
        """
        try:
            if not self._run_active:
                return {
                    "reason": str(reason),
                    "seconds": 0.0,
                    "rows": 0,
                    "csv_path": "",
                    "live_delta": {},
                    "m_thread": None,
                }
            name = self._run_name
            summary = self._finish_run_rows(reason)
            live_text = run_journal.format_live_delta(summary["live_delta"])
            if self.last_m is None:
                m_text = "M基準なし（裏で取得中）"
            else:
                m_text = "前走基準あり（裏で取得中。確定行を待つこと）"
            csv_path = summary["csv_path"] or "記録なし"
            logger.info(
                run_journal.format_run_end(
                    cmd_name=name,
                    reason=summary["reason"],
                    seconds=summary["seconds"],
                    live_text=live_text,
                    m_text=m_text,
                    csv_path=csv_path,
                    rows=summary["rows"],
                )
            )
            try:
                thread = threading.Thread(
                    target=self._finish_m_counts,
                    args=(name,),
                    name="PokeConRunM",
                    daemon=True,
                )
                thread.start()
                summary["m_thread"] = thread
            except Exception:
                logger.debug("M取得スレッドの起動に失敗", exc_info=True)
            return summary
        except Exception:
            logger.debug("走行記録の終了に失敗", exc_info=True)
            self._run_active = False
            return {
                "reason": str(reason),
                "seconds": 0.0,
                "rows": 0,
                "csv_path": "",
                "live_delta": {},
                "m_thread": None,
            }
