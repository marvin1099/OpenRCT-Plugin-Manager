"""Build a portable, single-file Python application."""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import tempfile
import zipapp
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = PROJECT_ROOT / "src" / "openrct_plugin_pm"
DEFAULT_OUTPUT = PROJECT_ROOT / "dist" / "openrct-plugin-manager.pyz"
ENTRY_POINT = "from openrct_plugin_pm.cli import main\n\nraise SystemExit(main())\n"


def build_zipapp(output: Path) -> Path:
    """Package the application and its entry point into one executable archive."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="openrct-plugin-manager-") as directory:
        staging_dir = Path(directory)
        shutil.copytree(
            PACKAGE_DIR,
            staging_dir / "openrct_plugin_pm",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        (staging_dir / "__main__.py").write_text(ENTRY_POINT, encoding="utf-8")
        zipapp.create_archive(
            staging_dir,
            output,
            interpreter="/usr/bin/env python3",
            compressed=True,
        )

    if os.name != "nt":
        output.chmod(output.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"output file (default: {DEFAULT_OUTPUT})",
    )
    arguments = parser.parse_args()
    output = build_zipapp(arguments.output)
    print(f"Built {output}")


if __name__ == "__main__":
    main()
