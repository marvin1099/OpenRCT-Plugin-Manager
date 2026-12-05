# OpenRCT-Plugin-Manager

A Python command-line package manager for plugins from the
[OpenRCT2 Plugins index](https://openrct2plugins.org/). This rework uses the
registry's stable plugin ID as the installation key, so plugins with identical
titles remain distinct.

Source: [GitHub](https://github.com/marvin1099/OpenRCT-Plugin-Manager) ·
[Codeberg](https://codeberg.org/marvin1099/OpenRCT-Plugin-Manager) ·
[Changelog](CHANGELOG.md)

## Requirements

- Python 3.11 or newer
- [`uv`](https://docs.astral.sh/uv/)

The manager uses only the Python standard library at runtime. `uv` installs the
development tools, including Ruff and pytest.

## Installing a release

The wheel is pure Python and works on Linux, macOS, and Windows with Python
3.11 or newer. Download it from [GitHub Releases](https://github.com/marvin1099/OpenRCT-Plugin-Manager/releases)
and install it with:

```bash
python -m pip install ./openrct_plugin_manager-1.0.0-py3-none-any.whl
```

## Development

```bash
uv sync --all-groups
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

For a local editable install:

```bash
uv run openrct-plugin-manager --help
```

`openrct-plugin-pm` and `orct-pldl` remain command aliases for compatibility.
The root `orct-pldl.py` is a small launcher for a source checkout; the
`openrct-plugin-manager` command is preferred.

## Choosing the plugin directory

The manager uses `OPENRCT2_PLUGIN_DIR` when set. Otherwise it uses the
platform-standard OpenRCT2 plugin path (respecting `XDG_CONFIG_HOME` on Linux),
even if that directory does not exist yet. It never silently installs into the
current working directory. You can override the target per invocation with
`--plugin-dir`; installation creates the selected directory when needed.

The install manifest is `.openrct-plugin-pm.json` in that directory. When that
file does not exist, the manager will read an existing `orct-pldl.json` as a
legacy manifest. It migrates a legacy install only when its title identifies
exactly one registry plugin. Ambiguous or unmatched records are retained as
unresolved and are never automatically updated or removed.

## Commands

```text
openrct-plugin-manager search <words...>
openrct-plugin-manager catalog
openrct-plugin-manager installed
openrct-plugin-manager doctor
openrct-plugin-manager install <registry-id-or-title-text> [--include-repository] [--dry-run]
openrct-plugin-manager update [registry-id-or-title-text]
openrct-plugin-manager remove <registry-id-or-title-text>
```

Examples:

```bash
openrct-plugin-manager search park
openrct-plugin-manager catalog --limit 20
openrct-plugin-manager doctor
openrct-plugin-manager install R_kgDOT67Vvw --all
openrct-plugin-manager install R_kgDOT67Vvw --all --dry-run --json
openrct-plugin-manager update
openrct-plugin-manager remove R_kgDOT67Vvw
```

The shared options `--plugin-dir`, `--state-file`, `--cache-file`, `--timeout`,
and `--json` can appear before or after the subcommand. `--json` emits structured
results on stdout; errors are emitted as JSON on stderr. Update returns a
nonzero status if any selected plugin fails, and cancelling an interactive
selection returns status 2.

The registry ID is displayed by `search` and `catalog`. `install` resolves a
selector in this order: exact title, title prefix, then text contained anywhere
in the title. It stops at the first tier with matches. One match is selected
directly; multiple matches are listed and prompt for a choice on a terminal.
Non-interactive runs report the matching IDs rather than guessing.

`install` lists JavaScript and ZIP assets from the latest GitHub release by
default. Selecting a ZIP installs its JavaScript members only; paths are safely
flattened to filenames, and unsafe entries, duplicate names, or collisions with
other files are rejected. Provider checksums are verified against the downloaded
archive before extraction. Repository files—including build scripts—are excluded
unless `--include-repository` is supplied. With that option, release assets are
listed first, followed by JavaScript files from the repository's **default branch**.
Use `--file NUMBER` (repeat as needed) or `--all` for non-interactive installs.
`--dry-run` previews the selected files without downloading or changing the
plugin directory. `--json --dry-run --all` is useful for inspecting a complete
selection from scripts.
If GitHub supplies a SHA-256 digest, the manager verifies it before installing.
If no provider digest is available, installation continues; the manager still
records a locally computed hash for later modification detection. A local hash
does not prove that the plugin publisher is trustworthy.

`update` and `remove` use the same ID/exact-title/prefix/substring matching
order against installed plugins. Ambiguous matches prompt on a terminal and
require an explicit ID in non-interactive or JSON mode.
Updates include repository files when the existing installation already owns
repository-sourced files, so installs made by older versions remain updateable.

Downloads are staged before installation. File changes and manifest writes are
committed together; if saving the manifest fails, the manager restores the
previous files and in-memory state. It refuses to overwrite files owned by
another plugin or unmanaged files in the destination. Updates preserve the
selected file set, and `update --force` is required to replace a managed file
that has been modified locally. Identical update content is reported as
`already current`. Removal likewise preserves local edits rather than deleting
them.

`doctor` audits manifest-owned files without changing anything. It reports
unchanged, modified, missing, or unverified files, along with unmanaged
JavaScript files and unresolved legacy entries. A missing recorded hash is
reported as unverified, not as a reason to block an install.

## Design

- `models.py`: registry, installation, and manifest data models.
- `hashing.py`: streaming SHA-256 helpers shared by migration, install, and audit paths.
- `registry.py` / `github.py`: adapters for the plugin index and GitHub.
- `storage.py`: versioned state, legacy migration, and atomic JSON writes.
- `manager.py`: lifecycle operations and read-only installation audit.
- `installer.py`: file ownership checks, staging, collision prevention, and cleanup.
- `manager.py` / `cli.py`: user-facing operations and command-line parsing.

The API cache is stored in the platform's user cache directory. Network refresh
failures do not replace a last-known-good cached response with an empty index.

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE).
