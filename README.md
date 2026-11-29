# CaBOme

**CaBOme** ("Cab'Home") is CaBO's local connector. It runs at the dental
practice, next to CaBO, and gives CaBO what only exists there, in
**DUL** (Dental Unified Language, see [CaBOlang](https://github.com/clombec/CaBOlang)):

- today: the camera's photos (its FlashAir Wi-Fi SD card, or a folder read in
  its place), copied automatically to a copy folder;
- later: the sterilizer, printers, the X-ray software, other local devices.

CaBOme never talks to the practice software (that is OrthoAParse's job). Its
settings are set from CaBO: CaBOme describes them in its manifest, CaBO shows
the form and sends the values back.

## Bricks

Each family of local things is a **brick** (`cabome/bricks/`), following
`bricks.base.Brick`: the DUL types and actions it offers, its settings, its
reads and actions. The hub (`cabome/core.py`) merges the bricks into one
manifest.

| Brick | Types | Actions | Settings |
|---|---|---|---|
| `camera` | `device`, `media_file` | `media_file.read`, `media_file.delete`, `device.clear`, `device.refresh` | photo source (card or folder), card address, folder, copy folder |

## HTTP API

Every route except `/health` and `/pair` needs `Authorization: Bearer <token>`.

| Route | Content |
|---|---|
| `GET /health` | `{"status": "ok"}` when running |
| `POST /pair` | the token, to a CaBO on this same machine only (no token needed) |
| `GET /manifest` | DUL manifest: types, actions, settings, health |
| `GET /config` / `POST /config` | settings in use / apply settings (`{key: value}`, only what changes) |
| `GET /data/{kind}` | records of one type, e.g. `/data/media_file` |
| `GET /data/{kind}/{id}/content` | a record's file; `?thumbnail=true` for its thumbnail |
| `POST /actions` | do an action: `{"action": "media_file.delete", "params": {"ids": [...]}}` |

Errors meant for the user come back as `{"detail": "<message in French>"}`.

## Running

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m cabome
```

It listens on `127.0.0.1:8765` (this machine only). `CABOME_HOST` and
`CABOME_PORT` change that.

Its files live in `%LOCALAPPDATA%\CaBOme` (or `$CABOME_HOME`):
`settings.json` (settings), `token` (the access token, created at the first
start, to give to CaBO) and `logs/cabome.log` (rotated daily, kept 90 days).

## Development

```bash
.venv\Scripts\python -m pip install -e ..\CaBOlang -e ".[dev]"
.venv\Scripts\python -m pytest
git config core.hooksPath .githooks   # blocks accidental pushes to prod
```

## License

AGPL-3.0-or-later, see `LICENSE`.
