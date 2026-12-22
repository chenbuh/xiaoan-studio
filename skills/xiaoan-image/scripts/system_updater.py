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
GITHUB_REPO = os.environ.get("XIAOAN_UPDATE_REPOSITORY", "chenbuh/xiaoan-studio").strip()
GITHUB_API = "https://api.github.com"
PACKAGE_JSON_PATH = SKILL_DIR / "web" / "package.json"
VERSION_PATTERN = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$", re.IGNORECASE)


def current_version() -> str:
    try:
        data = json.loads(PACKAGE_JSON_PATH.read_text(encoding="utf-8"))
        return str(data.get("version") or "1.1.0").strip()
    except (OSError, ValueError):
        return "1.1.0"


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
    """Read the latest published GitHub release; never downloads or executes code."""
    local_ver = current_version()
    request = urllib.request.Request(
        f"{GITHUB_API}/repos/{GITHUB_REPO}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "xiaoan-studio-updater"},
    )
    latest_ver = local_ver
    check_error = ""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            release = json.loads(response.read().decode("utf-8"))
        latest_ver = str(release.get("tag_name") or local_ver).strip()
    except urllib.error.HTTPError as exc:
        check_error = "GitHub 仓库尚未发布正式版本（Release）" if exc.code == 404 else "无法获取 GitHub 最新发行版信息"
    except (OSError, ValueError, urllib.error.URLError):
        check_error = "无法获取 GitHub 最新发行版信息"
    configured = bool(os.environ.get("XIAOAN_UPDATE_GITHUB_TOKEN", "").strip())
    return {
        "current_version": local_ver,
        "latest_version": latest_ver,
        "update_available": compare_versions(latest_ver, local_ver) > 0,
        "configured": configured,
        "install_mode": "git" if (REPO_ROOT / ".git").is_dir() else "standalone",
        "update_ready": configured,
        "error": check_error,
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
    """Dispatch the fixed, repository-owned GitHub Actions deployment workflow."""
    _ = schedule_restart
    token = os.environ.get("XIAOAN_UPDATE_GITHUB_TOKEN", "").strip()
    if not token:
        raise ValueError("在线更新未配置 GitHub Actions 访问令牌")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", GITHUB_REPO):
        raise ValueError("更新仓库配置格式无效")
    if str(target_ref or "main").strip() != "main":
        raise ValueError("在线更新仅允许部署 main 分支")
    url = f"{GITHUB_API}/repos/{GITHUB_REPO}/actions/workflows/deploy.yml/dispatches"
    request = urllib.request.Request(
        url,
        data=json.dumps({"ref": "main"}).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "xiaoan-studio-updater",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            if response.status not in (200, 201, 202, 204):
                raise ValueError("GitHub 未接受更新任务")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ValueError("GitHub 令牌无权触发部署；需为仓库配置 Actions: write 权限") from None
        if exc.code == 404:
            raise ValueError("找不到 deploy.yml 工作流，请先将更新配置推送到 main") from None
        raise ValueError(f"GitHub 更新请求失败（HTTP {exc.code}）") from None
    except (urllib.error.URLError, TimeoutError):
        raise ValueError("连接 GitHub 失败，更新任务未确认提交") from None
    return {"accepted": True, "target_ref": "main", "status": "queued"}
