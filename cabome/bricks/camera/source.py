# SPDX-License-Identifier: AGPL-3.0-or-later
"""
source.py

Where the camera brick reads photos: the camera's FlashAir Wi-Fi SD card, or
a local or network folder read in its place (e.g. to test without the
camera), and how photos are copied to the copy folder.

Moved from CaBO's camera_services, behaviour unchanged:
- the FlashAir answers one request at a time: every call goes through the
  source's lock;
- a folder's deletions are only simulated: its files are never touched;
- a photo is "copied" when the copy folder holds a file of the same size, not
  older than the photo (so a camera restarting its numbering is told apart),
  and a fresh copy is dated no earlier than its photo, whatever the clocks.
"""
import logging
import os
import re
import shutil
import socket
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import requests

DEFAULT_CARD_PORT = 80
CARD_ROOT = "/DCIM"
# A card address: host name or IPv4, optional port ("http://" is accepted before).
_ADDRESS_RE = re.compile(r"([A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)(?::(\d{1,5}))?")

IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".heic", ".bmp", ".gif", ".raw", ".cr2",
                    ".nef", ".arw", ".orf", ".rw2", ".dng", ".mov", ".mp4", ".avi")
VIDEO_EXTENSIONS = (".mov", ".mp4", ".avi")
RAW_EXTENSIONS = (".raw", ".cr2", ".nef", ".arw", ".orf", ".rw2", ".dng")
THUMBNAIL_EXTENSIONS = (".jpg", ".jpeg")  # thumbnail.cgi only handles JPEG files

CONNECT_TIMEOUT = 2.0
# After a failed request to the card, seconds to wait before checking whether it is
# still there: switching the camera off cuts the card in the middle of a request.
SWITCH_OFF_CHECK_DELAY = 2.0
# FAT dates have a 2-second resolution: a copy may look up to that much older
# than the photo it copies.
COPY_DATE_TOLERANCE_SECONDS = 2


class CameraError(Exception):
    """The card refused or failed an operation."""


@dataclass(frozen=True)
class CardFile:
    """A photo of the source.

    Attributes:
        path: Absolute path on the card (or on disk for a folder).
        name: File name.
        size: Size in bytes.
        date: Last modification date (local time, naive), or None if unknown.
    """

    path: str
    name: str
    size: int
    date: datetime | None

    @property
    def has_card_thumbnail(self) -> bool:
        """Whether the card can give a thumbnail for this file."""
        return self.name.lower().endswith(THUMBNAIL_EXTENSIONS)


def is_windows_absolute(path: str) -> bool:
    """Tell whether `path` looks like C:\\... or \\\\server\\share, whatever the OS.

    Args:
        path: A path as typed.

    Returns:
        True for a Windows absolute path.
    """
    return (len(path) >= 3 and path[0].isalpha() and path[1] == ":"
            and path[2] in "\\/") or path.startswith("\\\\")


def is_absolute(path: str) -> bool:
    """Tell whether a path is absolute here or as a Windows path.

    Args:
        path: A path as typed.

    Returns:
        True if absolute.
    """
    return bool(path) and (Path(path).is_absolute() or is_windows_absolute(path))


@dataclass(frozen=True)
class SourceAddress:
    """Where the photos are read: the FlashAir card, or a folder in its place.

    Attributes:
        host: The card's host name or IP ("" for a folder).
        port: The card's HTTP port.
        folder: The folder's absolute path ("" for the card).
    """

    host: str = ""
    port: int = DEFAULT_CARD_PORT
    folder: str = ""

    @property
    def is_folder(self) -> bool:
        """Whether photos are read from a folder instead of the card."""
        return bool(self.folder)

    @property
    def base_url(self) -> str:
        """The card's HTTP root, e.g. "http://192.168.240.50"."""
        port = "" if self.port == DEFAULT_CARD_PORT else f":{self.port}"
        return f"http://{self.host}{port}"

    @property
    def label(self) -> str:
        """The source as shown (normalised)."""
        if self.is_folder:
            return self.folder
        return self.host if self.port == DEFAULT_CARD_PORT else f"{self.host}:{self.port}"


