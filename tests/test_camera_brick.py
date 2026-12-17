# SPDX-License-Identifier: AGPL-3.0-or-later
"""
test_camera_brick.py

Tests of the camera brick: settings, watcher, DUL records, contents and
actions.
"""
import threading
from types import SimpleNamespace

import pytest
import requests

from cabolang import ActionRequest, HealthStatus, Manifest, Outcome
from cabolang.testing import check_records
from cabome.bricks import CameraBrick, ConfigError
from cabome.bricks.camera import brick as brick_module
from cabome.bricks.camera.source import CardFile, SourceAddress

from .conftest import refresh, write_photo


def _manifest_of(brick: CameraBrick) -> Manifest:
    return Manifest(connector_id="cabome", label="CaBOme", category="local",
                    version="0.1.0", dul_version="0.1.0", provides=brick.provides())


# ── Settings ────────────────────────────────────────────────────────────────

def test_defaults_are_the_card_and_n_photos():
    brick = CameraBrick()
    assert brick.settings() == {"photo_source": "card", "photo_address": "192.168.240.50",
                                "photo_folder": "", "copy_folder": r"N:\Photos"}


def test_card_address_is_normalised():
    applied = CameraBrick().configure({"photo_address": "http://flashair:8080/"})
    assert applied["photo_address"] == "flashair:8080"


@pytest.mark.parametrize("values, message", [
    ({"photo_address": "bad host!"}, "Adresse de la carte invalide"),
    ({"photo_source": "folder", "photo_folder": "relative"}, "chemin complet"),
    ({"photo_source": "folder", "photo_folder": "Z:\\nowhere\\at\\all"}, "introuvable"),
    ({"photo_source": "usb"}, "Source des photos inconnue"),
    ({"copy_folder": "copies"}, "dossier de copie"),
])
def test_refused_settings_change_nothing(values, message):
    brick = CameraBrick()
    before = brick.settings()
    with pytest.raises(ConfigError, match=message):
        brick.configure(values)
    assert brick.settings() == before


def test_switching_source_forgets_the_previous_photos(camera, tmp_path):
    refresh(camera)
    assert camera.read("media_file", {})
    other = tmp_path / "other"
    other.mkdir()
    camera.configure({**camera.settings(), "photo_folder": str(other)})
    assert camera.read("media_file", {}) == []


# ── Watcher ─────────────────────────────────────────────────────────────────

def test_refresh_lists_copies_and_bumps_version(camera, copy_dir):
    start = camera._state.version
    refresh(camera)
    photos = camera.read("media_file", {})
    assert [p.name for p in photos] == ["PICT0002.JPG", "PICT0001.JPG"]  # newest first
    assert all(p.copied for p in photos)
    assert (copy_dir / "PICT0001.JPG").exists()
    device = camera.read("device", {})[0]
    assert device.extra["version"] >= start + 3  # online + one bump per copied photo
    assert device.extra["last_copy_count"] == 2


def test_watcher_survives_unexpected_errors(camera, monkeypatch, caplog):
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        camera._stop.set()
        return 0.0, 0.0

    monkeypatch.setattr(camera, "_watch_step", flaky)
    camera._stop = threading.Event()
    camera._watch_loop(camera._stop)
    assert len(calls) == 2
    assert "unexpected error" in caplog.text and "recovered" in caplog.text


def test_listing_cut_by_a_switch_off_is_not_an_error(monkeypatch, caplog):
    brick = CameraBrick()
    brick._state.online = True
    monkeypatch.setattr(brick._source, "is_reachable", lambda: False)
    brick._on_listing_failure(brick._source, requests.Timeout("cut"))
    assert brick._state.online is False
    assert "went offline" in caplog.text and "cannot list" not in caplog.text


def test_listing_failure_with_the_card_still_there_is_an_error(monkeypatch, caplog):
    brick = CameraBrick()
    monkeypatch.setattr(brick._source, "is_reachable", lambda: True)
    brick._on_listing_failure(brick._source, requests.Timeout("cut"))
    assert "cannot list the card" in caplog.text


def test_watch_step_marks_an_unreachable_card_offline(monkeypatch):
    brick = CameraBrick()
    brick._state.online = True
    monkeypatch.setattr(brick._source, "is_reachable", lambda: False)
    brick._watch_step(threading.Event(), 0.0)
    assert brick.read("device", {})[0].status.value == "offline"
    assert brick.health().message == "Appareil photo hors ligne"


