# SPDX-License-Identifier: AGPL-3.0-or-later
"""
core.py

The hub: holds CaBOme's bricks, merges them into one DUL manifest, applies
the settings sent by CaBO (and keeps them), and routes reads, actions and
file contents to the brick that handles them.
"""
import logging
import platform
from pathlib import Path
from typing import Any

from cabolang import (
    DUL_VERSION,
    ActionRequest,
    ActionResult,
    ConnectorCategory,
    DulRecord,
    Health,
    HealthStatus,
    Manifest,
    Outcome,
)

from . import __version__, settings_store
from .bricks import Brick, ConfigError

CONNECTOR_ID = "cabome"
CONNECTOR_LABEL = "CaBOme"
# Worst first: the connector's health is its worst brick's.
HEALTH_ORDER = [HealthStatus.ERROR, HealthStatus.NOT_CONFIGURED, HealthStatus.WARNING,
                HealthStatus.OK]


class HubError(Exception):
    """A request the hub cannot route. Its message is in French, shown by CaBO."""


class Hub:
    """CaBOme's bricks, seen by CaBO as one connector."""

    def __init__(self, bricks: list[Brick], settings_path: Path | None = None) -> None:
        """Create the hub.

        Args:
            bricks: The bricks; their config keys and actions must not overlap.
            settings_path: The settings file. Defaults to paths.settings_file().

        Raises:
            ValueError: If two bricks share an id, a config key, an action or
                a type.
        """
        self.bricks = bricks
        self._settings_path = settings_path
        self._check_no_overlap()

    def _check_no_overlap(self) -> None:
        for what, items in (
            ("brick id", [b.brick_id for b in self.bricks]),
            ("config key", [f.key for b in self.bricks for f in b.config_schema()]),
            ("action", [a.name for b in self.bricks for a in b.actions()]),
            ("type", [k for b in self.bricks for k in b.provides()]),
        ):
            duplicates = sorted({i for i in items if items.count(i) > 1})
            if duplicates:
                raise ValueError(f"bricks share a {what}: {', '.join(duplicates)}")

    # ── Lifecycle ───────────────────────────────────────────────────────────

    def start(self) -> None:
        """Apply the saved settings to every brick, then start them.

        A brick whose saved settings are refused (e.g. its folder vanished)
        starts on its defaults; the error is logged.
        """
        saved = settings_store.load_all(self._settings_path)
        for brick in self.bricks:
            values = saved.get(brick.brick_id, {})
            try:
                brick.configure(values)
            except ConfigError as exc:
                logging.error("Brick %s: saved settings refused, using defaults: %s",
                              brick.brick_id, exc)
            brick.start()

    def stop(self) -> None:
        """Stop every brick."""
        for brick in self.bricks:
            brick.stop()

    # ── Manifest and settings ───────────────────────────────────────────────

    def manifest(self) -> Manifest:
        """Return CaBOme's manifest: every brick's types, actions and settings."""
        return Manifest(
            connector_id=CONNECTOR_ID,
            label=CONNECTOR_LABEL,
            category=ConnectorCategory.LOCAL,
            version=__version__,
            dul_version=DUL_VERSION,
            machine=platform.node(),
            provides={k: v for b in self.bricks for k, v in b.provides().items()},
            actions=[a for b in self.bricks for a in b.actions()],
            config_schema=[f for b in self.bricks for f in b.config_schema()],
            health=self.health(),
        )

    def health(self) -> Health:
        """Return the worst brick's health (its message first)."""
        healths = [b.health() for b in self.bricks] or [Health()]
        return min(healths, key=lambda h: HEALTH_ORDER.index(h.status))

    def settings(self) -> dict[str, Any]:
        """Return every setting in use, flat, keyed as in the manifest."""
        values: dict[str, Any] = {}
        for brick in self.bricks:
            values.update(brick.settings())
        return values

    def configure(self, values: dict[str, Any]) -> dict[str, Any]:
        """Apply settings sent by CaBO, then keep them.

        Each brick receives its own keys, merged over its current settings:
        CaBO may send only what changed. Nothing is applied if a key is
        unknown or a brick refuses its values.

        Args:
            values: Settings, flat, keyed as in the manifest.

        Returns:
            Every setting in use afterwards.

        Raises:
            HubError: If a key is unknown.
            ConfigError: If a brick refuses its values (message in French).
            OSError: If the settings cannot be saved.
        """
        owners = {f.key: b for b in self.bricks for f in b.config_schema()}
        unknown = sorted(set(values) - set(owners))
        if unknown:
            raise HubError(f"Réglage inconnu : {', '.join(unknown)}")
        for brick in self.bricks:
            own = {k: v for k, v in values.items() if owners[k] is brick}
            if not own:
                continue
            applied = brick.configure({**brick.settings(), **own}, from_user=True)
            settings_store.save_brick(brick.brick_id, applied, self._settings_path)
        return self.settings()

    # ── Reads, actions, contents ────────────────────────────────────────────

    def _brick_for_kind(self, kind: str) -> Brick | None:
        return next((b for b in self.bricks if kind in b.provides()), None)

    def read(self, kind: str, filters: dict[str, str]) -> list[DulRecord] | None:
        """Return the records of one type.

        Args:
            kind: A DUL type name.
            filters: Read filters.

        Returns:
            The records, or None if no brick provides the type.
        """
        brick = self._brick_for_kind(kind)
        return None if brick is None else brick.read(kind, filters)

    def do(self, request: ActionRequest) -> ActionResult:
        """Do an action, by the brick that offers it.

        Args:
            request: The action and its parameters.

        Returns:
            What happened; not_sent when no brick offers the action.
        """
        brick = next((b for b in self.bricks
                      if any(a.name == request.action for a in b.actions())), None)
        if brick is None:
            return ActionResult(outcome=Outcome.NOT_SENT,
                                message=f"Action non prise en charge : {request.action}")
        return brick.do(request)

    def content(self, kind: str, record_id: str, thumbnail: bool,
                local_only: bool = False) -> tuple[bytes, str] | None:
        """Return a record's file bytes (or thumbnail), by the brick providing its type.

        Args:
            kind: A DUL type name.
            record_id: The record's id.
            thumbnail: Whether the thumbnail is wanted.
            local_only: Only from a copy on this machine.

        Returns:
            (bytes, media type), or None.
        """
        brick = self._brick_for_kind(kind)
        return None if brick is None else brick.content(kind, record_id, thumbnail, local_only)
