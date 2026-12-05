# OpenRCT-Plugin-Manager

Find, install, update, and remove plugins for OpenRCT2 from the
[OpenRCT2 Plugins index](https://openrct2plugins.org/). The manager runs in a
terminal and keeps track of the files it installs, so it can update or remove
them later.

[GitHub](https://github.com/marvin1099/OpenRCT-Plugin-Manager) ·
[Codeberg](https://codeberg.org/marvin1099/OpenRCT-Plugin-Manager) ·
[Release notes](CHANGELOG.md)

## What you need

- Python 3.11 or newer
- An internet connection to search for and download plugins

The manager has no extra Python packages to install. OpenRCT2 does not need to
be running while you use the manager, but you need the game to play with the
plugins you install.

## Install

Download the `.whl` file from [GitHub Releases](https://github.com/marvin1099/OpenRCT-Plugin-Manager/releases),
then install it from a terminal:

```bash
python -m pip install ./openrct_plugin_manager-1.0.0-py3-none-any.whl
```

This wheel works on Windows, macOS, and Linux. If your system uses a different
Python command, use `python3` or `py -3.11` instead of `python`.

Check that it is installed:

```bash
openrct-plugin-manager --help
```

If that command is not found, try `python -m openrct_plugin_pm --help`. Your
Python scripts folder may not be on your `PATH`.

### Run the single-file version

The release also includes `openrct-plugin-manager.pyz`. It needs Python 3.11 or
newer, but does not need to be installed with `pip`.

On Linux or macOS, copy it into `~/.local/bin`, make it executable, and run it:

```bash
mkdir -p ~/.local/bin
cp openrct-plugin-manager.pyz ~/.local/bin/openrct-plugin-manager
chmod +x ~/.local/bin/openrct-plugin-manager
openrct-plugin-manager --help
```

Make sure `~/.local/bin` is on your `PATH`. On Windows, run it with the Python
launcher:

```powershell
py -3.11 .\openrct-plugin-manager.pyz --help
```

## Get started

Search for a plugin, then install it using the ID or name shown in the results:

```bash
openrct-plugin-manager search park
openrct-plugin-manager install ID-or-name
```

Replace `ID-or-name` with the plugin’s ID or title. If there are several
matches, the manager will ask you to choose. To install every file offered by
the latest release without a prompt, add `--all`:

```bash
openrct-plugin-manager install ID-or-name --all
```

Here are some other useful commands:

```bash
openrct-plugin-manager installed
openrct-plugin-manager update
openrct-plugin-manager remove ID-or-name
openrct-plugin-manager doctor
```

`doctor` checks whether installed files are present or have been changed.
`--dry-run` previews an install without downloading plugin files or changing
your plugin folder. Add `--json` for machine-readable output.

## Where plugins are installed

By default, the manager uses the usual OpenRCT2 plugin folder for your
operating system. It does not install files into the folder you happen to be
working in. To use a different plugin folder, set `OPENRCT2_PLUGIN_DIR` or pass
`--plugin-dir` to a command. The manager creates the folder if needed.

## What happens during install and update

- The manager offers JavaScript files and ZIP bundles from the plugin’s latest
  GitHub release. For ZIP files, it installs JavaScript members only.
- Files from the repository itself are not included by default. Use
  `--include-repository` to include JavaScript files from the repository’s
  default branch.
- If GitHub provides a SHA-256 checksum, the manager checks it before
  installing.
- The manager will not overwrite files it does not own or files belonging to
  another plugin. If you have edited an installed file yourself, run
  `update --force` to replace it. Removing a plugin also leaves your local
  edits in place.

The manager keeps an install record in the plugin folder. It can read an
existing `orct-pldl.json` record. Ambiguous or unmatched entries are left alone
instead of being updated or removed automatically.

## For contributors

[`uv`](https://docs.astral.sh/uv/) installs the development tools and runs the
checks:

```bash
uv sync --locked --all-groups
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
```

The older `openrct-plugin-pm` and `orct-pldl` command names are still available
as aliases.

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE).