# ── Check rhythm (camera battery) ───────────────────────────────────────────

@pytest.fixture
def clock(monkeypatch) -> dict:
    """A clock the test moves, in place of the brick's time.monotonic."""
    now = {"now": 1000.0}
    monkeypatch.setattr(brick_module, "time", SimpleNamespace(monotonic=lambda: now["now"]))
    return now


def test_poll_interval_follows_cabo_activity(clock):
    brick = CameraBrick()
    assert brick.poll_interval() == brick_module.POLL_INTERVAL == 5.0
    brick.note_activity("page")
    assert brick.poll_interval() == brick_module.PAGE_POLL_INTERVAL == 2.5
    brick.note_activity("capture")
    assert brick.poll_interval() == brick_module.CAPTURE_POLL_INTERVAL == 0.2
    clock["now"] += brick_module.ACTIVITY_TIMEOUT - 1
    brick.note_activity("page")  # the capture is not reported any more
    clock["now"] += 2
    assert brick.poll_interval() == brick_module.PAGE_POLL_INTERVAL
    clock["now"] += brick_module.ACTIVITY_TIMEOUT
    assert brick.poll_interval() == brick_module.POLL_INTERVAL


def test_unknown_activity_counts_as_a_page(clock):
    brick = CameraBrick()
    brick.note_activity("")
    assert brick.poll_interval() == brick_module.PAGE_POLL_INTERVAL


def test_a_faster_activity_wakes_the_watcher(clock):
    brick = CameraBrick()
    brick._wake.clear()
    brick.note_activity("page")
    assert brick._wake.is_set()
    brick._wake.clear()
    brick.note_activity("page")  # same rhythm: no need to wake it
    assert not brick._wake.is_set()
    brick.note_activity("capture")
    assert brick._wake.is_set()


class TestWatchStep:
    """Full listings of the card: at the detection, on its change flag, and while capturing."""

    @pytest.fixture
    def step(self, clock, monkeypatch) -> dict:
        brick = CameraBrick()  # the card, not a folder
        calls = {"brick": brick, "clock": clock, "listed": 0, "asked": 0, "changed": False}
        monkeypatch.setattr(brick._source, "is_reachable", lambda: True)

        def _changed():
            calls["asked"] += 1
            return calls["changed"]

        def _listed(source, stop_event):
            calls["listed"] += 1
            with brick._state.lock:
                brick._state.update(online=True)

        monkeypatch.setattr(brick._source, "has_changed", _changed)
        monkeypatch.setattr(brick, "_refresh_and_copy", _listed)
        brick._state.rescan.clear()
        return calls

    @staticmethod
    def _run(step, last_scan=0.0):
        return step["brick"]._watch_step(threading.Event(), last_scan)

    def test_listed_at_the_detection_only(self, step):
        last_scan, delay = self._run(step)
        assert step["listed"] == 1 and delay == brick_module.POLL_INTERVAL
        step["clock"]["now"] += 3600  # long after: still no full listing
        self._run(step, last_scan)
        assert step["listed"] == 1 and step["asked"] == 1

    def test_listed_when_the_card_changed(self, step):
        last_scan, _ = self._run(step)
        step["changed"] = True
        self._run(step, last_scan)
        assert step["listed"] == 2

    def test_listed_every_five_seconds_while_capturing(self, step):
        last_scan, _ = self._run(step)
        step["brick"].note_activity("capture")
        step["clock"]["now"] += 1
        last_scan, delay = self._run(step, last_scan)
        assert step["listed"] == 1 and delay == brick_module.CAPTURE_POLL_INTERVAL
        step["clock"]["now"] += brick_module.FULL_RESCAN_INTERVAL
        step["brick"].note_activity("capture")
        self._run(step, last_scan)
        assert step["listed"] == 2

    def test_page_open_checks_more_often_without_listing(self, step):
        last_scan, _ = self._run(step)
        step["clock"]["now"] += 60
        step["brick"].note_activity("page")
        _, delay = self._run(step, last_scan)
        assert step["listed"] == 1 and delay == brick_module.PAGE_POLL_INTERVAL

    def test_offline_retry_follows_the_activity(self, step, monkeypatch):
        monkeypatch.setattr(brick_module, "OFFLINE_RETRY_INTERVAL", 5.0)
        monkeypatch.setattr(step["brick"]._source, "is_reachable", lambda: False)
        assert self._run(step)[1] == brick_module.OFFLINE_RETRY_INTERVAL
        step["brick"].note_activity("capture")
        assert self._run(step)[1] == brick_module.CAPTURE_POLL_INTERVAL


