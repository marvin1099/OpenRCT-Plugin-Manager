from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

from openrct_plugin_pm import __version__


def test_zipapp_runs_with_python_and_as_an_executable(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[1]
    archive = tmp_path / "openrct-plugin-manager.pyz"
    build_script = project_root / "scripts" / "build_zipapp.py"

    subprocess.run(
        [sys.executable, str(build_script), "--output", str(archive)],
        check=True,
        cwd=project_root,
        capture_output=True,
        text=True,
    )

    with ZipFile(archive) as app:
        contents = app.namelist()
    assert "__main__.py" in contents
    assert "openrct_plugin_pm/cli.py" in contents

    result = subprocess.run(
        [sys.executable, str(archive), "--version"],
        check=True,
        cwd=project_root,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == f"openrct-plugin-manager {__version__}"

    if os.name != "nt":
        executable_result = subprocess.run(
            [str(archive), "--version"],
            check=True,
            cwd=project_root,
            capture_output=True,
            text=True,
        )
        assert executable_result.stdout.strip() == f"openrct-plugin-manager {__version__}"