def parse_card_address(text: str) -> SourceAddress:
    """Read a card address.

    Args:
        text: "192.168.240.50", "flashair:8080" or "http://flashair/".

    Returns:
        The card's SourceAddress.

    Raises:
        ValueError: If the text is not a valid address.

    Example:
        >>> parse_card_address("http://192.168.1.20:8080/").label
        '192.168.1.20:8080'
    """
    address = re.sub(r"^https?://", "", str(text or "").strip(), flags=re.IGNORECASE).rstrip("/")
    match = _ADDRESS_RE.fullmatch(address)
    if not match:
        raise ValueError(f"Invalid card address: {text!r}")
    port = int(match.group(2) or DEFAULT_CARD_PORT)
    if not 1 <= port <= 65535:
        raise ValueError(f"Invalid card port: {port}")
    return SourceAddress(host=match.group(1), port=port)


def parse_fat_datetime(fat_date: int, fat_time: int) -> datetime | None:
    """Convert FAT-encoded date and time integers into a datetime.

    Args:
        fat_date: Bits 15-9 year since 1980, 8-5 month, 4-0 day.
        fat_time: Bits 15-11 hour, 10-5 minute, 4-0 second / 2.

    Returns:
        The datetime, or None if the values are invalid.
    """
    try:
        return datetime(
            ((fat_date >> 9) & 0x7F) + 1980,
            (fat_date >> 5) & 0x0F,
            fat_date & 0x1F,
            (fat_time >> 11) & 0x1F,
            (fat_time >> 5) & 0x3F,
            (fat_time & 0x1F) * 2,
        )
    except ValueError:
        return None


def parse_file_list(text: str) -> tuple[list[CardFile], list[str]]:
    """Parse a FlashAir "op=100" answer.

    Args:
        text: Body of the answer (a WLANSD_FILELIST header, then one
            "dir,name,size,attr,date,time" line per entry).

    Returns:
        The photos found, and the sub-directories to list next.
    """
    files, directories = [], []
    for line in text.strip().splitlines()[1:]:
        parts = line.split(",")
        if len(parts) < 6:
            continue
        # The name itself may contain commas.
        name = ",".join(parts[1:-4])
        try:
            size, attr, fat_date, fat_time = (int(p) for p in parts[-4:])
        except ValueError:
            continue
        full_path = f"{parts[0]}/{name}".replace("//", "/")
        if attr & 0x10:
            directories.append(full_path)
        elif name.lower().endswith(IMAGE_EXTENSIONS) and not name.startswith("."):
            files.append(CardFile(full_path, name, size, parse_fat_datetime(fat_date, fat_time)))
    return files, directories