def test_a_folder_is_listed_every_five_seconds(camera, clock, monkeypatch):
    listed = []
    monkeypatch.setattr(camera, "_refresh_and_copy",
                        lambda source, stop: listed.append(1) or camera._state.update(online=True))
    camera._state.rescan.clear()
    last_scan, _ = camera._watch_step(threading.Event(), 0.0)
    clock["now"] += brick_module.FULL_RESCAN_INTERVAL
    camera._watch_step(threading.Event(), last_scan)
    assert len(listed) == 2


def test_started_watcher_finds_the_photos(camera):
    camera.start()
    try:
        for _ in range(100):
            if camera.read("media_file", {}):
                break
            threading.Event().wait(0.05)
        assert len(camera.read("media_file", {})) == 2
    finally:
        camera.stop()


# ── DUL records ─────────────────────────────────────────────────────────────

def test_records_follow_dul_and_the_manifest(camera):
    refresh(camera)
    manifest = _manifest_of(camera)
    for kind in ("device", "media_file"):
        rows = [r.model_dump(mode="json") for r in camera.read(kind, {})]
        assert check_records(kind, rows, manifest) == []


def test_media_file_ids_are_stable_and_tell_recycled_numbers_apart():
    first = CardFile("/DCIM/P1.JPG", "P1.JPG", 10, None)
    same = CardFile("/DCIM/P1.JPG", "P1.JPG", 10, None)
    recycled = CardFile("/DCIM/P1.JPG", "P1.JPG", 12, None)
    assert brick_module.media_file_id(first) == brick_module.media_file_id(same)
    assert brick_module.media_file_id(first) != brick_module.media_file_id(recycled)


def test_folder_mode_shows_in_the_device(camera):
    refresh(camera)
    device = camera.read("device", {})[0]
    assert device.device_kind.value == "folder" and device.status.value == "online"
    assert device.extra["folder_mode"] is True
    assert camera.health().status is HealthStatus.OK


def test_unknown_kind_reads_nothing(camera):
    assert camera.read("appointment", {}) == []


# ── Contents ────────────────────────────────────────────────────────────────

def test_content_reads_the_photo_and_its_thumbnail(camera):
    refresh(camera)
    photo = next(p for p in camera.read("media_file", {}) if p.name == "PICT0001.JPG")
    assert camera.content("media_file", photo.id, thumbnail=False) == (b"first photo",
                                                                     "image/jpeg")
    assert camera.content("media_file", photo.id, thumbnail=True)[0] == b"first photo"


def test_content_prefers_the_copy(camera, copy_dir, photo_folder):
    refresh(camera)
    photo = next(p for p in camera.read("media_file", {}) if p.name == "PICT0002.JPG")
    (photo_folder / "DCIM" / "PICT0002.JPG").unlink()  # gone from the source
    assert camera.content("media_file", photo.id, thumbnail=False)[0] == b"second photo!"


def test_content_of_an_unknown_id_is_none(camera):
    assert camera.content("media_file", "0123456789abcdef", thumbnail=False) is None


# ── Actions ─────────────────────────────────────────────────────────────────

def test_delete_unknown_photo_sends_nothing(camera):
    result = camera.do(ActionRequest(action="media_file.delete", params={"ids": ["nope"]}))
    assert result.outcome is Outcome.NOT_SENT and result.message == "Photo inconnue"


def test_delete_in_folder_mode_is_simulated(camera, photo_folder):
    refresh(camera)
    photo = camera.read("media_file", {})[0]
    result = camera.do(ActionRequest(action="media_file.delete", params={"ids": [photo.id]}))
    assert result.ok and result.data == {"deleted": 1, "errors": []}
    assert photo.id not in [p.id for p in camera.read("media_file", {})]
    assert (photo_folder / "DCIM" / photo.name).exists()


def test_clear_deletes_only_copied_photos(camera, monkeypatch):
    real_download = camera._source.download

    def failing_download(card_file, destination):
        if card_file.name == "PICT0002.JPG":
            raise OSError("disk full")
        real_download(card_file, destination)

    monkeypatch.setattr(camera._source, "download", failing_download)
    result = camera.do(ActionRequest(action="device.clear"))
    assert result.ok
    assert result.data == {"deleted": 1, "kept": ["PICT0002.JPG"], "errors": []}


