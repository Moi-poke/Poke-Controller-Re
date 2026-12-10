"""
This code has copied from https://qiita.com/Esfahan/items/275b0f124369ccf8cf18
"""

# -*- coding:utf-8 -*-
from __future__ import annotations

import datetime as dt
import logging
from logging import Formatter, StreamHandler
from pathlib import Path

from loguru import logger
from pokecon.paths import BASE_DIR

mapping = {
    "TRACE": " trace ]",
    "DEBUG": " \x1b[0;36mdebug\x1b[0m ",
    "INFO": "  \x1b[0;32minfo\x1b[0m ",
    "WARNING": "  \x1b[0;33mwarn\x1b[0m ",
    "WARN": "  \x1b0;33mwarn\x1b[0m ",
    "ERROR": "\x1b[0;31m error \x1b[0m",
    "ALERT": "\x1b[0;37;41m alert \x1b[0m",
    "CRITICAL": "\x1b[0;37;41m alert \x1b[0m",
}


class ColorfulHandler(logging.StreamHandler):
    def emit(self, record: logging.LogRecord) -> None:
        record.levelname = mapping[record.levelname]
        super().emit(record)


def root_logger():
    # import 時ではなく呼び出し時の時刻でログファイル名を決め、os.chdir は行わない。
    timestamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    formatter = Formatter(
        "%(asctime)s %(name)s %(funcName)s [%(levelname)s]: %(message)s"
    )

    handler = StreamHandler()
    handler.setFormatter(formatter)

    log_dir = Path(BASE_DIR).resolve().parent / "log"
    log_dir.mkdir(parents=True, exist_ok=True)

    rh = logging.FileHandler(
        log_dir / f"log_{timestamp}.log",
        encoding="utf-8",
    )
    rh.setFormatter(formatter)
    logger.add(rh)
    return logger
