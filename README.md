# OpenRCT-Plugin-Manager

Find, install, update, and remove plugins for OpenRCT2 from the
[OpenRCT2 Plugins index](https://openrct2plugins.org/). The manager runs in a
terminal and keeps track of the files it installs, so it can update or remove
them later.

[GitHub](https://github.com/marvin1099/OpenRCT-Plugin-Manager) ·
[Codeberg](https://codeberg.org/marvin1099/OpenRCT-Plugin-Manager) ·
[Release notes](CHANGELOG.md)

This project was made with AI assistance.

## Install

Requires Python 3.11 or newer. Download the wheel from
[GitHub Releases](https://github.com/marvin1099/OpenRCT-Plugin-Manager/releases)
and install it:

```bash
python -m pip install ./openrct_plugin_manager-*.whl
```

Or let [uv](https://docs.astral.sh/uv/) manage an isolated tool environment:

```bash
uv tool install ./openrct_plugin_manager-*.whl
```

The release also includes a single-file `.pyz` for Python 3.11+. Use
`python3` or `py -3.11` if your system uses a different Python command.

## Use the command line

```bash
openrct-plugin-manager search park
openrct-plugin-manager install ID-or-name
openrct-plugin-manager installed
openrct-plugin-manager update
openrct-plugin-manager remove ID-or-name
openrct-plugin-manager doctor
```

Use a plugin ID or title for `ID-or-name`; the manager asks you to choose if
there are multiple matches. Add `--all` to install every file in a release.
`doctor` checks installed files, and `--dry-run` previews an install without
downloading or changing files. The plugin folder is detected automatically;
use `--plugin-dir` to choose another folder.

## Use the Companion in-game

We recommend the [OpenRCT Plugin Companion](https://codeberg.org/marvin1099/OpenRCT-Plugin-Companion)
([GitHub mirror](https://github.com/marvin1099/OpenRCT-Plugin-Companion)) for
downloading and updating plugins from inside OpenRCT2. Install it with:

```bash
openrct-plugin-manager install OpenRCT-Plugin-Companion --all
```

Then start the local helper:

```bash
openrct-plugin-manager serve --allow-mutations
```

The helper is read-only unless you add `--allow-mutations`. Loopback is not
authentication: any local process that can connect may use enabled operations.
Only enable mutations if you trust local processes. Run
`openrct-plugin-manager serve` without the flag for browsing only.

Search and Catalogue hide common templates and development tools by default.
Use `--include-ignored` to show them, or the `ignore` command to manage local
exceptions.

## For contributors

Run the test and quality checks with [`uv`](https://docs.astral.sh/uv/):

```bash
uv sync --locked --all-groups
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
```

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE).
