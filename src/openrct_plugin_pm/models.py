"""Small immutable domain models and versioned state serialization."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from .hashing import sha256_file


def _optional_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class Plugin:
    """A plugin as indexed by openrct2plugins.org."""

    id: str
    name: str
    description: str = ""
    author: str = ""
    stars: int = 0
    submitted_at: int | None = None
    updated_at: int | None = None
    tags: tuple[str, ...] = ()

    @classmethod
    def from_api(cls, identifier: str, payload: dict[str, Any]) -> Plugin:
        plugin_id = str(payload.get("id") or identifier).strip()
        name = str(payload.get("name") or "").strip()
        if not plugin_id or not name:
            raise ValueError("Plugin API record is missing its ID or name")

        raw_tags = payload.get("tags", [])
        tags = (
            tuple(
                str(tag.get("tag") or "") if isinstance(tag, dict) else str(tag) for tag in raw_tags
            )
            if isinstance(raw_tags, list)
            else ()
        )

        return cls(
            id=plugin_id,
            name=name,
            description=str(payload.get("description") or ""),
            author=str(payload.get("username") or ""),
            stars=_optional_int(payload.get("stargazers")) or 0,
            submitted_at=_optional_int(payload.get("submittedAt")),
            updated_at=_optional_int(payload.get("updatedAt")),
            tags=tuple(tag for tag in tags if tag),
        )


@dataclass(frozen=True, slots=True)
class Repository:
    """GitHub repository metadata needed to enumerate plugin files."""

    owner: str
    name: str
    default_branch: str
    html_url: str
    updated_at: int | None = None


@dataclass(frozen=True, slots=True)
class RemoteFile:
    """A selectable JavaScript file or ZIP bundle from a release or repository tree."""

    source_path: str
    download_url: str
    is_release: bool = False
    api_blob: bool = False
    expected_sha256: str | None = None
    release_tag: str | None = None
    is_archive: bool = False

    @property
    def key(self) -> tuple[bool, str, str | None]:
        return self.is_release, self.source_path, None

    @property
    def destination_name(self) -> str:
        # GitHub paths are POSIX paths even when the manager runs on Windows.
        name = PurePosixPath(self.source_path.replace("\\", "/")).name
        return _validate_destination_name(name)


@dataclass(frozen=True, slots=True)
class InstalledFile:
    """A local file owned by one installed plugin."""

    source_path: str
    destination_name: str
    is_release: bool
    sha256: str | None
    release_tag: str | None = None
    provider_sha256: str | None = None
    archive_member_path: str | None = None

    @property
    def key(self) -> tuple[bool, str, str | None]:
        return self.is_release, self.source_path, self.archive_member_path

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InstalledFile:
        source_path = str(data.get("source_path") or data.get("path") or "")
        destination_name = str(
            data.get("destination_name")
            or data.get("clean_name")
            or PurePosixPath(source_path.replace("\\", "/")).name
        )
        destination_name = _validate_destination_name(destination_name)
        return cls(
            source_path=source_path,
            destination_name=destination_name,
            is_release=bool(data.get("is_release", data.get("release", False))),
            sha256=str(data["sha256"]) if data.get("sha256") else None,
            release_tag=str(data["release_tag"]) if data.get("release_tag") else None,
            provider_sha256=(str(data["provider_sha256"]) if data.get("provider_sha256") else None),
            archive_member_path=(
                str(data["archive_member_path"]) if data.get("archive_member_path") else None
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_path": self.source_path,
            "destination_name": self.destination_name,
            "is_release": self.is_release,
            "sha256": self.sha256,
            "release_tag": self.release_tag,
            "provider_sha256": self.provider_sha256,
            "archive_member_path": self.archive_member_path,
        }


@dataclass(frozen=True, slots=True)
class Installation:
    """An installed plugin, keyed by its stable registry ID—not its title."""

    plugin_id: str
    name: str
    author: str
    github_url: str
    installed_at: int
    remote_updated_at: int | None
    files: tuple[InstalledFile, ...]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Installation:
        return cls(
            plugin_id=str(data["plugin_id"]),
            name=str(data.get("name") or "Unknown plugin"),
            author=str(data.get("author") or ""),
            github_url=str(data.get("github_url") or ""),
            installed_at=int(data.get("installed_at") or 0),
            remote_updated_at=_optional_int(data.get("remote_updated_at")),
            files=tuple(
                InstalledFile.from_dict(item)
                for item in data.get("files", [])
                if isinstance(item, dict)
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "name": self.name,
            "author": self.author,
            "github_url": self.github_url,
            "installed_at": self.installed_at,
            "remote_updated_at": self.remote_updated_at,
            "files": [item.to_dict() for item in self.files],
        }


@dataclass(frozen=True, slots=True)
class FileHealth:
    """Read-only audit result for one manifest-owned file."""

    plugin_id: str
    plugin_name: str
    file: str
    status: str
    expected_sha256: str | None
    actual_sha256: str | None
    provider_sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "plugin_name": self.plugin_name,
            "file": self.file,
            "status": self.status,
            "expected_sha256": self.expected_sha256,
            "actual_sha256": self.actual_sha256,
            "provider_sha256": self.provider_sha256,
        }


@dataclass(frozen=True, slots=True)
class DoctorReport:
    """Filesystem and manifest audit; no files are changed by producing it."""

    plugin_dir: str
    plugin_directory_exists: bool
    plugin_directory_is_directory: bool
    files: tuple[FileHealth, ...]
    unmanaged_js_files: tuple[str, ...]
    unresolved_legacy: tuple[dict[str, Any], ...]

    @property
    def healthy(self) -> bool:
        directory_healthy = not self.plugin_directory_exists or self.plugin_directory_is_directory
        files_healthy = all(item.status in {"unchanged", "unverified"} for item in self.files)
        return directory_healthy and files_healthy

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_dir": self.plugin_dir,
            "plugin_directory_exists": self.plugin_directory_exists,
            "plugin_directory_is_directory": self.plugin_directory_is_directory,
            "healthy": self.healthy,
            "files": [item.to_dict() for item in self.files],
            "unmanaged_js_files": list(self.unmanaged_js_files),
            "unresolved_legacy": [dict(item) for item in self.unresolved_legacy],
        }


@dataclass(slots=True)
class AppState:
    """Versioned local install manifest."""

    installations: dict[str, Installation] = field(default_factory=dict)
    unresolved_legacy: list[dict[str, Any]] = field(default_factory=list)
    ignored_plugins_added: list[str] = field(default_factory=list)
    ignored_plugins_removed: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any], plugin_dir: Path) -> AppState:
        version = _optional_int(data.get("schema_version")) or 0
        if version >= 2:
            raw_installations = data.get("installations", {})
            if not isinstance(raw_installations, dict):
                raise ValueError("'installations' must be an object")
            installations = {
                str(plugin_id): Installation.from_dict(record)
                for plugin_id, record in raw_installations.items()
                if isinstance(record, dict)
            }
            legacy = data.get("unresolved_legacy", [])
            ignored_added = data.get("ignored_plugins_added", [])
            ignored_removed = data.get("ignored_plugins_removed", [])
            if not isinstance(ignored_added, list) or any(
                not isinstance(name, str) for name in ignored_added
            ):
                raise ValueError("'ignored_plugins_added' must be an array of names")
            if not isinstance(ignored_removed, list) or any(
                not isinstance(name, str) for name in ignored_removed
            ):
                raise ValueError("'ignored_plugins_removed' must be an array of names")
            return cls(
                installations=installations,
                unresolved_legacy=[item for item in legacy if isinstance(item, dict)],
                ignored_plugins_added=[name.strip() for name in ignored_added if name.strip()],
                ignored_plugins_removed=[name.strip() for name in ignored_removed if name.strip()],
            )
        return cls._migrate_legacy(data, plugin_dir)

    @classmethod
    def _migrate_legacy(cls, data: dict[str, Any], plugin_dir: Path) -> AppState:
        """Migrate only unique name matches; ambiguous records remain untouched."""
        online = data.get("online_plugins", [])
        local = data.get("local_plugins", [])
        online_by_name: dict[str, list[dict[str, Any]]] = {}
        for plugin in online if isinstance(online, list) else []:
            if isinstance(plugin, dict):
                key = str(plugin.get("name") or "").casefold()
                online_by_name.setdefault(key, []).append(plugin)

        installations: dict[str, Installation] = {}
        unresolved: list[dict[str, Any]] = []
        for old in local if isinstance(local, list) else []:
            if not isinstance(old, dict):
                continue
            name = str(old.get("name") or "Unknown plugin")
            matches = online_by_name.get(name.casefold(), [])
            plugin_id = str(matches[0].get("url_identifier") or "") if len(matches) == 1 else ""
            if not plugin_id:
                unresolved.append(
                    {
                        **old,
                        "migration_status": "ambiguous" if len(matches) > 1 else "unmatched",
                    }
                )
                continue

            installed_files: list[InstalledFile] = []
            try:
                for raw_file in old.get("files", []):
                    if not isinstance(raw_file, dict):
                        continue
                    item = InstalledFile.from_dict(raw_file)
                    path = plugin_dir / item.destination_name
                    digest = sha256_file(path) if path.is_file() else None
                    installed_files.append(
                        InstalledFile(
                            source_path=item.source_path,
                            destination_name=item.destination_name,
                            is_release=item.is_release,
                            sha256=digest,
                        )
                    )
            except ValueError:
                unresolved.append({**old, "migration_status": "invalid-file-path"})
                continue

            remote = matches[0]
            installation = Installation(
                plugin_id=plugin_id,
                name=name,
                author=str(remote.get("author") or ""),
                github_url=str(remote.get("github_url") or ""),
                installed_at=int(old.get("download_time") or 0),
                remote_updated_at=_optional_int(old.get("last_updated")),
                files=tuple(installed_files),
            )

            # Older releases could create multiple rows for one plugin. Combine
            # their file records under the stable registry identity.
            previous = installations.get(plugin_id)
            if previous:
                merged = {item.destination_name: item for item in previous.files}
                merged.update({item.destination_name: item for item in installation.files})
                installation = Installation(
                    plugin_id=plugin_id,
                    name=installation.name,
                    author=installation.author,
                    github_url=installation.github_url,
                    installed_at=max(previous.installed_at, installation.installed_at),
                    remote_updated_at=installation.remote_updated_at,
                    files=tuple(merged.values()),
                )
            installations[plugin_id] = installation

        return cls(installations=installations, unresolved_legacy=unresolved)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 3,
            "installations": {
                plugin_id: installation.to_dict()
                for plugin_id, installation in sorted(self.installations.items())
            },
            "unresolved_legacy": self.unresolved_legacy,
            "ignored_plugins_added": self.ignored_plugins_added,
            "ignored_plugins_removed": self.ignored_plugins_removed,
        }


def _validate_destination_name(name: str) -> str:
    if (
        name in {"", ".", ".."}
        or PurePosixPath(name.replace("\\", "/")).name != name
        or any(ord(character) < 32 or character in '<>:"/\\|?*' for character in name)
        or name.endswith((" ", "."))
    ):
        raise ValueError(f"Plugin file name is not portable: {name!r}")
    if name.split(".", maxsplit=1)[0].upper() in {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{number}" for number in range(1, 10)),
        *(f"LPT{number}" for number in range(1, 10)),
    }:
        raise ValueError(f"Plugin file name is reserved on Windows: {name!r}")
    return name
