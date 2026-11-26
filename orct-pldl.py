#!/usr/bin/env python3
"""Compatibility launcher for users of the original script filename."""

import sys
from pathlib import Path

source_root = Path(__file__).resolve().parent / "src"
if source_root.is_dir():
    sys.path.insert(0, str(source_root))

from openrct_plugin_pm.cli import main  # noqa: E402, I001


if __name__ == "__main__":
    raise SystemExit(main())
