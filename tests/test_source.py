# SPDX-License-Identifier: AGPL-3.0-or-later
"""
test_source.py

Tests of the photo source (card protocol, folder) and of the copy rules,
moved from CaBO's camera tests.
"""
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import requests

from cabome.bricks.camera.source import (
    CardFile,
    PhotoSource,
    SourceAddress,
    copy_destination,
    copy_new_files,
    is_copied,
    parse_card_address,
    parse_fat_datetime,
    parse_file_list,
)

from .conftest import write_photo


def test_parse_file_list():
    text = ("WLANSD_FILELIST\r\n"
            "/DCIM,100__TSB,0,16,22136,0\r\n"
            "/DCIM/100__TSB,PICT0001.JPG,2048,32,22136,21000\r\n"
            "/DCIM/100__TSB,notes.txt,10,32,22136,21000\r\n"
            "/DCIM/100__TSB,a,b.JPG,10,32,22136,21000\r\n")
    files, directories = parse_file_list(text)
    assert directories == ["/DCIM/100__TSB"]
    assert [f.name for f in files] == ["PICT0001.JPG", "a,b.JPG"]
    assert files[0].path == "/DCIM/100__TSB/PICT0001.JPG" and files[0].size == 2048
    assert files[0].date is not None


def test_parse_fat_datetime_invalid():
    assert parse_fat_datetime(0, 0) is None


@pytest.mark.parametrize("text, label, url", [
    ("192.168.240.50", "192.168.240.50", "http://192.168.240.50"),
    ("http://flashair:8080/", "flashair:8080", "http://flashair:8080"),
    ("flashair", "flashair", "http://flashair"),
])
def test_parse_card_address(text, label, url):
    address = parse_card_address(text)
    assert address.label == label and address.base_url == url


@pytest.mark.parametrize("text", ["", "bad host!", "host:99999", "-host"])
def test_parse_card_address_refuses_invalid(text):
    with pytest.raises(ValueError):
        parse_card_address(text)


def test_copy_new_files_copies_once(photo_folder, copy_dir):
    source = PhotoSource(SourceAddress(folder=str(photo_folder)))
    files = source.list_files()
    assert copy_new_files(source, files, copy_dir) == (2, [])
    assert copy_new_files(source, files, copy_dir) == (0, [])
    assert all(is_copied(f, copy_dir) for f in files)


def test_copy_keeps_a_different_file_with_the_same_name(photo_folder, copy_dir):
    source = PhotoSource(SourceAddress(folder=str(photo_folder)))
    copy_dir.mkdir()
    (copy_dir / "PICT0001.JPG").write_bytes(b"an older, different photo")
    files = source.list_files()
    copy_new_files(source, files, copy_dir)
    first = next(f for f in files if f.name == "PICT0001.JPG")
    assert copy_destination(first, copy_dir).name == "PICT0001_20261129_100000.JPG"
    assert (copy_dir / "PICT0001.JPG").read_bytes() == b"an older, different photo"


def test_recycled_number_with_same_size_is_copied_again(tmp_path, copy_dir):
    """The camera restarted its numbering: same name, same size, newer shot."""
    copy_dir.mkdir()
    old_copy = write_photo(copy_dir, "PICT0001.JPG", b"same size!", datetime(2026, 1, 1))
    new_shot = CardFile("/DCIM/PICT0001.JPG", "PICT0001.JPG", old_copy.stat().st_size,
                        datetime(2026, 11, 29, 10, 0))
    assert not is_copied(new_shot, copy_dir)
    assert copy_destination(new_shot, copy_dir).name == "PICT0001_20261129_100000.JPG"


def test_copy_is_dated_no_earlier_than_the_photo(tmp_path, copy_dir):
    """A copy folder whose clock runs late must not make the copy look older."""
    folder = tmp_path / "src"
    future = datetime.now() + timedelta(hours=2)
    write_photo(folder, "PICT0009.JPG", b"from the future", future)
    source = PhotoSource(SourceAddress(folder=str(folder)))
    files = source.list_files()
    copy_new_files(source, files, copy_dir)
    copy = copy_dir / "PICT0009.JPG"
    assert os.stat(copy).st_mtime >= files[0].date.timestamp()
    assert is_copied(files[0], copy_dir)


def test_copy_refuses_a_relative_copy_folder(photo_folder):
    source = PhotoSource(SourceAddress(folder=str(photo_folder)))
    with pytest.raises(OSError):
        copy_new_files(source, source.list_files(), Path("relative/copies"))


def test_folder_deletions_are_simulated(photo_folder):
    source = PhotoSource(SourceAddress(folder=str(photo_folder)))
    first = source.list_files()[0]
    source.delete(first)
    assert first.path not in [f.path for f in source.list_files()]
    assert os.path.exists(first.path)  # the file itself is never touched


def test_copy_stops_quietly_when_the_camera_is_switched_off(copy_dir, monkeypatch, caplog):
    source = PhotoSource(SourceAddress(host="card"))
    files = [CardFile(f"/DCIM/P{i}.JPG", f"P{i}.JPG", 10, None) for i in range(3)]

    def timeout(*args, **kwargs):
        raise requests.Timeout("cut")

    monkeypatch.setattr(source, "download", timeout)
    monkeypatch.setattr(source, "is_reachable", lambda: False)
    assert copy_new_files(source, files, copy_dir) == (0, [])
    assert "switched off during the copy" in caplog.text


def test_copy_failure_with_the_card_still_there_is_reported(copy_dir, monkeypatch):
    source = PhotoSource(SourceAddress(host="card"))
    files = [CardFile("/DCIM/P1.JPG", "P1.JPG", 10, None)]

    def timeout(*args, **kwargs):
        raise requests.Timeout("cut")

    monkeypatch.setattr(source, "download", timeout)
    monkeypatch.setattr(source, "is_reachable", lambda: True)
    assert copy_new_files(source, files, copy_dir) == (0, ["P1.JPG"])
