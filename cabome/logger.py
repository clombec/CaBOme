# SPDX-License-Identifier: AGPL-3.0-or-later
"""
logger.py

Logging setup of CaBOme: same line format as CaBO, to the console and to a
daily rotated file kept 90 days (logs/cabome.log).
"""
import logging
from logging.handlers import TimedRotatingFileHandler

from .paths import log_dir

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
LOG_FILE_NAME = "cabome.log"
BACKUP_DAYS = 90


def setup_logger(level: int = logging.INFO) -> None:
    """Send the root logger to the console and to the rotated log file.

    Args:
        level: The lowest level kept.

    Raises:
        OSError: If the logs folder cannot be created.
    """
    folder = log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    file_handler = TimedRotatingFileHandler(
        folder / LOG_FILE_NAME, when="midnight", backupCount=BACKUP_DAYS, encoding="utf-8",
    )
    console = logging.StreamHandler()
    root = logging.getLogger()
    root.setLevel(level)
    for handler in (file_handler, console):
        handler.setFormatter(formatter)
        root.addHandler(handler)