class PhotoSource:
    """Access to one source of photos: the card, or a folder in its place."""

    def __init__(self, address: SourceAddress) -> None:
        """Create the access.

        Args:
            address: Where the photos are.
        """
        self.address = address
        self._lock = threading.Lock()
        # Folder photos "deleted" from CaBO: hidden, the files are never touched.
        self.folder_deleted: set[str] = set()

    @property
    def is_folder(self) -> bool:
        """Whether photos are read from a folder."""
        return self.address.is_folder

    def is_reachable(self) -> bool:
        """Check whether the card accepts a TCP connection (a folder: exists).

        Returns:
            True if reachable.
        """
        if self.is_folder:
            return Path(self.address.folder).is_dir()
        try:
            with socket.create_connection((self.address.host, self.address.port),
                                          timeout=CONNECT_TIMEOUT):
                return True
        except OSError:
            return False

    def switched_off(self, stop_event: threading.Event | None = None) -> bool:
        """After a failed request: whether the card is gone (camera switched off).

        Waits SWITCH_OFF_CHECK_DELAY seconds first, then checks the card again.

        Args:
            stop_event: Cuts the wait short when set.

        Returns:
            True if the failure was the camera being switched off (nothing to
            report); False if the card is still there (a real failure).
        """
        if stop_event is not None:
            stop_event.wait(SWITCH_OFF_CHECK_DELAY)
        else:
            time.sleep(SWITCH_OFF_CHECK_DELAY)
        return not self.is_reachable()

    def list_files(self) -> list[CardFile]:
        """Every photo of the source, recursively.

        Returns:
            The photos.

        Raises:
            requests.RequestException: If the card does not answer properly.
            OSError: If the folder cannot be listed.
        """
        return self._folder_list_files() if self.is_folder else self._card_list_files(CARD_ROOT)

    def _card_list_files(self, directory: str) -> list[CardFile]:
        with self._lock:
            response = requests.get(f"{self.address.base_url}/command.cgi",
                                    params={"op": 100, "DIR": directory}, timeout=5)
        response.raise_for_status()
        files, directories = parse_file_list(response.text)
        for sub_directory in directories:
            files.extend(self._card_list_files(sub_directory))
        return files

    def _folder_list_files(self) -> list[CardFile]:
        files = []
        for path in sorted(Path(self.address.folder).rglob("*")):
            if (path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
                    and str(path) not in self.folder_deleted):
                stat = path.stat()
                date = datetime.fromtimestamp(stat.st_mtime).replace(microsecond=0)
                files.append(CardFile(str(path), path.name, stat.st_size, date))
        return files

    def has_changed(self) -> bool:
        """Ask the card whether its content changed since the last call.

        Returns:
            True if it did or if unclear; always False for a folder (only
            listed on full rescans).
        """
        if self.is_folder:
            return False
        try:
            with self._lock:
                response = requests.get(f"{self.address.base_url}/command.cgi",
                                        params={"op": 102}, timeout=3)
            return response.text.strip() != "0"
        except requests.RequestException:
            return True

    def download(self, card_file: CardFile, destination: Path) -> None:
        """Copy a photo to `destination` (through a .part file).

        Args:
            card_file: The photo.
            destination: The file to write.

        Raises:
            requests.RequestException: If the transfer fails.
            OSError: If the local file cannot be written.
        """
        tmp_path = destination.with_name(destination.name + ".part")
        if self.is_folder:
            shutil.copy2(card_file.path, tmp_path)
        else:
            with self._lock:
                with requests.get(f"{self.address.base_url}{card_file.path}",
                                  stream=True, timeout=30) as response:
                    response.raise_for_status()
                    with open(tmp_path, "wb") as out:
                        for chunk in response.iter_content(chunk_size=64 * 1024):
                            out.write(chunk)
        tmp_path.replace(destination)

    def delete(self, card_file: CardFile) -> None:
        """Delete a photo from the card (needs UPLOAD=1 in its SD_WLAN/CONFIG).

        Args:
            card_file: The photo.

        Raises:
            CameraError: If the card refuses the deletion.
            requests.RequestException: If the card does not answer.
        """
        if self.is_folder:
            logging.info("Camera source folder: simulated deletion of %s", card_file.path)
            self.folder_deleted.add(card_file.path)
            return
        with self._lock:
            response = requests.get(f"{self.address.base_url}/upload.cgi",
                                    params={"DEL": card_file.path}, timeout=10)
        response.raise_for_status()
        if "SUCCESS" not in response.text.upper():
            raise CameraError(f"card refused deletion: {response.text.strip()!r}")

    def thumbnail(self, card_file: CardFile) -> bytes | None:
        """The photo's JPEG thumbnail from the card; a folder's file itself.

        Args:
            card_file: The photo.

        Returns:
            The bytes, or None if the card has no thumbnail for this file.

        Raises:
            requests.RequestException: If the card does not answer.
            OSError: If the folder file cannot be read.
        """
        if self.is_folder:
            return Path(card_file.path).read_bytes()
        if not card_file.has_card_thumbnail:
            return None
        with self._lock:
            response = requests.get(f"{self.address.base_url}/thumbnail.cgi?{card_file.path}",
                                    timeout=10)
        response.raise_for_status()
        return response.content


# ── Copy to the copy folder ─────────────────────────────────────────────────

