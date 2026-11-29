# SPDX-License-Identifier: AGPL-3.0-or-later
"""
paths.py

Where CaBOme keeps its files: one data folder per Windows user,
%LOCALAPPDATA%\\CaBOme by default, or $CABOME_HOME when set (tests, other OS).

    <data folder>/
        settings.json   bricks' settings, as set from CaBO
        token           the access token CaBO must send
        logs/cabome.log
"""
import os
from pathlib import Path

APP_NAME = "CaBOme"


def data_dir() -> Path:
    """Return CaBOme's data folder (not created here).

    Returns:
        $CABOME_HOME if set, else %LOCALAPPDATA%\\CaBOme, else ~/.cabome.
    """
    home = os.environ.get("CABOME_HOME")
    if home:
        return Path(home)
    local = os.environ.get("LOCALAPPDATA")
    return Path(local) / APP_NAME if local else Path.home() / ".cabome"


def settings_file() -> Path:
    """Return the path of the bricks' settings file."""
    return data_dir() / "settings.json"


def token_file() -> Path:
    """Return the path of the access token file."""
    return data_dir() / "token"


def log_dir() -> Path:
    """Return the logs folder."""
    return data_dir() / "logs"
