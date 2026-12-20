# OpenRCT-Plugin-Manager

Find, install, update, and remove plugins for OpenRCT2 from the
[OpenRCT2 Plugins index](https://openrct2plugins.org/). The manager runs in a
terminal and keeps track of the files it installs, so it can update or remove
them later.

[GitHub](https://github.com/marvin1099/OpenRCT-Plugin-Manager) ·
[Codeberg](https://codeberg.org/marvin1099/OpenRCT-Plugin-Manager) ·
[Release notes](CHANGELOG.md)

This project was made with AI assistance.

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

The curated ignore list hides templates, libraries, and development tools from
Search and Catalogue. Use `--include-ignored` to show them. To add or remove
per-profile exceptions, use `ignore add NAME`, `ignore remove NAME`, or
`ignore list`; these overrides are stored in `.openrct-plugin-pm.json`. An
ignored plugin can still be installed deliberately by its registry ID. The
runtime list is bundled with the package; the root `ignore.json` remains as a
compatibility copy for older releases.

## Where plugins are installed

By default, the manager discovers the usual OpenRCT2 plugin folder for your
operating system. On Linux it checks the native XDG location and the Flatpak
user-data location (`~/.var/app/io.openrct2.OpenRCT2/config/OpenRCT2/plugin`).
When multiple known profiles exist, it stops and asks you to choose rather than
guessing. It does not install files into the folder you happen to be working
in. To select a profile, set `OPENRCT2_PLUGIN_DIR` or pass `--plugin-dir` to a
command. Custom `XDG_CONFIG_HOME` is honored. For profiles launched with
OpenRCT2's `--user-data-path`, pass the matching plugin folder explicitly. The
manager creates the selected folder if needed.
See the [discovery notes](docs/plugin-directory-detection.md) for candidate
paths and runtime-test limitations.

## In-game companion helper

For downloading, installing, and updating plugins from inside OpenRCT2, we
recommend the [OpenRCT Plugin Companion](https://codeberg.org/marvin1099/OpenRCT-Plugin-Companion)
(also mirrored on [GitHub](https://github.com/marvin1099/OpenRCT-Plugin-Companion)).
It provides an in-game interface backed by this manager. To allow plugin
changes from the game, start the helper with `--allow-mutations` as shown
below; the default helper mode is read-only.

The OpenRCT2 Plugin Companion plugin communicates with this manager over a
loopback-only TCP socket. Start the helper manually in a terminal:

```bash
openrct-plugin-manager serve
```

The helper starts independently of OpenRCT2, so it can be ready before or after
the game starts. It listens only on `127.0.0.1:39771`; use `--port` to select a
different local port. While idle it blocks in the operating system's socket
wait; it does not poll the game or the plugin directory.

The helper is read-only by default. To enable the bounded install, update,
remove, and companion setup operations, opt in explicitly:

```bash
openrct-plugin-manager serve --allow-mutations
```

**Security note:** loopback is not authentication. With mutations enabled, any
local process that can connect to the selected port can request those
operations. The helper does not accept arbitrary paths, URLs, file contents,
or shell commands; installs are resolved by registry ID and use the manager's
existing safe installer. Do not enable mutations if you do not trust local
processes. The companion does not store credentials in OpenRCT2 shared storage.
See the [versioned protocol contract](docs/protocol/v1.0.0.md).
The measured executable-packaging comparison is in
[serve distribution notes](docs/serve-distribution.md).

To start the helper at login, regardless of whether you launch OpenRCT2 from
Steam, a shortcut, a native launcher, or Flatpak:

```bash
openrct-plugin-manager autostart enable
openrct-plugin-manager autostart status
openrct-plugin-manager autostart disable
```

Login autostart is read-only unless enabled separately. For
`autostart enable --allow-mutations`, the CLI prints the threat warning and
requires you to type `ENABLE MUTATIONS`. The helper starts as a foreground
process in manual mode; login registration is a separate, reversible setting.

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
