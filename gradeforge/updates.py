# GradeForge - local paper marking assistant.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import os
import re
from typing import Any

import requests

from . import __version__


DEFAULT_RELEASES_API = "https://api.github.com/repos/suspiciousdevstew-web/GradeForge/releases/latest"


def check_for_updates(*, timeout: float = 5.0) -> dict[str, Any]:
    """Opt-in release check triggered when the user clicks 'Check for Updates'."""
    update_url = os.environ.get("GRADEFORGE_UPDATE_URL", DEFAULT_RELEASES_API).strip()
    current = __version__
    if not update_url:
        return {
            "ok": True,
            "currentVersion": current,
            "latestVersion": current,
            "updateAvailable": False,
            "source": "disabled",
            "message": f"Running GradeForge v{current} (update URL disabled).",
        }

    try:
        response = requests.get(
            update_url,
            headers={"Accept": "application/vnd.github+json", "User-Agent": f"GradeForge/{current}"},
            timeout=timeout,
        )
        if response.status_code == 404:
            return {
                "ok": True,
                "currentVersion": current,
                "latestVersion": current,
                "updateAvailable": False,
                "source": update_url,
                "message": f"GradeForge v{current} is up to date (no newer public release published).",
            }
        response.raise_for_status()
        payload = response.json() if isinstance(response.json(), dict) else {}
        tag = str(payload.get("tag_name") or payload.get("version") or current).lstrip("vV").strip()
        newer = _version_tuple(tag) > _version_tuple(current)
        return {
            "ok": True,
            "currentVersion": current,
            "latestVersion": tag or current,
            "updateAvailable": newer,
            "releaseUrl": str(payload.get("html_url") or payload.get("url") or ""),
            "notes": str(payload.get("body") or "")[:600],
            "source": update_url,
            "message": (
                f"Update available: v{tag} (current v{current})."
                if newer
                else f"GradeForge v{current} is up to date."
            ),
        }
    except Exception as exc:
        return {
            "ok": True,
            "currentVersion": current,
            "latestVersion": current,
            "updateAvailable": False,
            "source": update_url,
            "offline": True,
            "message": f"Running GradeForge v{current} locally (offline or release feed unreachable: {exc.__class__.__name__}).",
        }


def _version_tuple(version_str: str) -> tuple[int, ...]:
    nums = [int(part) for part in re.findall(r"\d+", version_str or "0")]
    return tuple(nums[:4]) if nums else (0,)