def is_copy_of(path: Path, card_file: CardFile) -> bool:
    """Whether the file at `path` is the copy of `card_file`.

    Same size, and the copy is not older than the photo: a copy is always
    made after the shot, while a photo reusing an old number (the camera
    numbering restarted) was shot after the old photo was copied. Without a
    card date, the size alone decides.

    Args:
        path: A file of the copy folder.
        card_file: The photo.

    Returns:
        False if the file does not exist or is a different photo.
    """
    try:
        stat = path.stat()
    except OSError:
        return False
    if stat.st_size != card_file.size:
        return False
    if card_file.date is None:
        return True
    return stat.st_mtime >= card_file.date.timestamp() - COPY_DATE_TOLERANCE_SECONDS


def stamp_copy(path: Path, card_file: CardFile) -> None:
    """Date a fresh copy no earlier than its photo, whatever the clocks say.

    The copy folder's clock (e.g. the NAS behind N:) may run behind the
    camera's: without this, a real copy could look older than its photo and
    be copied again on every rescan.

    Args:
        path: The fresh copy.
        card_file: The photo it copies.

    Raises:
        OSError: If the date cannot be set.
    """
    when = time.time()
    if card_file.date is not None:
        when = max(when, card_file.date.timestamp())
    os.utime(path, (when, when))


def copy_destination(card_file: CardFile, copy_dir: Path) -> Path:
    """Where a photo is (or will be) copied in the copy folder.

    The file keeps its name. If a different file already has that name (the
    camera numbering restarted), the photo's date is added to the name.

    Args:
        card_file: The photo.
        copy_dir: The copy folder.

    Returns:
        The destination path.
    """
    destination = copy_dir / card_file.name
    if not destination.exists() or is_copy_of(destination, card_file):
        return destination
    stamp = card_file.date.strftime("%Y%m%d_%H%M%S") if card_file.date else str(card_file.size)
    return copy_dir / f"{Path(card_file.name).stem}_{stamp}{Path(card_file.name).suffix}"


def is_copied(card_file: CardFile, copy_dir: Path) -> bool:
    """Whether the photo is already in the copy folder (see is_copy_of).

    Args:
        card_file: The photo.
        copy_dir: The copy folder.

    Returns:
        True if copied.
    """
    return is_copy_of(copy_destination(card_file, copy_dir), card_file)


def copy_new_files(source: PhotoSource, files: list[CardFile], copy_dir: Path,
                   stop_event: threading.Event | None = None,
                   on_copied=None) -> tuple[int, list[str]]:
    """Copy into the copy folder every photo not already there.

    Args:
        source: Where the photos are read.
        files: The photos.
        copy_dir: The copy folder (created if needed).
        stop_event: Stops the copy early when set.
        on_copied: No-arg callable run after each photo copied.

    Returns:
        The number of photos copied, and the names of those that failed.

    Raises:
        OSError: If the copy folder is not absolute here or cannot be created.
    """
    if not copy_dir.is_absolute():
        # e.g. N:\Photos on a non-Windows machine: never write next to the code.
        raise OSError(f"copy folder is not an absolute path here: {copy_dir}")
    copy_dir.mkdir(parents=True, exist_ok=True)
    copied, errors = 0, []
    for index, card_file in enumerate(files):
        if stop_event is not None and stop_event.is_set():
            break
        if is_copied(card_file, copy_dir):
            continue
        destination = copy_destination(card_file, copy_dir)
        try:
            source.download(card_file, destination)
            stamp_copy(destination, card_file)
            copied += 1
            logging.info("Camera: copied %s to %s", card_file.path, destination)
            if on_copied is not None:
                on_copied()
        except (OSError, requests.RequestException) as exc:
            # requests' errors are OSErrors too: tell them from a local write error.
            if isinstance(exc, requests.RequestException) and source.switched_off(stop_event):
                logging.info("Camera: card switched off during the copy, %d photo(s) left "
                             "for when it is back", len(files) - index)
                break
            logging.error("Camera: copy of %s failed: %s", card_file.path, exc)
            errors.append(card_file.name)
    return copied, errors
