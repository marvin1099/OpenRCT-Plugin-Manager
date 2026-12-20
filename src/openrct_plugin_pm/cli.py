"""Command-line interface for OpenRCT2 Plugin PM."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .autostart import autostart_status, disable_autostart, enable_autostart
from .errors import (
    AmbiguousPluginError,
    PluginManagerError,
    PluginNotFoundError,
    SelectionRequiredError,
)
from .manager import PluginManager
from .models import DoctorReport, Plugin, RemoteFile
from .serve import DEFAULT_PORT, serve
from .storage import default_plugin_directory


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="openrct-plugin-manager",
        description="Search, install, update, and remove OpenRCT2 plugins.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    _add_common_options(parser)

    commands = parser.add_subparsers(dest="command", required=True)
    command_parsers: list[argparse.ArgumentParser] = []

    search = commands.add_parser("search", help="search the online plugin index")
    command_parsers.append(search)
    search.add_argument(
        "query",
        nargs="*",
        help="words matched against name, author, description, or tags",
    )
    search.add_argument("--refresh", action="store_true", help="refresh cached API results")
    search.add_argument("--limit", type=int, default=50, help="maximum number of results to print")
    search.add_argument(
        "--include-ignored",
        action="store_true",
        help="include plugins hidden by the default or local ignore list",
    )

    catalog = commands.add_parser("catalog", help="list plugins in the online index")
    command_parsers.append(catalog)
    catalog.add_argument("--refresh", action="store_true", help="refresh cached API results")
    catalog.add_argument("--limit", type=int, default=50, help="maximum number of results to print")
    catalog.add_argument(
        "--include-ignored",
        action="store_true",
        help="include plugins hidden by the default or local ignore list",
    )

    ignore = commands.add_parser("ignore", help="manage locally ignored plugin names")
    command_parsers.append(ignore)
    ignore.add_argument("action", choices=("list", "add", "remove"))
    ignore.add_argument("name", nargs="?", help="plugin name to add or remove")

    installed = commands.add_parser("installed", help="list managed local installations")
    command_parsers.append(installed)

    doctor = commands.add_parser("doctor", help="audit managed plugin files without changing them")
    command_parsers.append(doctor)

    install = commands.add_parser("install", help="install a plugin by ID or title text")
    command_parsers.append(install)
    install.add_argument(
        "plugin",
        help="registry ID or title text (matched exactly, by prefix, then substring)",
    )
    selection = install.add_mutually_exclusive_group()
    selection.add_argument(
        "--file",
        dest="file_selections",
        action="append",
        help="file number from the displayed list; repeat to select multiple files",
    )
    selection.add_argument(
        "--all",
        action="store_true",
        help="install every listed JavaScript file",
    )
    install.add_argument("--refresh", action="store_true", help="refresh cached API results")
    install.add_argument(
        "--include-repository",
        action="store_true",
        help="also list JavaScript files from the repository's default branch",
    )
    install.add_argument(
        "--dry-run",
        action="store_true",
        help="preview selected files without downloading or installing them",
    )

    update = commands.add_parser("update", help="update installed plugins by ID or title text")
    command_parsers.append(update)
    update.add_argument("plugin", nargs="?", help="registry ID or installed title text")
    update.add_argument(
        "--force",
        action="store_true",
        help="replace modified files owned by this plugin",
    )
    update.add_argument("--refresh", action="store_true", help="refresh cached API results")

    remove = commands.add_parser("remove", help="remove a managed plugin by ID or title text")
    command_parsers.append(remove)
    remove.add_argument("plugin", help="registry ID or installed title text")

    serve_command = commands.add_parser(
        "serve",
        help="run the loopback helper for the in-game companion",
        description=(
            "Run the foreground localhost helper. Mutating operations are disabled unless "
            "--allow-mutations is explicitly selected; loopback is not authentication."
        ),
    )
    command_parsers.append(serve_command)
    serve_command.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve_command.add_argument(
        "--allow-mutations",
        action="store_true",
        help="allow bounded plugin install/update/remove operations from any local process",
    )
    serve_command.add_argument("--from-autostart", action="store_true", help=argparse.SUPPRESS)

    autostart = commands.add_parser(
        "autostart",
        help="enable, disable, or inspect the login helper",
    )
    autostart_commands = autostart.add_subparsers(dest="autostart_command", required=True)
    autostart_enable = autostart_commands.add_parser("enable", help="start the helper at login")
    command_parsers.append(autostart_enable)
    autostart_enable.add_argument("--port", type=int, default=DEFAULT_PORT)
    autostart_enable.add_argument(
        "--allow-mutations",
        action="store_true",
        help="enable bounded mutations at login (requires a separate typed confirmation)",
    )
    autostart_commands.add_parser("disable", help="remove this helper's login registration")
    autostart_commands.add_parser("status", help="show this helper's login registration")

    for command_parser in command_parsers:
        _add_common_options(command_parser, suppress_defaults=True)

    return parser


def _add_common_options(
    parser: argparse.ArgumentParser,
    *,
    suppress_defaults: bool = False,
) -> None:
    default = argparse.SUPPRESS if suppress_defaults else None
    parser.add_argument(
        "--plugin-dir",
        type=Path,
        default=default,
        help=(
            "OpenRCT2 plugin directory (default: discover a native/Flatpak profile or use "
            "OPENRCT2_PLUGIN_DIR)"
        ),
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=default,
        help="install manifest path (default: .openrct-plugin-pm.json in the plugin directory)",
    )
    parser.add_argument("--cache-file", type=Path, default=default, help="API cache path")
    parser.add_argument(
        "--timeout",
        type=float,
        default=default if suppress_defaults else 20.0,
        help="HTTP timeout in seconds",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=default if suppress_defaults else False,
        help="emit command results as JSON on stdout",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "autostart":
            return _autostart_command(args)
        if args.plugin_dir is None:
            args.plugin_dir = default_plugin_directory()
        manager = PluginManager.create(
            plugin_dir=args.plugin_dir,
            state_file=args.state_file,
            cache_file=args.cache_file,
            timeout_seconds=args.timeout,
        )
        if args.command == "serve":
            serve(
                manager,
                port=args.port,
                allow_mutations=args.allow_mutations,
            )
        elif args.command == "search":
            plugins = manager.search(
                " ".join(args.query),
                force=args.refresh,
                include_ignored=args.include_ignored,
            )
            if args.json:
                _print_catalog_json(plugins, args.limit)
            else:
                _print_catalog(plugins, args.limit)
        elif args.command == "catalog":
            plugins = manager.list_plugins(
                force=args.refresh,
                include_ignored=args.include_ignored,
            )
            if args.json:
                _print_catalog_json(plugins, args.limit)
            else:
                _print_catalog(plugins, args.limit)
        elif args.command == "ignore":
            if args.action == "list":
                if args.name is not None:
                    raise PluginManagerError("'ignore list' does not take a plugin name.")
                names = manager.ignored_plugins()
                if args.json:
                    _print_json({"ignored_plugins": names})
                else:
                    print("Ignored plugin names:")
                    for name in names:
                        print(f"- {name}")
            else:
                if not args.name or not args.name.strip():
                    raise PluginManagerError(f"'ignore {args.action}' requires a plugin name.")
                if args.action == "add":
                    changed = manager.add_ignored_plugin(args.name)
                    result = "added" if changed else "already ignored"
                else:
                    changed = manager.remove_ignored_plugin(args.name)
                    result = "removed" if changed else "not ignored"
                if args.json:
                    _print_json({"name": args.name.strip(), "action": result})
                else:
                    print(f"{args.name.strip()}: {result}.")
        elif args.command == "installed":
            _print_installed(manager, json_output=args.json)
        elif args.command == "doctor":
            report = manager.doctor()
            if args.json:
                _print_json(report.to_dict())
            else:
                _print_doctor(report)
            return 0 if report.healthy else 1
        elif args.command == "install":
            completed = _install(
                manager,
                args.plugin,
                args.file_selections,
                args.all,
                args.refresh,
                include_repository=args.include_repository,
                dry_run=args.dry_run,
                json_output=args.json,
            )
            return 0 if completed else 2
        elif args.command == "update":
            try:
                results = manager.update(
                    args.plugin,
                    force=args.force,
                    refresh=args.refresh,
                )
            except AmbiguousPluginError as exc:
                selected = _choose_plugin(
                    args.plugin,
                    list(exc.candidates),
                    allow_prompt=not args.json,
                )
                if selected is None:
                    _print_cancelled(args.json, "Update")
                    return 2
                results = manager.update(selected.id, force=args.force, refresh=args.refresh)
            if args.json:
                _print_json(
                    {
                        "results": [
                            {
                                "plugin_id": installation.plugin_id if installation else None,
                                "name": installation.name if installation else None,
                                "success": installation is not None,
                                "message": message,
                            }
                            for installation, message in results
                        ]
                    }
                )
            else:
                for _installation, message in results:
                    print(message)
            return 1 if any(installation is None for installation, _ in results) else 0
        elif args.command == "remove":
            try:
                installation, preserved = manager.remove(args.plugin)
            except AmbiguousPluginError as exc:
                selected = _choose_plugin(
                    args.plugin,
                    list(exc.candidates),
                    allow_prompt=not args.json,
                )
                if selected is None:
                    _print_cancelled(args.json, "Removal")
                    return 2
                installation, preserved = manager.remove(selected.id)
            if args.json:
                _print_json(
                    {
                        "status": "removed",
                        "installation": installation.to_dict(),
                        "preserved_files": sorted(set(preserved)),
                    }
                )
            else:
                print(f"Removed {installation.name} (ID: {installation.plugin_id}).")
                if preserved:
                    print(
                        "Kept locally modified or inaccessible files: "
                        + ", ".join(sorted(set(preserved)))
                    )
        return 0
    except (PluginManagerError, OSError, ValueError, EOFError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


def _autostart_command(args: argparse.Namespace) -> int:
    if args.autostart_command == "status":
        status = autostart_status()
    elif args.autostart_command == "disable":
        status = disable_autostart()
    elif args.autostart_command == "enable":
        plugin_dir = args.plugin_dir or default_plugin_directory()
        if args.allow_mutations and not _confirm_mutation_autostart():
            return 2
        status = enable_autostart(
            port=args.port,
            plugin_dir=plugin_dir,
            allow_mutations=args.allow_mutations,
            state_file=args.state_file,
            cache_file=args.cache_file,
            timeout_seconds=args.timeout,
        )
    else:
        raise PluginManagerError("Unknown autostart command.")

    if status.enabled:
        policy = "mutations enabled" if status.mutations_enabled else "read-only"
        print(f"Login helper enabled ({policy}): {status.location}")
    else:
        print(f"Login helper disabled: {status.location}")
    return 0


def _confirm_mutation_autostart() -> bool:
    warning = (
        "WARNING: localhost is not authentication. Any local process able to connect may "
        "install, update, or remove managed plugins while this helper is running."
    )
    print(warning, file=sys.stderr)
    if not sys.stdin.isatty():
        raise PluginManagerError(
            "Mutation-enabled autostart must be enabled interactively after reviewing the warning."
        )
    return input("Type ENABLE MUTATIONS to continue: ").strip() == "ENABLE MUTATIONS"


def _install(
    manager: PluginManager,
    selector: str,
    file_selections: list[str] | None,
    install_all: bool,
    force_refresh: bool,
    *,
    include_repository: bool = False,
    dry_run: bool = False,
    json_output: bool = False,
) -> bool:
    candidates = manager.find_install_candidates(selector, force=force_refresh)
    if not candidates:
        raise PluginNotFoundError(
            f"No exact title, title-prefix, or title-substring match for {selector!r}."
        )
    plugin = _choose_plugin(selector, candidates, allow_prompt=not json_output)
    if plugin is None:
        _print_cancelled(json_output, "Installation")
        return False
    repository, available = manager.get_install_options(
        plugin,
        force=force_refresh,
        include_repository=include_repository,
    )
    if not available:
        message = f"No JavaScript files were found for {plugin.name}."
        if not include_repository:
            message += (
                " Repository files are excluded by default; use --include-repository to include "
                "them."
            )
        raise PluginManagerError(message)
    if not json_output:
        print(f"{plugin.name} by {plugin.author or 'unknown author'} (ID: {plugin.id})")
        for index, remote_file in enumerate(available, start=1):
            if remote_file.is_release:
                source = (
                    f"release {remote_file.release_tag}" if remote_file.release_tag else "release"
                )
                if remote_file.is_archive:
                    source += "; ZIP archive"
                checksum = (
                    f"; SHA-256 {remote_file.expected_sha256}"
                    if remote_file.expected_sha256
                    else "; provider SHA-256 not provided"
                )
                source += checksum
            else:
                source = "repository"
            destination = (
                "extracts JavaScript files"
                if remote_file.is_archive
                else remote_file.destination_name
            )
            print(f"  {index}. {remote_file.source_path} [{source}] -> {destination}")

    selected = _select_files(
        available,
        file_selections,
        install_all,
        allow_prompt=not json_output,
    )
    if not selected:
        _print_cancelled(json_output, "Installation")
        return False

    if dry_run:
        if json_output:
            _print_json(
                {
                    "status": "preview",
                    "plugin": _plugin_data(plugin),
                    "repository": repository.html_url,
                    "files": [_remote_file_data(item) for item in selected],
                }
            )
        else:
            print(f"Dry run: no files downloaded or installed in {manager.plugin_dir}.")
            print(f"Selected {len(selected)} file(s) for {plugin.name}.")
        return True

    if not json_output:
        print(f"Installing into: {manager.plugin_dir}")
    installation = manager.install(plugin, repository, selected)
    if json_output:
        _print_json({"status": "installed", "installation": installation.to_dict()})
    else:
        print(
            f"Installed {installation.name} ({len(installation.files)} file(s), "
            f"ID: {installation.plugin_id})."
        )
    return True


def _choose_plugin(
    selector: str,
    candidates: list[Plugin],
    *,
    allow_prompt: bool = True,
) -> Plugin | None:
    if len(candidates) == 1:
        return candidates[0]
    if not allow_prompt or not sys.stdin.isatty():
        raise AmbiguousPluginError(selector, candidates)

    print(f"Multiple plugins match {selector!r}:")
    for index, plugin in enumerate(candidates, start=1):
        print(f"  {index}. {plugin.name} — {plugin.author or 'unknown author'} (ID: {plugin.id})")
    response = input("Choose a plugin number, or 0 to cancel: ").strip()
    if response in {"", "0"}:
        return None
    try:
        choice = int(response)
    except ValueError as exc:
        raise PluginManagerError(f"Invalid plugin selection: {response!r}") from exc
    if not 1 <= choice <= len(candidates):
        raise PluginManagerError(f"Plugin selection {choice} is outside the displayed list.")
    return candidates[choice - 1]


def _select_files(
    available: list[RemoteFile],
    selections: list[str] | None,
    install_all: bool,
    *,
    allow_prompt: bool = True,
) -> list[RemoteFile]:
    if install_all:
        return available
    if selections:
        indices: list[int] = []
        for selection in selections:
            try:
                index = int(selection)
            except ValueError as exc:
                raise PluginManagerError(
                    f"--file expects a displayed file number, got {selection!r}"
                ) from exc
            if index < 1 or index > len(available):
                raise PluginManagerError(f"File number {index} is outside the displayed list.")
            if index not in indices:
                indices.append(index)
        return [available[index - 1] for index in indices]
    if not allow_prompt or not sys.stdin.isatty():
        raise SelectionRequiredError(
            "Choose files with --file NUMBER or pass --all when running non-interactively."
        )

    print("Enter comma-separated file numbers, 'a' for all, or '0' to cancel.")
    response = input("Files to install: ").strip().casefold()
    if response in {"", "0"}:
        return []
    if response == "a":
        return available
    return _select_files(available, response.split(","), False)


def _print_catalog(plugins: list[Plugin], limit: int) -> None:
    if limit < 0:
        raise ValueError("--limit must be zero or greater")
    results = plugins[:limit]
    for plugin in results:
        print(f"{plugin.name} — {plugin.author or 'unknown author'}")
        print(f"  ID: {plugin.id}")
        if plugin.description:
            print(f"  {plugin.description.replace(chr(10), ' ').strip()}")
        if plugin.tags:
            print(f"  Tags: {', '.join(plugin.tags)}")
    print(f"Showing {len(results)} of {len(plugins)} plugin(s).")


def _print_catalog_json(plugins: list[Plugin], limit: int) -> None:
    if limit < 0:
        raise ValueError("--limit must be zero or greater")
    results = plugins[:limit]
    _print_json(
        {
            "plugins": [_plugin_data(plugin) for plugin in results],
            "count": len(results),
            "total": len(plugins),
        }
    )


def _print_installed(manager: PluginManager, *, json_output: bool = False) -> None:
    if json_output:
        _print_json(
            {
                "installations": [
                    installation.to_dict()
                    for installation in sorted(
                        manager.state.installations.values(),
                        key=lambda item: (item.name.casefold(), item.plugin_id),
                    )
                ],
                "unresolved_legacy": manager.state.unresolved_legacy,
            }
        )
        return
    if not manager.state.installations and not manager.state.unresolved_legacy:
        print("No managed plugins are installed.")
        return
    for installation in sorted(
        manager.state.installations.values(),
        key=lambda item: (item.name.casefold(), item.plugin_id),
    ):
        author = f" by {installation.author}" if installation.author else ""
        print(f"{installation.name}{author} (ID: {installation.plugin_id})")
        for item in installation.files:
            if item.is_release and item.release_tag:
                source = f"release {item.release_tag}"
            elif item.is_release:
                source = "release"
            else:
                source = "repository"
            source_path = item.source_path
            if item.archive_member_path:
                source_path += f"!/{item.archive_member_path}"
            print(f"  {item.destination_name} <- {source_path} [{source}]")
    for legacy in manager.state.unresolved_legacy:
        name = str(legacy.get("name") or "Unknown plugin")
        reason = str(legacy.get("migration_status") or "unresolved")
        print(f"{name} (legacy, {reason}; not auto-updated or removed)")


def _print_doctor(report: DoctorReport) -> None:
    path_note = ""
    if not report.plugin_directory_exists:
        path_note = " (not created yet)"
    elif not report.plugin_directory_is_directory:
        path_note = " (not a directory)"
    print(f"Plugin directory: {report.plugin_dir}{path_note}")
    print("Managed files: healthy" if report.healthy else "Managed files: attention required")
    if not report.files:
        print("No managed plugin files to check.")
    for item in report.files:
        suffix = " (manifest has no recorded hash)" if item.status == "unverified" else ""
        print(f"  {item.plugin_name} (ID: {item.plugin_id}) — {item.file}: {item.status}{suffix}")
    if report.unmanaged_js_files:
        print("Unmanaged JavaScript files: " + ", ".join(report.unmanaged_js_files))
    if report.unresolved_legacy:
        print(f"Unresolved legacy entries: {len(report.unresolved_legacy)}")


def _plugin_data(plugin: Plugin) -> dict[str, object]:
    return {
        "id": plugin.id,
        "name": plugin.name,
        "description": plugin.description,
        "author": plugin.author,
        "stars": plugin.stars,
        "submitted_at": plugin.submitted_at,
        "updated_at": plugin.updated_at,
        "tags": list(plugin.tags),
    }


def _remote_file_data(remote_file: RemoteFile) -> dict[str, object]:
    return {
        "source_path": remote_file.source_path,
        "destination_name": None if remote_file.is_archive else remote_file.destination_name,
        "is_release": remote_file.is_release,
        "is_archive": remote_file.is_archive,
        "release_tag": remote_file.release_tag,
        "expected_sha256": remote_file.expected_sha256,
        "download_url": remote_file.download_url,
    }


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, sort_keys=True))


def _print_cancelled(json_output: bool, operation: str) -> None:
    if json_output:
        _print_json({"status": "cancelled"})
    else:
        print(f"{operation} cancelled.")


if __name__ == "__main__":
    raise SystemExit(main())
