# SPDX-License-Identifier: AGPL-3.0-or-later
"""
__main__.py

Starts CaBOme: `python -m cabome`.

Listens on 127.0.0.1 (this machine only) by default, port 8766. Both can be
changed by $CABOME_HOST and $CABOME_PORT, e.g. to let CaBO reach it from
another machine of the cabinet.
"""
import logging
import os

import uvicorn

from . import __version__
from .api import create_app
from .auth import load_or_create_token
from .bricks import default_bricks
from .core import Hub
from .logger import setup_logger
from .paths import token_file

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8766  # 8765 is OralData's OAuth redirect (fixed on their side)


def main() -> None:
    """Start the bricks and serve the API until stopped."""
    setup_logger()
    host = os.environ.get("CABOME_HOST", DEFAULT_HOST)
    port = int(os.environ.get("CABOME_PORT", DEFAULT_PORT))
    token = load_or_create_token()
    hub = Hub(default_bricks())
    hub.start()
    logging.info("CaBOme %s listening on %s:%d (token in %s)", __version__, host, port,
                 token_file())
    try:
        uvicorn.run(create_app(hub, token), host=host, port=port, log_config=None)
    finally:
        hub.stop()
        logging.info("CaBOme stopped")


if __name__ == "__main__":
    main()