def test_clear_refuses_when_unreachable(monkeypatch):
    brick = CameraBrick()
    monkeypatch.setattr(brick._source, "is_reachable", lambda: False)
    result = brick.do(ActionRequest(action="device.clear"))
    assert result.outcome is Outcome.NOT_SENT and result.can_retry
    assert result.data == {"reason": "offline"}


def test_clear_with_copy_folder_unavailable_deletes_nothing(camera, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file")
    camera.configure({**camera.settings(), "copy_folder": str(blocker / "copies")})
    result = camera.do(ActionRequest(action="device.clear"))
    assert result.outcome is Outcome.NOT_SENT and result.data == {"reason": "copy_folder"}


def test_refresh_action_asks_for_a_rescan(camera):
    camera._state.rescan.clear()
    assert camera.do(ActionRequest(action="device.refresh")).ok
    assert camera._state.rescan.is_set()


def test_watch_action_speeds_up_the_checks(camera):
    assert camera.do(ActionRequest(action="device.watch",
                                   params={"activity": "capture"})).ok
    assert camera.poll_interval() == brick_module.CAPTURE_POLL_INTERVAL


def test_watch_action_is_in_the_manifest(camera):
    [watch] = [a for a in camera.actions() if a.name == "device.watch"]
    assert watch.idempotent and [p.key for p in watch.params] == ["activity"]


def test_unknown_action_is_not_sent(camera):
    assert camera.do(ActionRequest(action="document.print")).outcome is Outcome.NOT_SENT


def test_copy_error_shows_in_health(camera, tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a folder")
    camera.configure({**camera.settings(), "copy_folder": str(blocker / "copies")})
    refresh(camera)
    assert camera.health().message.startswith("Dossier de copie inaccessible")


def test_new_photo_appears_on_next_refresh(camera, photo_folder):
    refresh(camera)
    write_photo(photo_folder, "DCIM/PICT0003.JPG", b"third")
    refresh(camera)
    assert "PICT0003.JPG" in [p.name for p in camera.read("media_file", {})]


def test_source_address_of_folder(camera, photo_folder):
    assert camera._source.address == SourceAddress(folder=str(photo_folder))


def test_a_new_source_is_looked_at_right_away(tmp_path, monkeypatch):
    """The watcher, waiting while the card is offline, wakes up on a new source."""
    monkeypatch.setattr(brick_module, "OFFLINE_RETRY_INTERVAL", 30)
    folder = tmp_path / "later"
    write_photo(folder, "PICT0001.JPG", b"x")
    brick = CameraBrick()
    monkeypatch.setattr(brick._source, "is_reachable", lambda: False)
    brick.start()
    try:
        threading.Event().wait(0.2)  # the watcher is now waiting 30 s
        brick.configure({"photo_source": "folder", "photo_folder": str(folder),
                         "copy_folder": str(tmp_path / "copies")})
        for _ in range(60):
            if brick.read("media_file", {}):
                break
            threading.Event().wait(0.05)
        assert [p.name for p in brick.read("media_file", {})] == ["PICT0001.JPG"]
    finally:
        brick.stop()


def test_copy_folder_is_created_when_set_by_a_person(tmp_path):
    folder = tmp_path / "new" / "copies"
    CameraBrick().configure({"copy_folder": str(folder)}, from_user=True)
    assert folder.is_dir()


def test_copy_folder_that_cannot_be_created_is_refused(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file")
    with pytest.raises(ConfigError, match="Impossible de créer"):
        CameraBrick().configure({"copy_folder": str(blocker / "copies")}, from_user=True)


def test_copy_folder_is_not_created_at_start(tmp_path):
    folder = tmp_path / "later"
    CameraBrick().configure({"copy_folder": str(folder)})
    assert not folder.exists()



def test_local_only_content_waits_for_the_copy(camera, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file: copies into it fail")
    camera.configure({**camera.settings(), "copy_folder": str(blocker / "copies")})
    refresh(camera)
    photo = camera.read("media_file", {})[0]
    assert photo.copied is False
    assert camera.content("media_file", photo.id, thumbnail=False, local_only=True) is None
    assert camera.content("media_file", photo.id, thumbnail=False) is not None


def test_local_only_content_reads_the_copy(camera):
    refresh(camera)
    photo = next(p for p in camera.read("media_file", {}) if p.name == "PICT0001.JPG")
    data, _ = camera.content("media_file", photo.id, thumbnail=False, local_only=True)
    assert data == b"first photo"
