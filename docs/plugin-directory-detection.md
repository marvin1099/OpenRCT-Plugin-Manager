# OpenRCT2 plugin directory discovery

The manager keeps the existing explicit overrides:

1. `--plugin-dir PATH`
2. `OPENRCT2_PLUGIN_DIR`
3. platform discovery

On Linux, `XDG_CONFIG_HOME/OpenRCT2/plugin` is selected when an absolute
`XDG_CONFIG_HOME` is set; otherwise the manager checks the native
`~/.config/OpenRCT2/plugin` location and the Flatpak profile
`~/.var/app/io.openrct2.OpenRCT2/config/OpenRCT2/plugin`. A candidate counts as
an existing profile when its plugin directory or sibling `config.ini` exists.
If more than one known profile exists, automatic selection stops and tells the
user to pass `--plugin-dir` (or `OPENRCT2_PLUGIN_DIR`) instead of guessing.

The Flatpak app ID was checked against the
[Flathub manifest](https://github.com/flathub/io.openrct2.OpenRCT2/blob/master/io.openrct2.OpenRCT2.yaml).
The location follows Flatpak's per-app XDG config layout combined with the
OpenRCT2 `OpenRCT2/plugin` user-data layout documented in the
[OpenRCT2 scripting guide](https://github.com/OpenRCT2/OpenRCT2/blob/develop/distribution/scripting/scripting.md).
This host has native OpenRCT2 0.5.7 installed, but
`flatpak info io.openrct2.OpenRCT2` reports that the Flatpak app is not
installed. Flatpak discovery is therefore covered by path/unit tests, not by a
runtime install test.

OpenRCT2 also supports launching with `--user-data-path PATH`. Such a custom
profile can be anywhere, so the manager does not scan arbitrary filesystem
locations. Select its `plugin` directory explicitly with `--plugin-dir` or
`OPENRCT2_PLUGIN_DIR`. The same override selects among multiple known profiles.

Windows and macOS retain their existing platform defaults. Their profile
discovery was not changed or runtime-tested on this Linux host.
