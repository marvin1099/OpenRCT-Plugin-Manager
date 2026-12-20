# Changelog

## 1.1.0

- Hide curated and per-profile ignored plugin names from Search and Catalogue,
  with CLI commands to list and manage local exceptions.
- Add `--include-ignored` for intentionally browsing hidden registry entries.
- Add protocol v1.1.0 runtime-name metadata so the companion can match manager-
  installed plugins to loaded OpenRCT2 plugins without executing plugin code.
- Continue serving protocol v1.0.0 clients with their original response shape.

## 1.0.0

First stable release of the reworked OpenRCT-Plugin-Manager.

- Use the plugin index's stable IDs to keep plugins with duplicate titles
  distinct.
- Add searchable catalog and installed-plugin commands, structured JSON output,
  and clear handling for ambiguous selections.
- Stage installs and updates transactionally, verify available SHA-256
  checksums, and protect unmanaged files and local edits.
- Support JavaScript and ZIP assets from GitHub releases. ZIP installs extract
  JavaScript files only, validate archive paths and collisions, and track each
  installed archive member for updates and removal.
- Provide a single-file Python app archive (`.pyz`) for systems with Python
  3.11 or newer.
- Audit installed files with `doctor`, and safely retain unresolved legacy
  manifest records.
- Keep the `openrct-plugin-pm` and `orct-pldl` command aliases for compatibility.
