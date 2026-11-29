# SPDX-License-Identifier: AGPL-3.0-or-later
"""
api.py

CaBOme's HTTP API, the same for every brick. Everything is DUL; every route
except /health and /pair needs the access token ("Authorization: Bearer <token>").

    GET  /health                           alive? (no token, no detail)
    POST /pair                             the token, to a CaBO on this same machine only
    GET  /manifest                         types, actions, settings, health
    GET  /config                           settings in use
    POST /config                           apply settings  {key: value, ...}
    GET  /data/{kind}?filter=value         records of one type
    GET  /data/{kind}/{id}/content         a record's file (?thumbnail=true, ?local_only=true)
    POST /actions                          do an action (ActionRequest)

Errors shown to the user come back as {"detail": "<message in French>"}.
"""
import logging
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response

from cabolang import ActionRequest, ActionResult, Manifest

from . import __version__, auth
from .bricks import ConfigError
from .core import Hub, HubError

# Clients allowed to ask for the token without having it: this machine only.
LOOPBACK_HOSTS = {"127.0.0.1", "::1"}
# Actions answered by another route than POST /actions.
CONTENT_ACTIONS = {"media_file.read": "GET /data/media_file/{id}/content"}


def create_app(hub: Hub, token: str) -> FastAPI:
    """Build the API around a hub.

    Starting and stopping the hub's bricks is left to the caller.

    Args:
        hub: CaBOme's bricks.
        token: The access token requests must carry.

    Returns:
        The FastAPI application.
    """
    app = FastAPI(title="CaBOme", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)

    def require_token(authorization: Annotated[str | None, Header()] = None) -> None:
        if not auth.is_valid(authorization, token):
            raise HTTPException(status_code=401, detail="Accès refusé")

    guarded = [Depends(require_token)]

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/pair")
    def pair(request: Request) -> dict[str, str]:
        """Give the token to a CaBO running on this same machine.

        Any program of this machine could read the token file anyway; a
        CaBO elsewhere must be given the token by hand.
        """
        host = request.client.host if request.client else ""
        if host not in LOOPBACK_HOSTS:
            logging.warning("Pairing refused to %s", host or "an unknown client")
            raise HTTPException(status_code=403, detail="Appairage réservé à cette machine")
        logging.info("Token given to a local client")
        return {"token": token}

    @app.get("/manifest", dependencies=guarded)
    def manifest() -> Manifest:
        return hub.manifest()

    @app.get("/config", dependencies=guarded)
    def get_config() -> dict[str, Any]:
        return hub.settings()

    @app.post("/config", dependencies=guarded)
    def set_config(values: dict[str, Any]) -> dict[str, Any]:
        try:
            return hub.configure(values)
        except (HubError, ConfigError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            logging.error("Settings could not be saved: %s", exc)
            raise HTTPException(status_code=500,
                                detail="Réglages appliqués mais non enregistrés") from exc

    @app.get("/data/{kind}", dependencies=guarded)
    def read(kind: str, request: Request) -> list[dict[str, Any]]:
        records = hub.read(kind, dict(request.query_params))
        if records is None:
            raise HTTPException(status_code=404, detail=f"Type non fourni : {kind}")
        return [r.model_dump(mode="json") for r in records]

    @app.get("/data/{kind}/{record_id}/content", dependencies=guarded)
    def content(kind: str, record_id: str, thumbnail: bool = False,
                local_only: bool = False) -> Response:
        found = hub.content(kind, record_id, thumbnail, local_only)
        if found is None:
            raise HTTPException(status_code=404, detail="Fichier introuvable")
        data, media_type = found
        return Response(content=data, media_type=media_type)

    @app.post("/actions", dependencies=guarded)
    def do(request: ActionRequest) -> ActionResult:
        if request.action in CONTENT_ACTIONS:
            raise HTTPException(status_code=400,
                                detail=f"Utiliser {CONTENT_ACTIONS[request.action]}")
        return hub.do(request)

    return app
