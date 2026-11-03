from __future__ import annotations

import re
import tomllib
from pathlib import Path

from cscom.constants import APP_VERSION

ROOT = Path(__file__).resolve().parents[2]


def test_client_versions_are_aligned() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    installer = (ROOT / "build" / "installer.iss").read_text(encoding="utf-8-sig")
    version_info = (ROOT / "build" / "version_info.txt").read_text(encoding="utf-8")

    assert project["project"]["version"] == APP_VERSION
    assert re.search(rf'#define AppVersion\s+"{re.escape(APP_VERSION)}"', installer)
    assert f"filevers=({', '.join(APP_VERSION.split('.'))}, 0)" in version_info
    assert f"prodvers=({', '.join(APP_VERSION.split('.'))}, 0)" in version_info


def test_inno_setup_keeps_update_identity_and_data_location() -> None:
    installer = (ROOT / "build" / "installer.iss").read_text(encoding="utf-8-sig")
    app_id = re.search(r"^AppId=(.+)$", installer, re.MULTILINE)

    assert app_id is not None
    assert app_id.group(1) == "{{7B3A1C4E-9F2D-4A6B-8E11-C5C0M5OC0URA}"
    assert "DefaultDirName={autopf}\\CSCOM Socoura" in installer
    assert "UsePreviousAppDir=yes" in installer
    assert "PrivilegesRequired=admin" in installer
    assert "ArchitecturesInstallIn64BitMode=x64compatible" in installer

    uninstall_rules = installer.split("[UninstallDelete]", 1)[1].split("[Code]", 1)[0]
    assert "{app}\\_internal" in uninstall_rules
    assert "{commonappdata}" not in uninstall_rules


def test_api_requirements_are_independent_from_desktop() -> None:
    requirements = [
        line.strip()
        for line in (ROOT / "requirements-api.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    assert "-r requirements.txt" not in requirements
    for package in ("argon2-cffi", "fastapi", "httpx", "pymongo", "uvicorn"):
        assert any(line.startswith(package) for line in requirements)
    assert not any(line.lower().startswith(("pyqt6", "opencv", "pywin32")) for line in requirements)
