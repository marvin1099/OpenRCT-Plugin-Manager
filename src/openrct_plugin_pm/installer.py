"""Collision-aware file installation and removal."""

from __future__ import annotations

import os
import stat
import struct
import tempfile
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Protocol
from unicodedata import normalize

from .errors import FileConflictError, PluginManagerError
from .hashing import sha256_file
from .models import AppState, Installation, InstalledFile, Plugin, RemoteFile, Repository
from .storage import atomic_write

_MAX_ARCHIVE_JS_BYTES = 64 * 1024 * 1024
_MAX_ARCHIVE_MEMBERS = 4096
_ARCHIVE_READ_CHUNK_BYTES = 64 * 1024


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

        with tempfile.TemporaryDirectory(
            prefix=".openrct-plugin-pm-",
            dir=self.plugin_dir,
        ) as temporary_directory:
            staging_dir = Path(temporary_directory)
            staged: dict[str, tuple[Path, InstalledFile]] = {}
            by_destination: dict[str, RemoteFile] = {}
            destination_keys: dict[str, str] = {}
            for index, remote_file in enumerate(selected_files):
                download_path = staging_dir / f"download-{index}"
                self.downloader.download_to(remote_file, download_path)
                if not download_path.is_file():
                    raise PluginManagerError(
                        f"Downloader did not create a file for {remote_file.source_path}"
                    )
                if download_path.stat().st_size == 0:
                    raise PluginManagerError(
                        f"Downloaded an empty file for {plugin.name}: {remote_file.source_path}"
                    )
                source_digest = sha256_file(download_path)
                if source_digest is None:
                    raise PluginManagerError(
                        f"Could not read staged download for {remote_file.source_path}"
                    )
                if (
                    remote_file.expected_sha256 is not None
                    and source_digest != remote_file.expected_sha256.casefold()
                ):
                    raise PluginManagerError(
                        f"SHA-256 checksum mismatch for {remote_file.source_path}: "
                        f"expected {remote_file.expected_sha256}, got {source_digest}"
                    )

                if remote_file.is_archive:
                    prepared_files = _extract_archive(
                        remote_file,
                        download_path,
                        staging_dir,
                        index,
                    )
                else:
                    prepared_files = [
                        (
                            remote_file.destination_name,
                            download_path,
                            InstalledFile(
                                source_path=remote_file.source_path,
                                destination_name=remote_file.destination_name,
                                is_release=remote_file.is_release,
                                sha256=source_digest,
                                release_tag=remote_file.release_tag,
                                provider_sha256=remote_file.expected_sha256,
                            ),
                        )
                    ]

                for destination, staged_path, installed_file in prepared_files:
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
                    os.chmod(staged_path, 0o644)
                    staged[destination] = (staged_path, installed_file)

            if not staged:
                raise PluginManagerError(f"No JavaScript files found for {plugin.name}")

            self._check_file_ownership(plugin.id, by_destination, state, existing, force=force)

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


def _extract_archive(
    remote_file: RemoteFile,
    archive_path: Path,
    staging_dir: Path,
    archive_index: int,
) -> list[tuple[str, Path, InstalledFile]]:
    try:
        with zipfile.ZipFile(archive_path) as archive:
            members = archive.infolist()
            if len(members) > _MAX_ARCHIVE_MEMBERS:
                raise PluginManagerError(
                    f"ZIP release asset {remote_file.source_path} has too many entries"
                )

            javascript_members: list[tuple[zipfile.ZipInfo, str, str]] = []
            declared_size = 0
            destination_keys: set[str] = set()
            for member in members:
                normalized_path = member.filename.replace("\\", "/")
                path = PurePosixPath(normalized_path)
                first_component = normalized_path.split("/", maxsplit=1)[0]
                if (
                    path.is_absolute()
                    or any(part == ".." for part in path.parts)
                    or ":" in first_component
                ):
                    raise PluginManagerError(
                        f"ZIP release asset {remote_file.source_path} contains an unsafe path"
                    )

                mode = member.external_attr >> 16
                file_type = stat.S_IFMT(mode)
                if stat.S_ISLNK(mode):
                    raise PluginManagerError(
                        f"ZIP release asset {remote_file.source_path} contains a symlink"
                    )
                if member.is_dir() or path.suffix.casefold() != ".js":
                    continue
                if file_type and file_type != stat.S_IFREG:
                    raise PluginManagerError(
                        f"ZIP release asset {remote_file.source_path} contains a non-file "
                        "JavaScript entry"
                    )
                if member.flag_bits & 0x1:
                    raise PluginManagerError(
                        f"ZIP release asset {remote_file.source_path} contains an encrypted file"
                    )
                if member.file_size == 0:
                    raise PluginManagerError(
                        f"ZIP release asset {remote_file.source_path} contains an empty "
                        f"JavaScript file: {path.name}"
                    )

                destination = RemoteFile(path.name, "").destination_name
                destination_key = _destination_key(destination)
                if destination_key in destination_keys:
                    raise FileConflictError(
                        f"ZIP release asset {remote_file.source_path} contains multiple "
                        f"JavaScript files named {destination!r}"
                    )
                destination_keys.add(destination_key)
                declared_size += member.file_size
                if declared_size > _MAX_ARCHIVE_JS_BYTES:
                    raise PluginManagerError(
                        f"ZIP release asset {remote_file.source_path} expands beyond the "
                        f"{_MAX_ARCHIVE_JS_BYTES}-byte JavaScript limit"
                    )
                javascript_members.append((member, path.as_posix(), destination))

            if not javascript_members:
                raise PluginManagerError(
                    f"ZIP release asset {remote_file.source_path} contains no JavaScript files"
                )

            prepared: list[tuple[str, Path, InstalledFile]] = []
            written_total = 0
            for member_index, (member, member_path, destination) in enumerate(javascript_members):
                staged_path = staging_dir / f"archive-{archive_index}-{member_index}"
                written_file = 0
                with archive.open(member) as source, staged_path.open("wb") as target:
                    while chunk := source.read(_ARCHIVE_READ_CHUNK_BYTES):
                        written_file += len(chunk)
                        written_total += len(chunk)
                        if written_file > member.file_size or written_total > _MAX_ARCHIVE_JS_BYTES:
                            raise PluginManagerError(
                                f"ZIP release asset {remote_file.source_path} expands beyond "
                                f"the {_MAX_ARCHIVE_JS_BYTES}-byte JavaScript limit"
                            )
                        target.write(chunk)
                if written_file != member.file_size:
                    raise PluginManagerError(
                        f"ZIP release asset {remote_file.source_path} has a truncated "
                        "JavaScript file"
                    )
                digest = sha256_file(staged_path)
                if digest is None:
                    raise PluginManagerError(
                        f"Could not read extracted file {member_path} from "
                        f"{remote_file.source_path}"
                    )
                prepared.append(
                    (
                        destination,
                        staged_path,
                        InstalledFile(
                            source_path=remote_file.source_path,
                            destination_name=destination,
                            is_release=remote_file.is_release,
                            sha256=digest,
                            release_tag=remote_file.release_tag,
                            provider_sha256=remote_file.expected_sha256,
                            archive_member_path=member_path,
                        ),
                    )
                )
            return prepared
    except PluginManagerError:
        raise
    except (
        zipfile.BadZipFile,
        OSError,
        RuntimeError,
        EOFError,
        NotImplementedError,
        ValueError,
        struct.error,
        zlib.error,
    ) as exc:
        raise PluginManagerError(
            f"Could not read ZIP release asset {remote_file.source_path}: {exc}"
        ) from exc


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
