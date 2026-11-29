# SPDX-License-Identifier: AGPL-3.0-or-later
"""
conftest.py

Shared fixtures: an isolated data folder, a folder of fake photos read in
place of the camera's card, a copy folder, and a camera brick on them.
"""
import os
import threading
from datetime import datetime
from pathlib import Path

import pytest

from cabome.bricks import CameraBrick
from cabome.bricks.camera import brick as brick_module
from cabome.bricks.camera import source as source_module


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch) -> Path:
    """Point CaBOme's data folder to a temporary one, and make waits instant."""
    home = tmp_path / "home"
    monkeypatch.setenv("CABOME_HOME", str(home))
    monkeypatch.setattr(source_module, "SWITCH_OFF_CHECK_DELAY", 0)
    monkeypatch.setattr(brick_module, "UNEXPECTED_ERROR_RETRY_SECONDS", 0)
    monkeypatch.setattr(brick_module, "OFFLINE_RETRY_INTERVAL", 0)
    return home


def write_photo(folder: Path, name: str, content: bytes = b"jpeg-bytes",
                when: datetime | None = None) -> Path:
    """Write a fake photo, optionally dated."""
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if when is not None:
        os.utime(path, (when.timestamp(), when.timestamp()))
    return path


@pytest.fixture
def photo_folder(tmp_path) -> Path:
    """A folder with two photos, read in place of the card."""
    folder = tmp_path / "card"
    write_photo(folder, "DCIM/PICT0001.JPG", b"first photo", datetime(2026, 11, 29, 10, 0))
    write_photo(folder, "DCIM/PICT0002.JPG", b"second photo!", datetime(2026, 11, 29, 10, 5))
    return folder


@pytest.fixture
def copy_dir(tmp_path) -> Path:
    """The copy folder (not created: the copy creates it)."""
    return tmp_path / "copies"


@pytest.fixture
def camera(photo_folder, copy_dir) -> CameraBrick:
    """A camera brick reading the photo folder, not started."""
    brick = CameraBrick()
    brick.configure({"photo_source": "folder", "photo_folder": str(photo_folder),
                     "copy_folder": str(copy_dir)})
    return brick


def refresh(brick: CameraBrick) -> None:
    """Run one listing and copy of the brick's watcher, in the test's thread."""
    brick._refresh_and_copy(brick._source, threading.Event())
