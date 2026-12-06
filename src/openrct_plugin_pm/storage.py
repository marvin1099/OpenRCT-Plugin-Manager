"""Atomic persistence for install manifests and API response caches."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from .errors import NetworkError, PluginDirectoryAmbiguousError, StateError
from .models import AppState


def default_plugin_directory() -> Path:
    """Return the configured or uniquely discoverable OpenRCT2 plugin directory."""
    override = os.environ.get("OPENRCT2_PLUGIN_DIR")
    if override:
        return Path(override).expanduser()

    explicit_xdg = os.environ.get("XDG_CONFIG_HOME")
    if explicit_xdg and sys.platform not in {"win32", "darwin"}:
        xdg_path = Path(explicit_xdg).expanduser()
        if xdg_path.is_absolute():
            return xdg_path / "OpenRCT2" / "plugin"

    candidates = plugin_directory_candidates()
    existing = [
        candidate
        for candidate in candidates
        if candidate.exists() or (candidate.parent / "config.ini").is_file()
    ]
    if len(existing) > 1:
        choices = ", ".join(str(path) for path in existing)
        raise PluginDirectoryAmbiguousError(
            "Multiple OpenRCT2 profiles were found; select one with --plugin-dir "
            f"(or OPENRCT2_PLUGIN_DIR): {choices}"
        )
    if existing:
        return existing[0]
    return candidates[0]


def plugin_directory_candidates() -> list[Path]:
    """Return platform-standard plugin folders in preference order."""
    home = Path.home()
    if sys.platform == "win32":
        return [home / "Documents" / "OpenRCT2" / "plugin"]
    if sys.platform == "darwin":
        return [home / "Library" / "Application Support" / "OpenRCT2" / "plugin"]

    config_home = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config")).expanduser()
    if not config_home.is_absolute():
        config_home = home / ".config"
    candidates = [
        config_home / "OpenRCT2" / "plugin",
        home / ".config" / "OpenRCT2" / "plugin",
        home / ".var" / "app" / "io.openrct2.OpenRCT2" / "config" / "OpenRCT2" / "plugin",
    ]
    # XDG_CONFIG_HOME often points inside the Flatpak app-specific directory
    # when the helper itself runs in that sandbox. Keep that candidate first,
    # and de-duplicate aliases without resolving paths through symlinks.
    unique: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = os.path.normcase(os.path.abspath(candidate))
        if key not in seen:
            unique.append(candidate)
            seen.add(key)
    return unique


def default_cache_path() -> Path:
    """Return an XDG-compatible cache path."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "openrct-plugin-pm" / "api-cache.json"


def atomic_write(path: Path, content: bytes) -> None:
    """Write bytes to a temporary sibling and atomically replace the destination."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary_name = stream.name
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    except OSError:
        if temporary_name:
            with suppress(OSError):
                os.unlink(temporary_name)
        raise


class StateStore:
    """Load and save the v2 state file, migrating an old config when present."""

    def __init__(self, path: Path, plugin_dir: Path, legacy_path: Path | None = None) -> None:
        self.path = path
        self.plugin_dir = plugin_dir
        self.legacy_path = legacy_path

    def load(self) -> AppState:
        source = self.path
        if not source.exists() and self.legacy_path and self.legacy_path.is_file():
            source = self.legacy_path
        if not source.exists():
            return AppState()

        try:
            data = json.loads(source.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("state root must be a JSON object")
            return AppState.from_dict(data, self.plugin_dir)
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise StateError(f"Could not read state file {source}: {exc}") from exc

    def save(self, state: AppState) -> None:
        try:
            encoded = json.dumps(state.to_dict(), indent=2, sort_keys=True).encode("utf-8")
            atomic_write(self.path, encoded + b"\n")
        except (OSError, TypeError, ValueError) as exc:
            raise StateError(f"Could not save state file {self.path}: {exc}") from exc


class JsonCache:
    """TTL cache that preserves the last good response if a refresh fails."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.entries: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(data, dict):
            self.entries = {
                key: value
                for key, value in data.items()
                if isinstance(key, str) and isinstance(value, dict)
            }

    def get_json(
        self,
        url: str,
        fetch: Callable[[], Any],
        *,
        ttl_seconds: int,
        force: bool = False,
    ) -> Any:
        entry = self.entries.get(url)
        now = int(time.time())
        if not force and entry is not None and "data" in entry:
            try:
                age = now - int(entry.get("fetched_at", 0))
            except (TypeError, ValueError):
                age = ttl_seconds
            if 0 <= age < ttl_seconds:
                return entry["data"]

        try:
            data = fetch()
        except NetworkError:
            # Forced refresh explicitly requests a network result. Otherwise,
            # retain the last known good response for offline/read-only use.
            if not force and entry is not None and "data" in entry:
                return entry["data"]
            raise

        self.entries[url] = {"fetched_at": now, "data": data}
        try:
            self._save()
        except OSError:
            logging.getLogger(__name__).warning(
                "Could not persist API cache at %s", self.path, exc_info=True
            )
        return data

    def _save(self) -> None:
        encoded = json.dumps(self.entries, indent=2, sort_keys=True).encode("utf-8")
        atomic_write(self.path, encoded + b"\n")
