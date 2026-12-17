# SPDX-License-Identifier: AGPL-3.0-or-later
"""
brick.py

The camera brick: follows the camera's Wi-Fi SD card (or a folder in its
place), copies every new photo into the copy folder, and offers the photos
to CaBO as DUL records (`device`, `media_file`) with their actions (delete,
empty the card, read again).

A background watcher checks the source. While it is reachable, the watcher
keeps the list of its photos up to date and copies the new ones. Reads
answer from that snapshot, without touching the card.

Each check wakes the camera's Wi-Fi card: to save the camera's battery, the
watcher checks every POLL_INTERVAL (5 s), every PAGE_POLL_INTERVAL (2.5 s)
while a Photos page of CaBO is open, and every CAPTURE_POLL_INTERVAL
(0.2 s) only while a gallery is being taken (CaBO tells it: the
device.watch action). The full list of photos is read when the card is
detected, then only when the card says its content changed (or after a
deletion, or a change of source); while a gallery is being taken it is also
read every FULL_RESCAN_INTERVAL even without that flag.

Moved from CaBO's camera_services, behaviour unchanged; what was CaBO's page
state (a version number bumped at each change, the copy status) is given in
the device record's `extra`.
"""
import hashlib
import logging
import mimetypes
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

from cabolang import (
    ActionRequest,
    ActionResult,
    ActionSpec,
    Choice,
    ConfigField,
    ConfigFieldType,
    DulRecord,
    Freshness,
    Health,
    HealthStatus,
    KindSupport,
    Outcome,
)
from cabolang.kinds import Device, DeviceKind, DeviceStatus, MediaFile, MediaKind

from ..base import Brick, ConfigError
from .source import (
    RAW_EXTENSIONS,
    VIDEO_EXTENSIONS,
    CameraError,
    CardFile,
    PhotoSource,
    SourceAddress,
    copy_destination,
    copy_new_files,
    is_absolute,
    is_copied,
    parse_card_address,
)

BRICK_ID = "camera"
DEVICE_ID = "camera"

SOURCE_CARD = "card"
SOURCE_FOLDER = "folder"
DEFAULT_ADDRESS = "192.168.240.50"
DEFAULT_COPY_DIR = r"N:\Photos"

# Seconds between two "has the card changed?" checks: each one wakes the card's
# Wi-Fi, so the camera's battery decides how often (see the module docstring).
POLL_INTERVAL = 5.0  # by default
PAGE_POLL_INTERVAL = 2.5  # while a Photos page is open
CAPTURE_POLL_INTERVAL = 0.2  # only while a gallery is being taken
# Seconds, forced full listing even without the change flag: only while a gallery
# is being taken (a source folder, which has no flag and no battery: always).
FULL_RESCAN_INTERVAL = 5.0
OFFLINE_RETRY_INTERVAL = 5.0  # seconds between two checks while the card is off
# Activities CaBO reports (device.watch), and how long one lasts without news:
# CaBO reports it while its page asks for the camera's state.
ACTIVITY_PAGE = "page"
ACTIVITY_CAPTURE = "capture"
ACTIVITY_TIMEOUT = 10.0
# Seconds before retrying after an unexpected error in the watcher.
UNEXPECTED_ERROR_RETRY_SECONDS = 60
THUMBNAIL_CACHE_SIZE = 2000
# Why device.clear sent nothing, in its result's data["reason"].
REASON_OFFLINE = "offline"
REASON_COPY_FOLDER = "copy_folder"

MEDIA_FIELDS = ["source", "name", "path", "taken_at", "size", "media_kind",
                "has_thumbnail", "copied"]
DEVICE_FIELDS = ["label", "device_kind", "status", "last_seen", "config_summary"]


def media_file_id(card_file: CardFile) -> str:
    """Return a photo's DUL id: stable while the file is the same.

    A camera restarting its numbering reuses paths: the size and date tell
    the photos apart, so a new photo never takes an old one's id.

    Args:
        card_file: The photo.

    Returns:
        16 hexadecimal characters.
    """
    date = card_file.date.isoformat() if card_file.date else ""
    key = f"{card_file.path}|{card_file.size}|{date}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def _media_kind(name: str) -> MediaKind:
    lower = name.lower()
    if lower.endswith(VIDEO_EXTENSIONS):
        return MediaKind.VIDEO
    if lower.endswith(RAW_EXTENSIONS):
        return MediaKind.RAW
    return MediaKind.IMAGE


