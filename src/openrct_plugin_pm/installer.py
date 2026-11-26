"""Collision-aware file installation and removal."""

from __future__ import annotations

import os
import stat
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol
from unicodedata import normalize

from .errors import FileConflictError, PluginManagerError
from .hashing import sha256_file
from .models import AppState, Installation, InstalledFile, Plugin, RemoteFile, Repository
from .storage import atomic_write


class FileDownloader(Protocol):
    def download_to(self, remote_file: RemoteFile, destination: Path) -> int: ...


class PluginInstaller:
    """Stages downloads, checks ownership, then safely replaces managed files."""

    def __init__(self, plugin_dir: Path, downloader: FileDownloader) -> None:
        self.plugin_dir = plugin_dir
        self.downloader = downloader

    def install(
        self,
        plugin: Plugin,
        repository: Repository,
        selected_files: list[RemoteFile],
        state: AppState,
        *,
        existing: Installation | None = None,
        retained_files: tuple[InstalledFile, ...] = (),
        force: bool = False,
        persist: Callable[[Installation], None] | None = None,
    ) -> Installation:
        if not selected_files:
            raise PluginManagerError(f"No JavaScript files selected for {plugin.name}")
        self.plugin_dir.mkdir(parents=True, exist_ok=True)

        by_destination: dict[str, RemoteFile] = {}
        destination_keys: dict[str, str] = {}
        for remote_file in selected_files:
            destination = remote_file.destination_name
            destination_key = _destination_key(destination)
            if destination_key in destination_keys:
                previous_name = destination_keys[destination_key]
                previous = by_destination[previous_name]
                raise FileConflictError(
                    f"Two selected files would collide as {destination!r}: "
                    f"{previous.source_path!r} and {remote_file.source_path!r}"
                )
            destination_keys[destination_key] = destination
            by_destination[destination] = remote_file

        self._check_file_ownership(plugin.id, by_destination, state, existing, force=force)
        with tempfile.TemporaryDirectory(
            prefix=".openrct-plugin-pm-",
            dir=self.plugin_dir,
        ) as temporary_directory:
            staging_dir = Path(temporary_directory)
            staged: dict[str, tuple[Path, InstalledFile]] = {}
            for index, (destination, remote_file) in enumerate(by_destination.items()):
                staged_path = staging_dir / f"download-{index}"
                self.downloader.download_to(remote_file, staged_path)
                if not staged_path.is_file():
                    raise PluginManagerError(
                        f"Downloader did not create a file for {remote_file.source_path}"
                    )
                if staged_path.stat().st_size == 0:
                    raise PluginManagerError(
                        f"Downloaded an empty file for {plugin.name}: {remote_file.source_path}"
                    )
                digest = sha256_file(staged_path)
                if digest is None:
                    raise PluginManagerError(
                        f"Could not read staged download for {remote_file.source_path}"
                    )
                if (
                    remote_file.expected_sha256 is not None
                    and digest != remote_file.expected_sha256.casefold()
                ):
                    raise PluginManagerError(
                        f"SHA-256 checksum mismatch for {remote_file.source_path}: "
                        f"expected {remote_file.expected_sha256}, got {digest}"
                    )
                os.chmod(staged_path, 0o644)
                installed_file = InstalledFile(
                    source_path=remote_file.source_path,
                    destination_name=destination,
                    is_release=remote_file.is_release,
                    sha256=digest,
                    release_tag=remote_file.release_tag,
                    provider_sha256=remote_file.expected_sha256,
                )
                staged[destination] = (staged_path, installed_file)

            selected_destinations = set(staged)
            selected_keys = {_destination_key(name) for name in selected_destinations}
            installed_files = [record for _, record in staged.values()]
            installed_files.extend(
                item
                for item in retained_files
                if _destination_key(item.destination_name) not in selected_keys
            )
            with _file_transaction() as transaction:
                for destination, (staged_path, _) in staged.items():
                    transaction.replace(staged_path, self.plugin_dir / destination)
                installed_files.extend(
                    self._remove_obsolete_files(
                        existing,
                        selected_destinations,
                        installed_files,
                        transaction,
                    )
                )
                installation = Installation(
                    plugin_id=plugin.id,
                    name=plugin.name,
                    author=plugin.author,
                    github_url=repository.html_url,
                    installed_at=existing.installed_at if existing else int(time.time()),
                    remote_updated_at=repository.updated_at or plugin.updated_at,
                    files=tuple(installed_files),
                )
                if persist is not None:
                    persist(installation)

        return installation

    def remove(
        self,
        installation: Installation,
        state: AppState | None = None,
        *,
        persist: Callable[[list[str]], None] | None = None,
    ) -> list[str]:
        """Remove files only when their bytes still match the recorded manifest."""
        preserved: list[str] = []
        other_owners = {
            _destination_key(item.destination_name)
            for plugin_id, other in (state.installations.items() if state else [])
            if plugin_id != installation.plugin_id
            for item in other.files
        }
        with _file_transaction() as transaction:
            for item in installation.files:
                if _destination_key(item.destination_name) in other_owners:
                    preserved.append(item.destination_name)
                    continue
                path = self.plugin_dir / item.destination_name
                if not path.exists():
                    continue
                if path.is_symlink() or not path.is_file():
                    preserved.append(item.destination_name)
                    continue
                current_hash = sha256_file(path)
                if not item.sha256 or current_hash != item.sha256:
                    preserved.append(item.destination_name)
                    continue
                try:
                    transaction.unlink(path)
                except OSError:
                    preserved.append(item.destination_name)
            if persist is not None:
                persist(preserved)
        return preserved

    def _check_file_ownership(
        self,
        plugin_id: str,
        selected: dict[str, RemoteFile],
        state: AppState,
        existing: Installation | None,
        *,
        force: bool,
    ) -> None:
        other_owners = {
            _destination_key(item.destination_name): owner_id
            for owner_id, installation in state.installations.items()
            if owner_id != plugin_id
            for item in installation.files
        }
        current_files = (
            {_destination_key(item.destination_name): item for item in existing.files}
            if existing
            else {}
        )

        for destination in selected:
            owner_id = other_owners.get(_destination_key(destination))
            if owner_id:
                raise FileConflictError(
                    f"{destination!r} is already managed by plugin ID {owner_id}; "
                    "refusing to overwrite another plugin."
                )

            path = self.plugin_dir / destination
            if path.is_symlink():
                raise FileConflictError(f"Refusing to replace symlink {path}")
            if not path.exists():
                continue
            if not path.is_file():
                raise FileConflictError(f"Destination exists and is not a file: {path}")

            owned_file = current_files.get(_destination_key(destination))
            if owned_file and owned_file.sha256 and sha256_file(path) == owned_file.sha256:
                continue
            if owned_file and force:
                continue
            if owned_file:
                raise FileConflictError(
                    f"{destination!r} was modified since installation; use --force to replace it."
                )
            raise FileConflictError(
                f"{destination!r} already exists but is not managed by this plugin. "
                "Move it or choose another plugin file."
            )

    def _remove_obsolete_files(
        self,
        existing: Installation | None,
        selected_destinations: set[str],
        installed_files: list[InstalledFile],
        transaction: _FileTransaction,
    ) -> list[InstalledFile]:
        if existing is None:
            return []
        retained_destinations = {
            _destination_key(item.destination_name) for item in installed_files
        }
        preserved_destinations = {
            _destination_key(name) for name in selected_destinations
        } | retained_destinations
        keep_managed: list[InstalledFile] = []
        for item in existing.files:
            old_key = _destination_key(item.destination_name)
            if old_key in preserved_destinations:
                continue
            path = self.plugin_dir / item.destination_name
            if not path.exists():
                continue
            if (
                path.is_file()
                and not path.is_symlink()
                and item.sha256
                and sha256_file(path) == item.sha256
            ):
                try:
                    transaction.unlink(path)
                except OSError:
                    keep_managed.append(item)
            else:
                # Keep tracking modified files and unusual filesystem entries.
                keep_managed.append(item)
        return keep_managed


