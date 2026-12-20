"""Tests for the tezca-quality kit and its installer. Pure stdlib + pytest: no network, no Docker."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
KIT = PLUGIN / "skills" / "add-validators" / "assets" / "kit"
INSTALLER = PLUGIN / "skills" / "add-validators" / "scripts" / "install_validators.py"
TEMPLATES = PLUGIN / "skills" / "start-fast-api" / "assets" / "templates"

sys.path.insert(0, str(KIT / "tools" / "quality"))


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A minimal Tezca layout with the kit's quality.toml, committed on main."""
    root = tmp_path / "proj"
    (root / "app" / "core").mkdir(parents=True)
    (root / "tests").mkdir()
    for rel in ("app/__init__.py", "app/core/__init__.py", "tests/__init__.py"):
        (root / rel).touch()
    (root / "app" / "app_router.py").write_text("from fastapi import APIRouter\n\nrouter = APIRouter()\n")
    (root / "app" / "core" / "models.py").write_text("class Base:\n    pass\n")
    shutil.copy(KIT / "quality.toml", root / "quality.toml")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    return root


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    for parent in path.relative_to(root).parents:
        if str(parent).startswith("app") and parent != Path("."):
            (root / parent / "__init__.py").touch()
    path.write_text(text)
