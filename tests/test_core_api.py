# SPDX-License-Identifier: AGPL-3.0-or-later
"""
test_core_api.py

Tests of the hub (manifest, settings, routing), the token and the HTTP API.
"""
import json

import pytest
from fastapi.testclient import TestClient

from cabolang import ActionRequest, Outcome
from cabolang.testing import check_manifest
from cabome import auth, settings_store
from cabome.api import create_app
from cabome.bricks import CameraBrick, ConfigError
from cabome.core import Hub, HubError
from cabome.paths import settings_file

from .conftest import refresh

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def hub(camera) -> Hub:
    return Hub([camera])


@pytest.fixture
def client(hub) -> TestClient:
    return TestClient(create_app(hub, TOKEN))


# ── Hub ─────────────────────────────────────────────────────────────────────

def test_manifest_conforms_to_dul(hub):
    manifest = hub.manifest()
    assert manifest.connector_id == "cabome" and manifest.machine
    assert check_manifest(manifest) == []


def test_bricks_must_not_overlap():
    with pytest.raises(ValueError, match="share a brick id"):
        Hub([CameraBrick(), CameraBrick()])


def test_configure_merges_applies_and_saves(hub, copy_dir, tmp_path):
    new_copy = tmp_path / "elsewhere"
    values = hub.configure({"copy_folder": str(new_copy)})
    assert values["copy_folder"] == str(new_copy)
    assert values["photo_source"] == "folder"  # kept: only what changed was sent
    saved = json.loads(settings_file().read_text(encoding="utf-8"))
    assert saved["camera"]["copy_folder"] == str(new_copy)


def test_configure_refuses_unknown_keys(hub):
    with pytest.raises(HubError, match="Réglage inconnu : colour"):
        hub.configure({"colour": "red"})
    assert not settings_file().exists()


def test_configure_refused_by_a_brick_saves_nothing(hub):
    with pytest.raises(ConfigError):
        hub.configure({"copy_folder": "relative"})
    assert not settings_file().exists()


def test_start_applies_saved_settings(photo_folder, copy_dir):
    settings_store.save_brick("camera", {"photo_source": "folder",
                                         "photo_folder": str(photo_folder),
                                         "copy_folder": str(copy_dir)})
    brick = CameraBrick()
    hub = Hub([brick])
    hub.start()
    try:
        assert brick.settings()["photo_folder"] == str(photo_folder)
    finally:
        hub.stop()


def test_start_falls_back_on_defaults_when_saved_settings_are_refused(caplog):
    settings_store.save_brick("camera", {"photo_source": "folder",
                                         "photo_folder": "Z:\\vanished"})
    brick = CameraBrick()
    hub = Hub([brick])
    hub.start()
    try:
        assert brick.settings()["photo_source"] == "card"
        assert "saved settings refused" in caplog.text
    finally:
        hub.stop()


def test_unknown_action_and_kind(hub):
    assert hub.do(ActionRequest(action="document.print")).outcome is Outcome.NOT_SENT
    assert hub.read("appointment", {}) is None


def test_token_is_created_once(isolated_home):
    first = auth.load_or_create_token()
    assert len(first) >= 40 and auth.load_or_create_token() == first


@pytest.mark.parametrize("header, valid", [
    (f"Bearer {TOKEN}", True), ("Bearer wrong", False), (TOKEN, False), (None, False),
])
def test_token_check(header, valid):
    assert auth.is_valid(header, TOKEN) is valid


# ── HTTP API ────────────────────────────────────────────────────────────────

def test_health_needs_no_token(client):
    assert client.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize("method, path", [
    ("get", "/manifest"), ("get", "/config"), ("post", "/config"),
    ("get", "/data/media_file"), ("get", "/data/media_file/x/content"), ("post", "/actions"),
])
def test_every_other_route_needs_the_token(client, method, path):
    response = getattr(client, method)(path)
    assert response.status_code == 401
    assert response.json() == {"detail": "Accès refusé"}


def test_manifest_route(client):
    data = client.get("/manifest", headers=AUTH).json()
    assert data["connector_id"] == "cabome"
    assert check_manifest(data) == []


def test_config_routes(client, tmp_path):
    assert client.get("/config", headers=AUTH).json()["photo_source"] == "folder"
    response = client.post("/config", headers=AUTH, json={"copy_folder": "relative"})
    assert response.status_code == 400
    assert "chemin complet" in response.json()["detail"]
    response = client.post("/config", headers=AUTH,
                           json={"copy_folder": str(tmp_path / "new")})
    assert response.status_code == 200


def test_data_and_content_routes(client, camera):
    refresh(camera)
    photos = client.get("/data/media_file", headers=AUTH).json()
    assert {p["name"] for p in photos} == {"PICT0001.JPG", "PICT0002.JPG"}
    photo = next(p for p in photos if p["name"] == "PICT0001.JPG")
    response = client.get(f"/data/media_file/{photo['id']}/content", headers=AUTH)
    assert response.content == b"first photo"
    assert response.headers["content-type"] == "image/jpeg"
    assert client.get("/data/media_file/unknown/content", headers=AUTH).status_code == 404
    assert client.get("/data/appointment", headers=AUTH).status_code == 404


def test_actions_route(client, camera):
    refresh(camera)
    photo = client.get("/data/media_file", headers=AUTH).json()[0]
    response = client.post("/actions", headers=AUTH,
                           json={"action": "media_file.delete", "params": {"ids": [photo["id"]]}})
    assert response.json()["outcome"] == "done"
    response = client.post("/actions", headers=AUTH, json={"action": "media_file.read"})
    assert response.status_code == 400


def test_content_route_local_only(client, camera):
    refresh(camera)
    photo = client.get("/data/media_file", headers=AUTH).json()[0]
    response = client.get(f"/data/media_file/{photo['id']}/content?local_only=true",
                          headers=AUTH)
    assert response.status_code == 200


def test_pair_gives_the_token_to_this_machine_only(hub):
    local = TestClient(create_app(hub, TOKEN), client=("127.0.0.1", 50000))
    assert local.post("/pair").json() == {"token": TOKEN}
    remote = TestClient(create_app(hub, TOKEN), client=("192.168.1.20", 50000))
    response = remote.post("/pair")
    assert response.status_code == 403
    assert "token" not in response.json()
