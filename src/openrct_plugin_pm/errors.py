"""Domain exceptions used by the plugin manager."""

from __future__ import annotations

from collections.abc import Sequence

from .models import Plugin


class PluginManagerError(Exception):
    """Base class for errors that are safe to show directly to a CLI user."""


class NetworkError(PluginManagerError):
    """An HTTP request failed."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class InvalidResponseError(PluginManagerError):
    """A remote endpoint returned data in an unexpected format."""


class PluginNotFoundError(PluginManagerError):
    """A plugin selector did not identify an indexed plugin."""


class AmbiguousPluginError(PluginManagerError):
    """A display-name selector matched multiple plugins."""

    def __init__(self, selector: str, candidates: Sequence[Plugin]) -> None:
        self.selector = selector
        self.candidates = tuple(candidates)
        choices = ", ".join(
            f"{plugin.name} by {plugin.author or 'unknown author'} (ID: {plugin.id})"
            for plugin in self.candidates
        )
        super().__init__(f"{selector!r} matches multiple plugins; use a plugin ID: {choices}")


class FileConflictError(PluginManagerError):
    """An install would overwrite a file not safely owned by that plugin."""


class SelectionRequiredError(PluginManagerError):
    """A non-interactive install needs explicit file selections."""


class StateError(PluginManagerError):
    """The local state file is invalid or cannot be persisted."""


class PluginDirectoryAmbiguousError(PluginManagerError):
    """Multiple OpenRCT2 user profiles are present and need an explicit selection."""