@contextmanager
def _file_transaction() -> Iterator[_FileTransaction]:
    transaction = _FileTransaction()
    try:
        yield transaction
    except BaseException as exc:
        failures = transaction.rollback()
        if failures:
            detail = "; ".join(str(error) for error in failures)
            raise PluginManagerError(
                f"Could not fully roll back plugin file changes: {detail}"
            ) from exc
        raise


class _FileTransaction:
    """Keep backups until the corresponding manifest write has succeeded."""

    def __init__(self) -> None:
        self._backups: dict[Path, tuple[bytes, int] | None] = {}

    def replace(self, staged_path: Path, target: Path) -> None:
        self._remember(target)
        os.replace(staged_path, target)

    def unlink(self, target: Path) -> None:
        self._remember(target)
        target.unlink()

    def rollback(self) -> list[OSError]:
        failures: list[OSError] = []
        for target, backup in reversed(tuple(self._backups.items())):
            try:
                if backup is None:
                    target.unlink(missing_ok=True)
                else:
                    contents, mode = backup
                    atomic_write(target, contents)
                    target.chmod(stat.S_IMODE(mode))
            except OSError as exc:
                failures.append(exc)
        return failures

    def _remember(self, target: Path) -> None:
        if target in self._backups:
            return
        if target.is_symlink():
            raise OSError(f"Refusing to modify symlink {target}")
        if not target.exists():
            self._backups[target] = None
            return
        if not target.is_file():
            raise OSError(f"Refusing to modify non-file destination {target}")
        self._backups[target] = (target.read_bytes(), target.stat().st_mode)


def _destination_key(name: str) -> str:
    """Normalize for filesystems that are case-insensitive or Unicode-normalizing."""
    return normalize("NFC", name).casefold()
