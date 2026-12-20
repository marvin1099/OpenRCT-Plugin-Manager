"""Application services joining registry, repository, manifest, and installer."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unicodedata import normalize

from .errors import AmbiguousPluginError, PluginManagerError, PluginNotFoundError
from .github import GitHubClient
from .hashing import sha256_file
from .http_client import UrllibHttpClient
from .ignore import load_default_ignore_names, normalize_plugin_name
from .installer import PluginInstaller
from .models import (
    AppState,
    DoctorReport,
    FileHealth,
    Installation,
    InstalledFile,
    Plugin,
    RemoteFile,
    Repository,
)
from .registry import PluginRegistry
from .storage import JsonCache, StateStore, default_cache_path, default_plugin_directory

COMPANION_PLUGIN_ID = "openrct-plugin-companion"
COMPANION_REPOSITORY_URL = "https://github.com/marvin1099/OpenRCT-Plugin-Companion"
COMPANION_RELEASE_ASSET = "openrct-plugin-companion.js"


class PluginManager:
    """High-level operations used by the command-line interface."""

    def __init__(
        self,
        plugin_dir: Path,
        state_store: StateStore,
        state: AppState,
        registry: PluginRegistry,
        github: GitHubClient,
    ) -> None:
        self.plugin_dir = plugin_dir
        self.state_store = state_store
        self.state = state
        self.registry = registry
        self.github = github
        self.installer = PluginInstaller(plugin_dir, github)
        self.default_ignored_plugins = load_default_ignore_names()

    @classmethod
    def create(
        cls,
        *,
        plugin_dir: Path | None = None,
        state_file: Path | None = None,
        cache_file: Path | None = None,
        timeout_seconds: float = 20.0,
    ) -> PluginManager:
        target_dir = (plugin_dir or default_plugin_directory()).expanduser().resolve()
        state_path = state_file or target_dir / ".openrct-plugin-pm.json"
        cache_path = cache_file or default_cache_path()
        state_store = StateStore(
            state_path,
            target_dir,
            legacy_path=target_dir / "orct-pldl.json",
        )
        state = state_store.load()
        http = UrllibHttpClient(timeout_seconds)
        cache = JsonCache(cache_path)
        return cls(
            target_dir,
            state_store,
            state,
            PluginRegistry(http, cache),
            GitHubClient(http, cache),
        )

    def search(
        self,
        query: str,
        *,
        force: bool = False,
        include_ignored: bool = False,
    ) -> list[Plugin]:
        plugins = self.registry.search(query, force=force)
        return self._filter_ignored(plugins, include_ignored=include_ignored)

    def list_plugins(
        self,
        *,
        force: bool = False,
        include_ignored: bool = False,
    ) -> list[Plugin]:
        plugins = self.registry.list_plugins(force=force)
        return self._filter_ignored(plugins, include_ignored=include_ignored)

    def ignored_plugins(self) -> list[str]:
        """Return the effective curated and user-added ignore names."""
        removed = {normalize_plugin_name(name) for name in self.state.ignored_plugins_removed}
        names: dict[str, str] = {}
        for name in (*self.default_ignored_plugins, *self.state.ignored_plugins_added):
            key = normalize_plugin_name(name)
            if key and key not in removed:
                names.setdefault(key, name)
        return sorted(names.values(), key=str.casefold)

    def is_ignored_plugin(self, name: str) -> bool:
        key = normalize_plugin_name(name)
        return bool(key) and any(
            normalize_plugin_name(ignored) == key for ignored in self.ignored_plugins()
        )

    def add_ignored_plugin(self, name: str) -> bool:
        clean_name = name.strip()
        key = normalize_plugin_name(clean_name)
        if not key:
            raise PluginManagerError("An ignored plugin name cannot be empty.")
        if self.is_ignored_plugin(clean_name):
            return False

        self.state.ignored_plugins_removed = [
            item
            for item in self.state.ignored_plugins_removed
            if normalize_plugin_name(item) != key
        ]
        if not any(normalize_plugin_name(item) == key for item in self.default_ignored_plugins):
            self.state.ignored_plugins_added.append(clean_name)
        self.state_store.save(self.state)
        return True

    def remove_ignored_plugin(self, name: str) -> bool:
        key = normalize_plugin_name(name)
        if not key or not self.is_ignored_plugin(name):
            return False

        previous_count = len(self.state.ignored_plugins_added)
        self.state.ignored_plugins_added = [
            item for item in self.state.ignored_plugins_added if normalize_plugin_name(item) != key
        ]
        bundled_name = next(
            (item for item in self.default_ignored_plugins if normalize_plugin_name(item) == key),
            None,
        )
        if bundled_name and not any(
            normalize_plugin_name(item) == key for item in self.state.ignored_plugins_removed
        ):
            self.state.ignored_plugins_removed.append(bundled_name)
        self.state_store.save(self.state)
        return previous_count != len(self.state.ignored_plugins_added) or bundled_name is not None

    def doctor(self) -> DoctorReport:
        """Audit managed files without changing the manifest or plugin directory."""
        checks: list[FileHealth] = []
        managed_names: set[str] = set()
        for installation in sorted(
            self.state.installations.values(),
            key=lambda item: (item.name.casefold(), item.plugin_id),
        ):
            for installed_file in installation.files:
                destination = installed_file.destination_name
                managed_names.add(_destination_key(destination))
                path = self.plugin_dir / destination
                actual_sha256: str | None = None
                if path.is_symlink():
                    status = "symlink"
                elif not path.exists():
                    status = "missing"
                elif not path.is_file():
                    status = "not_file"
                else:
                    actual_sha256 = sha256_file(path)
                    if actual_sha256 is None:
                        status = "unreadable"
                    elif installed_file.sha256 is None:
                        status = "unverified"
                    elif actual_sha256 == installed_file.sha256:
                        status = "unchanged"
                    else:
                        status = "modified"
                checks.append(
                    FileHealth(
                        plugin_id=installation.plugin_id,
                        plugin_name=installation.name,
                        file=destination,
                        status=status,
                        expected_sha256=installed_file.sha256,
                        actual_sha256=actual_sha256,
                        provider_sha256=installed_file.provider_sha256,
                    )
                )

        unmanaged_js_files = (
            tuple(
                sorted(
                    path.name
                    for path in self.plugin_dir.iterdir()
                    if path.suffix.casefold() == ".js"
                    and (path.is_file() or path.is_symlink())
                    and _destination_key(path.name) not in managed_names
                )
            )
            if self.plugin_dir.is_dir()
            else ()
        )
        return DoctorReport(
            plugin_dir=str(self.plugin_dir),
            plugin_directory_exists=self.plugin_dir.exists(),
            plugin_directory_is_directory=self.plugin_dir.is_dir(),
            files=tuple(checks),
            unmanaged_js_files=unmanaged_js_files,
            unresolved_legacy=tuple(self.state.unresolved_legacy),
        )

    def get_install_options(
        self,
        plugin: Plugin,
        *,
        force: bool = False,
        include_repository: bool = False,
    ) -> tuple[Repository, list[RemoteFile]]:
        repository, files = self._repository_files(
            plugin,
            force=force,
            include_repository=include_repository,
        )
        return repository, files

    def find_install_candidates(
        self,
        selector: str,
        *,
        force: bool = False,
        include_ignored: bool = False,
    ) -> list[Plugin]:
        matches = self.registry.find_matches(selector, force=force)
        if include_ignored or any(plugin.id == selector for plugin in matches):
            return matches
        visible = self._filter_ignored(matches)
        if not visible and any(
            normalize_plugin_name(plugin.name) == normalize_plugin_name(selector)
            and self.is_ignored_plugin(plugin.name)
            for plugin in matches
        ):
            raise PluginNotFoundError(
                f"{selector!r} is on the ignore list. "
                "Use its registry ID to install it intentionally."
            )
        return visible

    def _filter_ignored(
        self,
        plugins: list[Plugin],
        *,
        include_ignored: bool = False,
    ) -> list[Plugin]:
        if include_ignored:
            return plugins
        ignored = {normalize_plugin_name(name) for name in self.ignored_plugins()}
        return [plugin for plugin in plugins if normalize_plugin_name(plugin.name) not in ignored]

    def install(
        self,
        plugin: Plugin,
        repository: Repository,
        files: Sequence[RemoteFile],
    ) -> Installation:
        if plugin.id in self.state.installations:
            raise PluginManagerError(f"{plugin.name} is already installed; use 'update' instead.")
        installation = self.installer.install(
            plugin,
            repository,
            list(files),
            self.state,
            persist=lambda installed: self._save_installation(installed, resolve_legacy=True),
        )
        return installation

    def update(
        self,
        selector: str | None = None,
        *,
        force: bool = False,
        refresh: bool = False,
    ) -> list[tuple[Installation | None, str]]:
        targets = self._resolve_installed(selector)
        results: list[tuple[Installation | None, str]] = []
        plugins = self.registry.list_plugins(force=refresh)
        for old_installation in targets:
            try:
                plugin = self.registry.resolve(old_installation.plugin_id, plugins)
                repository, available_files = self._repository_files(
                    plugin,
                    force=refresh,
                    fallback_url=old_installation.github_url,
                    include_repository=any(
                        not installed_file.is_release for installed_file in old_installation.files
                    ),
                )
                by_key = {remote_file.key: remote_file for remote_file in available_files}
                selected: list[RemoteFile] = []
                selected_keys: set[tuple[bool, str, str | None]] = set()
                retained = []
                for old_file in old_installation.files:
                    if old_file.archive_member_path:
                        asset_key = (old_file.is_release, old_file.source_path, None)
                        match = by_key.get(asset_key)
                    else:
                        match = by_key.get(old_file.key)
                    if match is None:
                        retained.append(old_file)
                    elif match.key not in selected_keys:
                        selected.append(match)
                        selected_keys.add(match.key)
                installed_release_assets = {
                    installed_file.source_path
                    for installed_file in old_installation.files
                    if installed_file.is_release
                }
                available_release_files = [
                    remote_file for remote_file in available_files if remote_file.is_release
                ]
                missing_release_assets = {
                    installed_file.source_path
                    for installed_file in retained
                    if installed_file.is_release
                }
                if (
                    len(installed_release_assets) == 1
                    and len(missing_release_assets) == 1
                    and len(available_release_files) == 1
                ):
                    # A single release asset can be safely tracked across a
                    # publisher's versioned filename change.
                    missing_asset = next(iter(missing_release_assets))
                    retained = [
                        item
                        for item in retained
                        if not (item.is_release and item.source_path == missing_asset)
                    ]
                    replacement = available_release_files[0]
                    if replacement.key not in selected_keys:
                        selected.append(replacement)
                        selected_keys.add(replacement.key)
                if not selected:
                    message = (
                        f"{old_installation.name}: no installed JavaScript assets are currently "
                        "published; kept existing files"
                    )
                    results.append((None, message))
                    continue

                updated = self.installer.install(
                    plugin,
                    repository,
                    selected,
                    self.state,
                    existing=old_installation,
                    retained_files=tuple(retained),
                    force=force,
                    persist=self._save_installation,
                )
                current = _same_file_contents(old_installation, updated)
                message = (
                    f"{plugin.name}: already current" if current else f"{plugin.name}: updated"
                )
                results.append((updated, message))
            except PluginManagerError as exc:
                results.append((None, f"{old_installation.name}: {exc}"))
        return results

    def remove(self, selector: str) -> tuple[Installation, list[str]]:
        installation = self._resolve_installed(selector)[0]
        preserved = self.installer.remove(
            installation,
            self.state,
            persist=lambda _preserved: self._remove_installation(installation),
        )
        return installation, preserved

    def ensure_companion(self, *, refresh: bool = False) -> tuple[Installation, str]:
        """Install/update the fixed companion release without replacing user-owned bytes."""
        plugin = Plugin(
            id=COMPANION_PLUGIN_ID,
            name="OpenRCT-Plugin-Companion",
            author="Marvin",
        )
        repository = self.github.get_repository(COMPANION_REPOSITORY_URL, force=refresh)
        assets = self.github.list_files(repository, force=refresh)
        remote_file = next(
            (
                item
                for item in assets
                if item.is_release
                and not item.is_archive
                and item.destination_name == COMPANION_RELEASE_ASSET
            ),
            None,
        )
        if remote_file is None:
            raise PluginNotFoundError(
                "The companion release does not contain openrct-plugin-companion.js."
            )

        existing = self.state.installations.get(COMPANION_PLUGIN_ID)
        if existing and remote_file.release_tag:
            current_file = next(
                (
                    item
                    for item in existing.files
                    if item.destination_name == COMPANION_RELEASE_ASSET
                ),
                None,
            )
            path = self.plugin_dir / COMPANION_RELEASE_ASSET
            if (
                current_file
                and current_file.source_path == remote_file.source_path
                and current_file.release_tag == remote_file.release_tag
                and current_file.sha256
                and path.is_file()
                and not path.is_symlink()
                and sha256_file(path) == current_file.sha256
            ):
                return existing, "current"

        installation = self.installer.install(
            plugin,
            repository,
            [remote_file],
            self.state,
            existing=existing,
            persist=lambda installed: self._save_installation(
                installed,
                resolve_legacy=existing is None,
            ),
        )
        return installation, "installed" if existing is None else "updated"

    def _save_installation(
        self,
        installation: Installation,
        *,
        resolve_legacy: bool = False,
    ) -> None:
        previous = self.state.installations.get(installation.plugin_id)
        previous_unresolved = self.state.unresolved_legacy
        self.state.installations[installation.plugin_id] = installation
        if resolve_legacy:
            self.state.unresolved_legacy = [
                item
                for item in previous_unresolved
                if not _legacy_record_covered_by_installation(item, installation)
            ]
        try:
            self.state_store.save(self.state)
        except BaseException:
            if previous is None:
                self.state.installations.pop(installation.plugin_id, None)
            else:
                self.state.installations[installation.plugin_id] = previous
            self.state.unresolved_legacy = previous_unresolved
            raise

    def _remove_installation(self, installation: Installation) -> None:
        removed = self.state.installations.pop(installation.plugin_id)
        try:
            self.state_store.save(self.state)
        except BaseException:
            self.state.installations[installation.plugin_id] = removed
            raise

    def _resolve_installed(self, selector: str | None) -> list[Installation]:
        installations = list(self.state.installations.values())
        if selector is None:
            if not installations:
                raise PluginNotFoundError("No managed plugins are installed.")
            return installations

        exact_id = self.state.installations.get(selector)
        if exact_id:
            return [exact_id]
        title = selector.strip().casefold()
        if not title:
            raise PluginNotFoundError("A plugin ID or title is required.")
        exact_matches = [item for item in installations if item.name.casefold() == title]
        if exact_matches:
            return self._unique_installation_match(selector, exact_matches)
        unresolved = [
            item
            for item in self.state.unresolved_legacy
            if str(item.get("name") or "").strip().casefold() == title
        ]
        if unresolved:
            raise PluginManagerError(
                f"{selector!r} is an unresolved legacy install. It was not matched "
                "automatically because its registry identity is ambiguous; inspect the "
                "migration note in the state file before updating or removing it."
            )

        prefix_matches = [item for item in installations if item.name.casefold().startswith(title)]
        if prefix_matches:
            return self._unique_installation_match(selector, prefix_matches)
        substring_matches = [item for item in installations if title in item.name.casefold()]
        if substring_matches:
            return self._unique_installation_match(selector, substring_matches)
        raise PluginNotFoundError(f"No managed installation matches {selector!r}.")

    @staticmethod
    def _unique_installation_match(
        selector: str,
        matches: list[Installation],
    ) -> list[Installation]:
        if len(matches) == 1:
            return matches
        candidates = [
            Plugin(id=item.plugin_id, name=item.name, author=item.author) for item in matches
        ]
        raise AmbiguousPluginError(selector, candidates)

    def _repository_files(
        self,
        plugin: Plugin,
        *,
        force: bool,
        fallback_url: str = "",
        include_repository: bool = False,
    ) -> tuple[Repository, list[RemoteFile]]:
        details = self.registry.get_details(plugin.id, force=force)
        github_url = str(details.get("url") or fallback_url)
        if not github_url:
            raise PluginManagerError(
                f"The plugin registry did not provide a GitHub URL for {plugin.name}."
            )
        repository = self.github.get_repository(github_url, force=force)
        return repository, self.github.list_files(
            repository,
            force=force,
            include_repository=include_repository,
        )


def _same_file_contents(previous: Installation, current: Installation) -> bool:
    previous_hashes = {item.destination_name: item.sha256 for item in previous.files}
    current_hashes = {item.destination_name: item.sha256 for item in current.files}
    return (
        bool(previous_hashes)
        and all(previous_hashes.values())
        and previous_hashes == current_hashes
    )


def _legacy_record_covered_by_installation(
    legacy: dict[str, Any],
    installation: Installation,
) -> bool:
    if str(legacy.get("name") or "").casefold() != installation.name.casefold():
        return False
    raw_files = legacy.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        return False

    installed_files = {
        _destination_key(item.destination_name): item.is_release for item in installation.files
    }
    for raw_file in raw_files:
        if not isinstance(raw_file, dict):
            return False
        try:
            legacy_file = InstalledFile.from_dict(raw_file)
        except ValueError:
            return False
        if (
            installed_files.get(_destination_key(legacy_file.destination_name))
            != legacy_file.is_release
        ):
            return False
    return True


def _destination_key(name: str) -> str:
    return normalize("NFC", name).casefold()
