# SPDX-License-Identifier: AGPL-3.0-or-later
"""
settings_store.py

The bricks' settings, as set from CaBO, in one JSON file:
{"<brick id>": {"<key>": value, ...}, ...}. Written to a temporary file then
swapped in, so a reader never sees a half-written file. No secret goes here:
secrets would go to the Windows keyring.
"""
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .paths import settings_file

# Windows refuses to replace a file another process has open: retried.
REPLACE_ATTEMPTS = 20
REPLACE_DELAY_SECONDS = 0.25

_lock = threading.Lock()


def load_all(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Return every brick's settings.

    A missing or unreadable file gives no settings (the bricks then use their
    defaults); an unreadable one is logged.

    Args:
        path: The settings file. Defaults to paths.settings_file().

    Returns:
        Brick id -> its settings.
    """
    path = path or settings_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logging.error("Settings file unreadable, using defaults: %s", exc)
        return {}
    return data if isinstance(data, dict) else {}


def save_brick(brick_id: str, values: dict[str, Any], path: Path | None = None) -> None:
    """Replace one brick's settings, keeping the others'.

    Args:
        brick_id: The brick.
        values: Its new settings.
        path: The settings file. Defaults to paths.settings_file().

    Raises:
        OSError: If the file cannot be written.
    """
    path = path or settings_file()
    with _lock:
        data = load_all(path)
        data[brick_id] = values
        _write_atomically(path, data)


def _write_atomically(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, partial = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".partial")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2, ensure_ascii=False)
        for attempt in range(REPLACE_ATTEMPTS):
            try:
                os.replace(partial, path)
                return
            except PermissionError:
                if attempt == REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(REPLACE_DELAY_SECONDS)
    finally:
        if os.path.exists(partial):
            os.remove(partial)
