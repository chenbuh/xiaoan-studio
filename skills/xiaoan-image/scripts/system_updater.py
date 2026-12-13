"""Safe local one-click updater for Xiaoan Studio."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

SKILL_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = SKILL_DIR.parents[1] if len(SKILL_DIR.parents) >= 2 else SKILL_DIR
GITHUB_REPO = ""
TAGS_API_URL = ""
RAW_PACKAGE_URL = ""
PACKAGE_JSON_PATH = SKILL_DIR / "web" / "package.json"
VERSION_PATTERN = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$", re.IGNORECASE)


def current_version() -> str:
    try:
        data = json.loads(PACKAGE_JSON_PATH.read_text(encoding="utf-8"))
        return str(data.get("version") or "1.0.0").strip()
    except (OSError, ValueError):
        return "1.0.0"


def _parse_semver(value: str) -> tuple[int, int, int] | None:
    match = VERSION_PATTERN.fullmatch(str(value or "").strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def compare_versions(left: str, right: str) -> int:
    lp, rp = _parse_semver(left), _parse_semver(right)
    if not lp or not rp:
        return 0
    return (lp > rp) - (lp < rp)


def fetch_latest_tag(timeout: int = 12) -> dict[str, Any]:
    """One-click upstream update source is cleared; return local version only."""
    _ = timeout
    local_ver = current_version()
    return {
        "current_version": local_ver,
        "latest_version": local_ver if local_ver.startswith("v") else f"v{local_ver}",
        "update_available": False,
        "configured": False,
        "install_mode": "git" if (REPO_ROOT / ".git").is_dir() else "standalone",
    }


def _sync_agent_skill_copies(source_skill_dir: Path) -> list[str]:
    """Sync updated skill files to local Codex / Claude Code skill directories when already installed."""
    synced: list[str] = []
    home = Path.home()
    candidates = [
        home / ".codex" / "skills" / "xiaoan-image",
        home / ".claude" / "skills" / "xiaoan-image",
        home / ".gemini" / "antigravity" / "skills" / "xiaoan-image",
    ]
    for dest in candidates:
        try:
            if not dest.is_dir() or dest.resolve() == source_skill_dir.resolve():
                continue
            env_backup = (dest / ".env").read_bytes() if (dest / ".env").is_file() else None
            staging = dest.parent / f".{dest.name}.sync-{secrets.token_hex(4)}"
            shutil.copytree(
                source_skill_dir,
                staging,
                ignore=shutil.ignore_patterns("node_modules", "__pycache__", ".DS_Store", "*.pyc", ".env"),
            )
            if env_backup is not None:
                (staging / ".env").write_bytes(env_backup)
            backup = dest.parent / f".{dest.name}.bak-{secrets.token_hex(4)}"
            dest.replace(backup)
            try:
                staging.replace(dest)
                synced.append(str(dest))
            except Exception:
                backup.replace(dest)
                raise
            finally:
                shutil.rmtree(backup, ignore_errors=True)
                shutil.rmtree(staging, ignore_errors=True)
        except OSError:
            continue
    return synced


def perform_update(target_ref: str = "", *, schedule_restart: bool = True) -> dict[str, Any]:
    """One-click updater is cleared to avoid pulling third-party upstream code."""
    _ = (target_ref, schedule_restart)
    raise ValueError("未配置自定义更新源，已清空一键更新")
