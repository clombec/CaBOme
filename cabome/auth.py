# SPDX-License-Identifier: AGPL-3.0-or-later
"""
auth.py

The access token: every request to CaBOme (except /health) must carry it,
as "Authorization: Bearer <token>". It is created at the first start, kept
in the data folder, and given once to CaBO when the two are linked.
"""
import hmac
import logging
import secrets
from pathlib import Path

from .paths import token_file

TOKEN_BYTES = 32


def load_or_create_token(path: Path | None = None) -> str:
    """Return the access token, creating it on the first start.

    Args:
        path: The token file. Defaults to paths.token_file().

    Returns:
        The token.

    Raises:
        OSError: If the file cannot be read or written.
    """
    path = path or token_file()
    try:
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    except FileNotFoundError:
        pass
    token = secrets.token_urlsafe(TOKEN_BYTES)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token, encoding="utf-8")
    logging.info("Access token created in %s", path)
    return token


def is_valid(authorization: str | None, token: str) -> bool:
    """Check an Authorization header against the token, in constant time.

    Args:
        authorization: The header's value, e.g. "Bearer abc…", or None.
        token: The expected token.

    Returns:
        True if the header carries the token.
    """
    if not authorization or not authorization.startswith("Bearer "):
        return False
    return hmac.compare_digest(authorization[len("Bearer "):].strip(), token)