def _media_type(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _sorted(files: list[CardFile]) -> list[CardFile]:
    """Newest first."""
    return sorted(files, key=lambda f: (f.date or datetime.min, f.name), reverse=True)


class _State:
    """Last known state of the source, shared by the watcher and the reads.

    `version` goes up at each change CaBO's page shows, so the page can ask
    often and cheaply whether it has anything to redraw.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.online = False
        self.files: list[CardFile] = []
        self.last_check: datetime | None = None
        self.copy_error = ""
        self.copy_failures: list[str] = []
        self.last_copy_count = 0
        self.last_copy_at: datetime | None = None
        self.copying = False
        self.rescan = threading.Event()
        self.version = 0

    def update(self, **fields) -> None:
        """Set some fields, bumping `version` if any value changed. Hold `lock`."""
        changed = False
        for name, value in fields.items():
            if getattr(self, name) != value:
                setattr(self, name, value)
                changed = True
        if changed:
            self.version += 1

    def bump(self) -> None:
        """Mark the state as changed (e.g. a photo was just copied)."""
        with self.lock:
            self.version += 1


class CameraBrick(Brick):
    """The camera: its Wi-Fi SD card, or a folder read in its place."""

    brick_id = BRICK_ID

    def __init__(self) -> None:
        """Create the brick on its default settings (not started)."""
        self._settings: dict[str, Any] = {}
        self._source = PhotoSource(parse_card_address(DEFAULT_ADDRESS))
        self._copy_dir = DEFAULT_COPY_DIR
        self._state = _State()
        # Every photo listed since the start, by id: still found after the card
        # goes offline (e.g. to send a gallery from the copies).
        self._known: dict[str, CardFile] = {}
        self._thumbnails: dict[str, bytes | None] = {}
        self._stop: threading.Event | None = None
        # Cuts the watcher's wait short: a new source, a rescan or a faster
        # activity is looked at right away, even while the card is offline.
        self._wake = threading.Event()
        # Activity -> time.monotonic() it was last reported (note_activity).
        self._activity: dict[str, float] = {}
        self._activity_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.configure({})

    # ── Description ─────────────────────────────────────────────────────────

    def provides(self) -> dict[str, KindSupport]:
        """Return the DUL types it provides."""
        return {
            "device": KindSupport(fields=DEVICE_FIELDS, freshness=Freshness.LIVE),
            "media_file": KindSupport(fields=MEDIA_FIELDS, freshness=Freshness.LIVE),
        }

    def actions(self) -> list[ActionSpec]:
        """Return the actions it can do."""
        return [
            ActionSpec(name="media_file.read", label="Lire une photo ou sa miniature",
                       params=[ConfigField(key="thumbnail", label="Miniature",
                                           type=ConfigFieldType.BOOL, default=False)],
                       idempotent=True),
            ActionSpec(name="media_file.delete", label="Supprimer des photos de la carte",
                       params=[ConfigField(key="ids", label="Photos", type=ConfigFieldType.LIST,
                                           required=True)]),
            ActionSpec(name="device.clear", label="Vider la carte (photos déjà copiées)"),
            ActionSpec(name="device.refresh", label="Relire la carte", idempotent=True),
            ActionSpec(name="device.watch",
                       label="Suivre l'appareil de plus près (page ouverte, prise de vues)",
                       params=[ConfigField(
                           key="activity", label="Activité", type=ConfigFieldType.CHOICE,
                           default=ACTIVITY_PAGE,
                           choices=[Choice(value=ACTIVITY_PAGE, label="Page Photos ouverte"),
                                    Choice(value=ACTIVITY_CAPTURE,
                                           label="Galerie en cours de prise")])],
                       idempotent=True),
        ]

    def config_schema(self) -> list[ConfigField]:
        """Return the settings CaBO must show for it."""
        return [
            ConfigField(key="photo_source", label="Source des photos",
                        type=ConfigFieldType.CHOICE, required=True, default=SOURCE_CARD,
                        choices=[Choice(value=SOURCE_CARD, label="Carte Wi-Fi de l'appareil"),
                                 Choice(value=SOURCE_FOLDER, label="Dossier local ou réseau")]),
            ConfigField(key="photo_address", label="Adresse de la carte",
                        type=ConfigFieldType.HOST, default=DEFAULT_ADDRESS,
                        help="Adresse IP ou nom, avec le port si besoin (ex. 192.168.240.50)",
                        show_if={"photo_source": SOURCE_CARD}),
            ConfigField(key="photo_folder", label="Dossier des photos",
                        type=ConfigFieldType.FOLDER,
                        help="Lu à la place de la carte ; ses fichiers ne sont jamais supprimés",
                        show_if={"photo_source": SOURCE_FOLDER}),
            ConfigField(key="copy_folder", label="Dossier de copie",
                        type=ConfigFieldType.FOLDER, required=True, default=DEFAULT_COPY_DIR,
                        help="Chaque nouvelle photo y est copiée automatiquement"),
        ]

    # ── Settings ────────────────────────────────────────────────────────────

    def configure(self, values: dict[str, Any], from_user: bool = False) -> dict[str, Any]:
        """Check and apply settings; switching the source lists it again.

        Args:
            values: photo_source, photo_address, photo_folder, copy_folder;
                missing ones take their default.
            from_user: When True, the copy folder is created if missing (as
                CaBO did), and refused if it cannot be.

        Returns:
            The settings as applied.

        Raises:
            ConfigError: If a value is refused (message in French).
        """
        source_kind = str(values.get("photo_source") or SOURCE_CARD)
        address_text = str(values.get("photo_address") or DEFAULT_ADDRESS).strip()
        folder = str(values.get("photo_folder") or "").strip()
        copy_dir = str(values.get("copy_folder") or DEFAULT_COPY_DIR).strip()
        if source_kind == SOURCE_CARD:
            try:
                address = parse_card_address(address_text)
            except ValueError as exc:
                raise ConfigError(f"Adresse de la carte invalide : {address_text}") from exc
            address_text = address.label
        elif source_kind == SOURCE_FOLDER:
            if not is_absolute(folder):
                raise ConfigError("Le dossier des photos doit être un chemin complet "
                                  "(ex. D:\\Photos test).")
            if not Path(folder).is_dir():
                raise ConfigError(f"Dossier des photos introuvable : {folder}")
            address = SourceAddress(folder=folder)
        else:
            raise ConfigError(f"Source des photos inconnue : {source_kind}")
        if not is_absolute(copy_dir):
            raise ConfigError("Le dossier de copie doit être un chemin complet (ex. N:\\Photos).")
        if from_user:
            try:
                Path(copy_dir).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logging.error("Camera: cannot create copy folder %s: %s", copy_dir, exc)
                raise ConfigError(
                    f"Impossible de créer ou d'utiliser ce dossier : {copy_dir}") from exc
        applied = {"photo_source": source_kind, "photo_address": address_text,
                   "photo_folder": folder, "copy_folder": copy_dir}
        self._copy_dir = copy_dir
        self._set_source(address)
        self._settings = applied
        logging.info("Camera: settings applied (source %s, copy to %s)", address.label, copy_dir)
        return applied

    def settings(self) -> dict[str, Any]:
        """Return the settings in use."""
        return dict(self._settings)

    def _set_source(self, address: SourceAddress) -> None:
        """Switch to another source: forget the previous one's photos and list again."""
        if address == self._source.address:
            return
        with self._state.lock:
            self._source = PhotoSource(address)
            self._known.clear()
            self._thumbnails.clear()
            self._state.update(files=[], online=False)
        self._state.rescan.set()
        self._wake.set()

    # ── Check rhythm (camera battery) ───────────────────────────────────────

    def note_activity(self, activity: str) -> None:
        """Record that a page is open (ACTIVITY_PAGE) or a gallery being taken (ACTIVITY_CAPTURE).

        The watcher checks the source faster for ACTIVITY_TIMEOUT seconds; when
        the activity makes it check faster than now, it does at once.

        Args:
            activity: ACTIVITY_PAGE or ACTIVITY_CAPTURE; anything else counts as a page.
        """
        activity = ACTIVITY_CAPTURE if activity == ACTIVITY_CAPTURE else ACTIVITY_PAGE
        before = self.poll_interval()
        with self._activity_lock:
            self._activity[activity] = time.monotonic()
        if self.poll_interval() < before:
            self._wake.set()

    def _is_active(self, activity: str) -> bool:
        """Whether `activity` was reported less than ACTIVITY_TIMEOUT seconds ago."""
        with self._activity_lock:
            seen = self._activity.get(activity)
        return seen is not None and time.monotonic() - seen < ACTIVITY_TIMEOUT

    def poll_interval(self) -> float:
        """Seconds until the next check of the source, from CaBO's activity."""
        if self._is_active(ACTIVITY_CAPTURE):
            return CAPTURE_POLL_INTERVAL
        if self._is_active(ACTIVITY_PAGE):
            return PAGE_POLL_INTERVAL
        return POLL_INTERVAL

    # ── Watcher ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        """Start the background watcher (once)."""
        if self._thread is not None:
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._watch_loop, args=(self._stop,),
                                        daemon=True, name="camera-watcher")
        self._thread.start()
        logging.info("Camera watcher started on %s", self._source.address.label)

    def stop(self) -> None:
        """Stop the background watcher."""
        if self._stop is not None:
            self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._thread = None

    def _watch_loop(self, stop_event: threading.Event) -> None:
        """Follow the source and copy its new photos; no error stops it."""
        last_scan = 0.0
        failure = None  # the unexpected error of the previous step, if any
        while not stop_event.is_set():
            try:
                last_scan, delay = self._watch_step(stop_event, last_scan)
            except Exception as exc:  # noqa: BLE001 - the watcher must never die
                signature = f"{type(exc).__name__}: {exc}"
                if signature != failure:
                    logging.exception("Camera watcher: unexpected error, retrying in %d s",
                                      UNEXPECTED_ERROR_RETRY_SECONDS)
                failure = signature
                with self._state.lock:
                    self._state.update(copying=False)
                stop_event.wait(UNEXPECTED_ERROR_RETRY_SECONDS)
                continue
            if failure is not None:
                logging.info("Camera watcher recovered")
                failure = None
            self._wake.wait(delay)
            self._wake.clear()

    def _watch_step(self, stop_event: threading.Event, last_scan: float) -> tuple[float, float]:
        """One pass of the watcher: returns the new last_scan and the next delay."""
        source = self._source
        if not source.is_reachable():
            with self._state.lock:
                if self._state.online:
                    logging.info("Camera card went offline")
                self._state.update(online=False, files=[])
                self._state.last_check = datetime.now()
            # The camera is off: no battery to save, but no need to check faster than now.
            return last_scan, min(OFFLINE_RETRY_INTERVAL, self.poll_interval())
        with self._state.lock:
            was_online = self._state.online
        now = time.monotonic()
        forced = ((source.is_folder or self._is_active(ACTIVITY_CAPTURE))
                  and now - last_scan >= FULL_RESCAN_INTERVAL)
        if (not was_online or self._state.rescan.is_set() or forced
                or source.has_changed()):
            if not was_online:
                logging.info("Camera card is online")
            self._state.rescan.clear()
            last_scan = now
            try:
                self._refresh_and_copy(source, stop_event)
            except (OSError, requests.RequestException) as exc:
                self._on_listing_failure(source, exc, stop_event)
        return last_scan, self.poll_interval()

    def _refresh_and_copy(self, source: PhotoSource, stop_event: threading.Event) -> None:
        """List the source, store the list, then copy the new photos."""
        files = _sorted(source.list_files())
        with self._state.lock:
            if self._source is not source:
                return  # the source changed meanwhile: these photos are not its own
            self._known.update((media_file_id(f), f) for f in files)
            self._state.last_check = datetime.now()
            self._state.update(files=files, online=True)
        copy_dir = Path(self._copy_dir)
        to_copy = [f for f in files if not is_copied(f, copy_dir)] \
            if copy_dir.is_absolute() else []
        if to_copy:
            with self._state.lock:
                self._state.update(copying=True)
        try:
            copied, errors = copy_new_files(source, to_copy, copy_dir, stop_event,
                                            on_copied=self._state.bump)
            copy_error = ""
        except OSError as exc:
            logging.error("Camera: copy folder %s unavailable: %s", copy_dir, exc)
            copied, errors = 0, []
            copy_error = f"Dossier de copie inaccessible : {copy_dir}"
        with self._state.lock:
            self._state.update(copying=False, copy_error=copy_error, copy_failures=errors)
            if copied:
                self._state.update(last_copy_count=copied, last_copy_at=datetime.now())

    def _on_listing_failure(self, source: PhotoSource, exc: OSError,
                            stop_event: threading.Event | None = None) -> None:
        """The source could not be listed: offline if just switched off, else an error.

        Switching the camera off often cuts the card between the reachability
        check and the listing: that is no error, the card just went offline.
        """
        if isinstance(exc, requests.RequestException) and source.switched_off(stop_event):
            with self._state.lock:
                if self._state.online:
                    logging.info("Camera card went offline")
                self._state.update(online=False, files=[], copying=False)
                self._state.last_check = datetime.now()
            return
        logging.error("Camera: cannot list the card: %s", exc)
        with self._state.lock:
            self._state.update(copying=False)

    def request_rescan(self) -> None:
        """Ask the watcher to list the source again right away."""
        self._state.bump()
        self._state.rescan.set()
        self._wake.set()

    # ── Reads ───────────────────────────────────────────────────────────────

    def health(self) -> Health:
        """Return its current state, for CaBO."""
        with self._state.lock:
            online, copy_error = self._state.online, self._state.copy_error
        if not online:
            message = ("Dossier des photos introuvable" if self._source.is_folder
                       else "Appareil photo hors ligne")
            return Health(status=HealthStatus.WARNING, message=message)
        if copy_error:
            return Health(status=HealthStatus.WARNING, message=copy_error)
        return Health(status=HealthStatus.OK)

    def read(self, kind: str, filters: dict[str, str]) -> list[DulRecord]:
        """Return the device, or the photos currently on the source.

        Args:
            kind: "device" or "media_file".
            filters: None is used.

        Returns:
            The records (empty for another type).
        """
        if kind == "device":
            return [self._device()]
        if kind == "media_file":
            with self._state.lock:
                files = list(self._state.files)
            copy_dir = Path(self._copy_dir)
            return [self._media_file(f, copy_dir) for f in files]
        return []

    def _device(self) -> Device:
        address = self._source.address
        with self._state.lock:
            state = self._state
            extra = {
                "version": state.version,
                "folder_mode": address.is_folder,
                "copy_dir": self._copy_dir,
                "copying": state.copying,
                "copy_error": state.copy_error,
                "copy_failures": list(state.copy_failures),
                "last_copy_count": state.last_copy_count,
                "last_copy_at": state.last_copy_at.astimezone().isoformat()
                if state.last_copy_at else None,
                "checked_at": state.last_check.astimezone().isoformat()
                if state.last_check else None,
            }
            online, last_check = state.online, state.last_check
        return Device(
            id=DEVICE_ID,
            label="Dossier photos" if address.is_folder else "Appareil photo",
            device_kind=DeviceKind.FOLDER if address.is_folder else DeviceKind.CAMERA,
            status=DeviceStatus.ONLINE if online else DeviceStatus.OFFLINE,
            last_seen=last_check.astimezone() if online and last_check else None,
            config_summary=address.label,
            extra=extra,
        )

    def _media_file(self, card_file: CardFile, copy_dir: Path) -> MediaFile:
        return MediaFile(
            id=media_file_id(card_file),
            source=DEVICE_ID,
            name=card_file.name,
            path=card_file.path,
            taken_at=card_file.date.astimezone() if card_file.date else None,
            size=card_file.size,
            media_kind=_media_kind(card_file.name),
            has_thumbnail=card_file.has_card_thumbnail or self._source.is_folder,
            copied=copy_dir.is_absolute() and is_copied(card_file, copy_dir),
        )

    def _find_known(self, record_id: str) -> CardFile | None:
        """A photo listed since the start, by id: only those are ever sent to the card."""
        with self._state.lock:
            return self._known.get(record_id)

    def content(self, kind: str, record_id: str, thumbnail: bool,
                local_only: bool = False) -> tuple[bytes, str] | None:
        """Return a photo's bytes, or its thumbnail.

        The full photo is read from its copy when copied (faster than over
        Wi-Fi), else from the source.

        Args:
            kind: Must be "media_file".
            record_id: The photo's id, as listed.
            thumbnail: Whether the thumbnail is wanted.
            local_only: Only from its copy: None while it is not copied yet.

        Returns:
            (bytes, media type), or None if the photo is unknown, has no
            thumbnail, or cannot be read.
        """
        card_file = self._find_known(record_id) if kind == "media_file" else None
        if card_file is None:
            return None
        if thumbnail:
            data = self._thumbnail(record_id, card_file)
            return (data, _media_type(card_file.name)) if data is not None else None
        if local_only:
            copy_dir = Path(self._copy_dir)
            if not (copy_dir.is_absolute() and is_copied(card_file, copy_dir)):
                return None
        try:
            return self._read_photo(card_file), _media_type(card_file.name)
        except (OSError, requests.RequestException) as exc:
            logging.error("Camera: cannot read %s: %s", card_file.path, exc)
            return None

    def _thumbnail(self, record_id: str, card_file: CardFile) -> bytes | None:
        if record_id in self._thumbnails:
            return self._thumbnails[record_id]
        try:
            data = self._source.thumbnail(card_file)
        except requests.RequestException as exc:
            logging.warning("Camera: no thumbnail for %s: %s", card_file.path, exc)
            return None  # not cached: may work on the next try
        except OSError as exc:
            logging.warning("Camera: no thumbnail for %s: %s", card_file.path, exc)
            data = None
        if len(self._thumbnails) >= THUMBNAIL_CACHE_SIZE:
            self._thumbnails.clear()
        self._thumbnails[record_id] = data
        return data

    def _read_photo(self, card_file: CardFile) -> bytes:
        copy_dir = Path(self._copy_dir)
        if copy_dir.is_absolute() and is_copied(card_file, copy_dir):
            return copy_destination(card_file, copy_dir).read_bytes()
        with tempfile.TemporaryDirectory(prefix="cabome_camera_") as work_dir:
            destination = Path(work_dir) / card_file.name
            self._source.download(card_file, destination)
            return destination.read_bytes()

    # ── Actions ─────────────────────────────────────────────────────────────

    def do(self, request: ActionRequest) -> ActionResult:
        """Do one of its actions.

        Args:
            request: media_file.delete (params: ids), device.clear,
                device.refresh or device.watch (params: activity).
                media_file.read goes through content().

        Returns:
            What happened.
        """
        if request.action == "media_file.delete":
            return self._delete(request.params.get("ids") or [])
        if request.action == "device.clear":
            return self._clear()
        if request.action == "device.refresh":
            self.request_rescan()
            return ActionResult(outcome=Outcome.DONE)
        if request.action == "device.watch":
            self.note_activity(str(request.params.get("activity") or ""))
            return ActionResult(outcome=Outcome.DONE)
        return ActionResult(outcome=Outcome.NOT_SENT,
                            message=f"Action non prise en charge : {request.action}")

    def _delete(self, ids: list[str]) -> ActionResult:
        files = [self._find_known(str(record_id)) for record_id in ids]
        if not ids or any(f is None for f in files):
            return ActionResult(outcome=Outcome.NOT_SENT, message="Photo inconnue")
        deleted, errors = self._delete_files(files)
        message = f"{len(errors)} photo(s) non supprimée(s)" if errors else ""
        return ActionResult(outcome=Outcome.DONE, message=message,
                            data={"deleted": deleted, "errors": errors})

    def _delete_files(self, files: list[CardFile]) -> tuple[int, list[str]]:
        gone, errors = set(), []
        for card_file in files:
            try:
                self._source.delete(card_file)
                gone.add(card_file.path)
                logging.info("Camera: deleted %s", card_file.path)
            except (CameraError, requests.RequestException) as exc:
                logging.error("Camera: deletion of %s failed: %s", card_file.path, exc)
                errors.append(card_file.name)
        with self._state.lock:
            self._state.update(files=[f for f in self._state.files if f.path not in gone])
        self.request_rescan()
        return len(gone), errors

    def _clear(self) -> ActionResult:
        """Delete every photo of the card, once safely copied.

        The new photos are copied first; a photo still not in the copy folder
        afterwards is kept on the card.
        """
        source = self._source
        if not source.is_reachable():
            return ActionResult(outcome=Outcome.NOT_SENT, message="Appareil photo hors ligne",
                                data={"reason": REASON_OFFLINE})
        try:
            files = source.list_files()
        except (OSError, requests.RequestException) as exc:
            logging.error("Camera: cannot list the card: %s", exc)
            return ActionResult(outcome=Outcome.NOT_SENT,
                                message="Impossible de lire la carte",
                                data={"reason": REASON_OFFLINE})
        copy_dir = Path(self._copy_dir)
        try:
            copy_new_files(source, files, copy_dir)
        except OSError as exc:
            logging.error("Camera: copy folder %s unavailable: %s", copy_dir, exc)
            return ActionResult(outcome=Outcome.NOT_SENT,
                                message=f"Dossier de copie inaccessible : {copy_dir}",
                                data={"reason": REASON_COPY_FOLDER})
        safe = [f for f in files if is_copied(f, copy_dir)]
        kept = [f.name for f in files if f not in safe]
        with self._state.lock:
            self._known.update((media_file_id(f), f) for f in files)
            self._state.update(files=_sorted(files))
        deleted, errors = self._delete_files(safe)
        logging.info("Camera: card emptied (%d deleted, %d kept)", deleted, len(kept))
        return ActionResult(outcome=Outcome.DONE,
                            data={"deleted": deleted, "kept": kept, "errors": errors})
