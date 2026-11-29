# SPDX-License-Identifier: AGPL-3.0-or-later
"""
base.py

What every CaBOme brick provides. A brick handles one family of local
things (the camera, later a sterilizer, a printer…): it tells which DUL
types and actions it offers, which settings it needs, and answers reads and
actions. The hub (core.py) merges the bricks into CaBOme's single manifest.
"""
from abc import ABC, abstractmethod
from typing import Any

from cabolang import (
    ActionRequest,
    ActionResult,
    ActionSpec,
    ConfigField,
    DulRecord,
    Health,
    KindSupport,
)


class ConfigError(ValueError):
    """Settings refused by a brick. Its message is in French, shown by CaBO."""


class Brick(ABC):
    """One family of local things handled by CaBOme.

    Attributes:
        brick_id: Stable id, also the key of its settings in settings.json.
    """

    brick_id: str = ""

    @abstractmethod
    def provides(self) -> dict[str, KindSupport]:
        """Return the DUL types it provides, with the fields it fills."""

    @abstractmethod
    def actions(self) -> list[ActionSpec]:
        """Return the actions it can do."""

    @abstractmethod
    def config_schema(self) -> list[ConfigField]:
        """Return the settings CaBO must show for it."""

    @abstractmethod
    def configure(self, values: dict[str, Any], from_user: bool = False) -> dict[str, Any]:
        """Check and apply settings.

        Args:
            values: The settings, keyed as in config_schema(). Missing keys
                take their default.
            from_user: True when a person sets them from CaBO (then folders
                may be created, and any problem is reported at once); False
                when saved settings are applied at start.

        Returns:
            The settings as applied (normalised), to be saved.

        Raises:
            ConfigError: If a value is refused (message in French).
        """

    @abstractmethod
    def settings(self) -> dict[str, Any]:
        """Return the settings in use."""

    def start(self) -> None:
        """Start its background work, if any (called once settings are applied)."""

    def stop(self) -> None:
        """Stop its background work, if any."""

    @abstractmethod
    def health(self) -> Health:
        """Return its current state."""

    @abstractmethod
    def read(self, kind: str, filters: dict[str, str]) -> list[DulRecord]:
        """Return its records of one type.

        Args:
            kind: One of the types of provides().
            filters: Read filters, among those it declares.

        Returns:
            The records.
        """

    @abstractmethod
    def do(self, request: ActionRequest) -> ActionResult:
        """Do one of its actions.

        Args:
            request: The action and its parameters.

        Returns:
            What happened.
        """

    def content(self, kind: str, record_id: str, thumbnail: bool,
                local_only: bool = False) -> tuple[bytes, str] | None:
        """Return the bytes of a record holding a file (a photo…).

        Args:
            kind: The record's type.
            record_id: Its id.
            thumbnail: Whether a thumbnail is wanted instead of the file.
            local_only: Only from a copy already on this machine, never from
                the device itself (e.g. never over the camera's Wi-Fi).

        Returns:
            (bytes, media type), or None if there is none.
        """
        return None
