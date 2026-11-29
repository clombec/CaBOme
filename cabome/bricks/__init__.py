# SPDX-License-Identifier: AGPL-3.0-or-later
"""
bricks

CaBOme's bricks, one per family of local things. Only the camera exists for
now; the next ones (sterilizer, printer, X-ray software…) follow base.Brick.
"""
from .base import Brick, ConfigError
from .camera import CameraBrick


def default_bricks() -> list[Brick]:
    """Return a fresh instance of every built-in brick.

    Returns:
        The bricks, in the order their settings are shown.
    """
    return [CameraBrick()]


__all__ = ["Brick", "CameraBrick", "ConfigError", "default_bricks"]
