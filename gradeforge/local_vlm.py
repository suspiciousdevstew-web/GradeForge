# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""
Layer 2: Managed On-Device Apple Silicon VLM Runtime (`llama-server` + GGUF).

Tuned for 16 GB Apple M1 Macs:
- Three compact vision-language profiles stored outside `.app` in `MODELS_DIR`:
  1) `qwen3-vl-2b`: Qwen3VL-2B-Instruct-Q4_K_M + mmproj (~3.1 GB peak RAM) [Default]
  2) `glm-ocr-0.9b`: GLM-OCR-Q8_0 + mmproj (~2.0 GB peak RAM, Text/Formula Recognition)
  3) `qwen3-vl-4b`: Qwen3VL-4B-Instruct-Q4_K_M + mmproj (~4.3 GB peak RAM)
- Zero-copy APFS seeding from pre-downloaded local GGUF workspace cache.
- ModelScope OSS CDN primary + Hugging Face fallback downloader with HTTP Range resume.
- Lazy-start `llama-server` with `-ngl 99 -t 4 -c 4096 -np 1 --no-warmup --log-disable`,
  automatic headless/sandbox Apple AMX fallback (`--device none -ngl 0 --no-mmproj-offload -fit off -t 4`),
  600s idle unload watchdog, clean FastAPI shutdown cleanup, `max_side=1024` image downscale,
  and `<think>...</think>` stripping.
"""

from __future__ import annotations

import atexit
import base64
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageOps

try:
    import certifi
except ImportError:  # pragma: no cover
    certifi = None  # type: ignore[assignment]

from .config import MODELS_DIR, ROOT_DIR
from .image_io import encode_pil_jpeg
from .logging_utils import log


DEFAULT_SEED_SOURCE_DIR = ROOT_DIR / "models"
FALLBACK_SEED_SOURCE_DIRS: tuple[Path, ...] = (
    ROOT_DIR / "models",
    Path.home() / "Library" / "Application Support" / "GradeForge" / "models",
    Path.home() / "Desktop" / "Grade-forge--ai-paper-marking-tool-main" / "models",
)
MIN_VALID_GGUF_BYTES = 80 * 1024 * 1024  # 80 MB sanity threshold for production GGUF pairs
IDLE_UNLOAD_SECONDS = 600.0


def _optimal_vlm_threads() -> str:
    cores = os.cpu_count() or 6
    return str(min(6, max(4, cores - 2)))


@dataclass(frozen=True)
class LocalVLMProfile:
    id: str
    display_name: str
    subdir: str
    model_file: str
    mmproj_file: str
    approx_model_bytes: int
    approx_mmproj_bytes: int
    peak_ram_gb: float
    ram_badge: str
    ms_repo: str
    hf_repo: str
    role_note: str
    is_ocr_specialized: bool = False


LOCAL_VLM_PROFILES: dict[str, LocalVLMProfile] = {
    "qwen3-vl-2b": LocalVLMProfile(
        id="qwen3-vl-2b",
        display_name="Offline Hybrid 3A — Qwen3-VL 2B + OpenCV CV + SymPy (Default · ~3.1 GB RAM)",
        subdir="qwen3_vl_2b",
        model_file="Qwen3VL-2B-Instruct-Q4_K_M.gguf",
        mmproj_file="mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf",
        approx_model_bytes=1_107_409_952,
        approx_mmproj_bytes=445_053_216,
        peak_ram_gb=3.1,
        ram_badge="~3.1 GB Peak RAM",
        ms_repo="Qwen/Qwen3-VL-2B-Instruct-GGUF",
        hf_repo="Qwen/Qwen3-VL-2B-Instruct-GGUF",
        role_note="Default Apple Silicon local STEM vision grader",
    ),
    "glm-ocr-0.9b": LocalVLMProfile(
        id="glm-ocr-0.9b",
        display_name="GLM-OCR 0.9B (Fast Formula & Table Spotter · ~2.0 GB RAM)",
        subdir="glm_ocr",
        model_file="GLM-OCR-Q8_0.gguf",
        mmproj_file="mmproj-GLM-OCR-Q8_0.gguf",
        approx_model_bytes=950_433_408,
        approx_mmproj_bytes=484_403_648,
        peak_ram_gb=2.0,
        ram_badge="~2.0 GB Peak RAM",
        ms_repo="ggml-org/GLM-OCR-GGUF",
        hf_repo="ggml-org/GLM-OCR-GGUF",
        role_note="Fast LaTeX formula & table cell OCR spotter",
        is_ocr_specialized=True,
    ),
    "qwen3-vl-4b": LocalVLMProfile(
        id="qwen3-vl-4b",
        display_name="Qwen3-VL 4B Instruct (High-Precision Local STEM · ~4.3 GB RAM)",
        subdir="qwen3_vl_4b",
        model_file="Qwen3VL-4B-Instruct-Q4_K_M.gguf",
        mmproj_file="mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf",
        approx_model_bytes=2_497_281_664,
        approx_mmproj_bytes=453_974_304,
        peak_ram_gb=4.3,
        ram_badge="~4.3 GB Peak RAM",
        ms_repo="Qwen/Qwen3-VL-4B-Instruct-GGUF",
        hf_repo="Qwen/Qwen3-VL-4B-Instruct-GGUF",
        role_note="Higher-capacity local vision model for dense scripts",
    ),
}

DEFAULT_LOCAL_VLM_PROFILE_ID = "qwen3-vl-2b"


def resolve_models_dir() -> Path:
    env_dir = os.environ.get("GRADEFORGE_MODELS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return MODELS_DIR


def resolve_seed_source_dirs(seed_source_dir: Optional[Path | str] = None) -> list[Path]:
    if seed_source_dir is not None:
        return [Path(seed_source_dir).expanduser().resolve()]
    cands: list[Path] = []
    env_seed = os.environ.get("GRADEFORGE_SEED_MODELS_DIR", "").strip()
    if env_seed:
        cands.append(Path(env_seed).expanduser().resolve())
    for fb in FALLBACK_SEED_SOURCE_DIRS:
        try:
            rp = fb.expanduser().resolve()
            if rp not in cands:
                cands.append(rp)
        except Exception:
            continue
    return cands or [DEFAULT_SEED_SOURCE_DIR]


def resolve_seed_source_dir(seed_source_dir: Optional[Path | str] = None) -> Path:
    cands = resolve_seed_source_dirs(seed_source_dir)
    for cand in cands:
        try:
            if cand.exists():
                return cand
        except OSError:
            continue
    return cands[0]


def resolve_llama_server_binary() -> Optional[Path]:
    env_bin = os.environ.get("GRADEFORGE_LLAMA_SERVER_BINARY", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.exists() and os.access(p, os.X_OK):
            return p

    # Bundled macOS .app layout: Contents/Resources/llm/bin/llama-server
    candidates = [
        ROOT_DIR / "llm" / "bin" / "llama-server",
        ROOT_DIR.parent / "llm" / "bin" / "llama-server",
        Path(sys.executable).resolve().parent.parent.parent / "llm" / "bin" / "llama-server",
    ]
    which_bin = shutil.which("llama-server")
    if which_bin:
        candidates.append(Path(which_bin))
    candidates.extend(
        [
            Path("/opt/homebrew/bin/llama-server"),
            Path("/usr/local/bin/llama-server"),
        ]
    )
    for cand in candidates:
        try:
            if cand.exists() and os.access(cand, os.X_OK):
                return cand
        except Exception:
            continue
    return None


def resolve_llama_mtmd_cli_binary() -> Optional[Path]:
    env_bin = os.environ.get("GRADEFORGE_LLAMA_MTMD_CLI_BINARY", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.exists() and os.access(p, os.X_OK):
            return p
    candidates = [
        ROOT_DIR / "llm" / "bin" / "llama-mtmd-cli",
        ROOT_DIR.parent / "llm" / "bin" / "llama-mtmd-cli",
        Path(sys.executable).resolve().parent.parent.parent / "llm" / "bin" / "llama-mtmd-cli",
    ]
    which_bin = shutil.which("llama-mtmd-cli")
    if which_bin:
        candidates.append(Path(which_bin))
    candidates.extend(
        [
            Path("/opt/homebrew/bin/llama-mtmd-cli"),
            Path("/usr/local/bin/llama-mtmd-cli"),
        ]
    )
    for cand in candidates:
        try:
            if cand.exists() and os.access(cand, os.X_OK):
                return cand
        except Exception:
            continue
    return None


def get_profile_paths(profile_id: str, models_dir: Optional[Path] = None) -> tuple[Path, Path]:
    prof = LOCAL_VLM_PROFILES.get(profile_id)
    if prof is None:
        raise ValueError(f"Unknown local VLM profile: {profile_id}")
    base = Path(models_dir) if models_dir is not None else resolve_models_dir()
    p_dir = base / prof.subdir
    return p_dir / prof.model_file, p_dir / prof.mmproj_file


def _effective_min_gguf_bytes(min_bytes: Optional[int] = None) -> int:
    if min_bytes is not None:
        return int(min_bytes)
    env_val = os.environ.get("GRADEFORGE_MIN_GGUF_BYTES", "").strip()
    if env_val.isdigit():
        return int(env_val)
    return MIN_VALID_GGUF_BYTES


def _profile_files_ready(profile_id: str, *, models_dir: Optional[Path] = None, eff_min: int = MIN_VALID_GGUF_BYTES) -> bool:
    m_path, mm_path = get_profile_paths(profile_id, models_dir=models_dir)
    try:
        return (
            m_path.exists()
            and mm_path.exists()
            and m_path.stat().st_size >= eff_min
            and mm_path.stat().st_size >= eff_min
        )
    except OSError:
        return False


def is_local_vlm_profile_ready(
    profile_id: str,
    *,
    models_dir: Optional[Path] = None,
    min_bytes: Optional[int] = None,
    auto_seed: bool = True,
) -> bool:
    eff_min = _effective_min_gguf_bytes(min_bytes)
    if profile_id not in LOCAL_VLM_PROFILES:
        return False
    if _profile_files_ready(profile_id, models_dir=models_dir, eff_min=eff_min):
        return True
    if auto_seed and (models_dir is None or bool(os.environ.get("GRADEFORGE_SEED_MODELS_DIR", "").strip())):
        try:
            seed_existing_local_models(models_dir=models_dir, min_bytes=eff_min)
        except Exception:
            pass
        return _profile_files_ready(profile_id, models_dir=models_dir, eff_min=eff_min)
    return False


def _copy_or_apfs_clone(src: Path, dst: Path) -> None:
    if src.resolve() == dst.resolve():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_dst = dst.with_name(dst.name + ".tmp")
    if tmp_dst.exists():
        tmp_dst.unlink(missing_ok=True)
    try:
        # macOS APFS copy-on-write clone: zero extra SSD blocks and <50 ms for multi-GB GGUF weights
        res = subprocess.run(
            ["/bin/cp", "-c", str(src), str(tmp_dst)],
            check=False,
            capture_output=True,
        )
        if res.returncode == 0 and tmp_dst.exists() and tmp_dst.stat().st_size == src.stat().st_size:
            tmp_dst.replace(dst)
            return
    except Exception:
        pass
    tmp_dst.unlink(missing_ok=True)
    shutil.copy2(src, tmp_dst)
    tmp_dst.replace(dst)


def seed_existing_local_models(
    *,
    models_dir: Optional[Path] = None,
    seed_source_dir: Optional[Path | str] = None,
    min_bytes: Optional[int] = None,
) -> dict[str, Any]:
    """
    Auto-seed pre-downloaded `.gguf` + `mmproj-*.gguf` files from `seed_source_dir`
    (or any configured workspace `models/` directory) into `MODELS_DIR` without re-downloading.
    Uses APFS CoW cloning when available.
    """
    eff_min = _effective_min_gguf_bytes(min_bytes)
    target_root = Path(models_dir).resolve() if models_dir is not None else resolve_models_dir()
    source_roots: list[Path] = []
    for p in resolve_seed_source_dirs(seed_source_dir):
        try:
            if p.exists():
                source_roots.append(p)
        except OSError:
            continue
    primary_source = source_roots[0] if source_roots else resolve_seed_source_dir(seed_source_dir)
    target_root.mkdir(parents=True, exist_ok=True)

    seeded_profiles: list[str] = []
    skipped_profiles: list[str] = []
    errors: list[str] = []

    if not source_roots:
        return {
            "modelsDir": str(target_root),
            "seedSourceDir": str(primary_source),
            "sourceExists": False,
            "seededProfiles": [],
            "skippedProfiles": [],
            "errors": [],
        }

    for pid, prof in LOCAL_VLM_PROFILES.items():
        dst_model, dst_mmproj = get_profile_paths(pid, models_dir=target_root)
        need_m = not (dst_model.exists() and dst_model.stat().st_size >= eff_min)
        need_mm = not (dst_mmproj.exists() and dst_mmproj.stat().st_size >= eff_min)
        if not need_m and not need_mm:
            skipped_profiles.append(pid)
            continue

        matched_pair: Optional[tuple[Path, Path]] = None
        for s_root in source_roots:
            if s_root.resolve() == target_root.resolve():
                continue
            src_dir = s_root / prof.subdir
            sm = src_dir / prof.model_file
            smm = src_dir / prof.mmproj_file
            try:
                if sm.exists() and smm.exists() and sm.stat().st_size >= eff_min and smm.stat().st_size >= eff_min:
                    matched_pair = (sm, smm)
                    break
            except OSError:
                continue
        if matched_pair is None:
            continue

        try:
            if need_m:
                _copy_or_apfs_clone(matched_pair[0], dst_model)
            if need_mm:
                _copy_or_apfs_clone(matched_pair[1], dst_mmproj)
            seeded_profiles.append(pid)
        except Exception as exc:
            errors.append(f"{pid}: {exc}")

    if seeded_profiles:
        log(f"Seeded local GGUF VLM profile(s) into {target_root}: {', '.join(seeded_profiles)}")
    return {
        "modelsDir": str(target_root),
        "seedSourceDir": str(primary_source),
        "sourceExists": True,
        "seededProfiles": seeded_profiles,
        "skippedProfiles": skipped_profiles,
        "errors": errors,
    }


def strip_thinking_tokens(text: str) -> str:
    """Remove `<think>...</think>` blocks and any unclosed trailing `<think>` scratchpad."""
    raw = str(text or "")
    cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<think>.*$", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
    return cleaned.strip()


def format_glm_ocr_prompt(prompt: str, *, mode: str = "formula") -> str:
    stripped = str(prompt or "").strip()
    if stripped.startswith(("Text Recognition:", "Formula Recognition:", "Table Recognition:")):
        return stripped
    prefix = "Formula Recognition:" if mode == "formula" else "Text Recognition:"
    return f"{prefix}\n{stripped}".strip()


def resize_image_bytes_for_vlm(image_bytes: bytes, *, max_side: int = 1344, quality: int = 92) -> bytes:
    """Downscale image to `max_side <= 1024` RGB JPEG for crisp, fast M1 VLM encoding."""
    with Image.open(io.BytesIO(image_bytes)) as img:
        rgb = ImageOps.exif_transpose(img).convert("RGB")
        w, h = rgb.size
        longest = max(w, h)
        if longest > max_side > 0:
            scale = max_side / float(longest)
            nw = max(1, int(round(w * scale)))
            nh = max(1, int(round(h * scale)))
            resample = getattr(Image, "Resampling", Image).LANCZOS
            rgb = rgb.resize((nw, nh), resample=resample)
        return encode_pil_jpeg(rgb, quality=quality, optimize=True)


_DOWNLOAD_LOCK = threading.Lock()
_DOWNLOAD_STATE: dict[str, dict[str, Any]] = {}


def _ca_bundle_path() -> Optional[str]:
    if certifi is not None:
        try:
            path = certifi.where()
            if path and Path(path).exists():
                return path
        except Exception:
            pass
    return None


def _build_download_urls(ms_repo: str, hf_repo: str, filename: str) -> list[tuple[str, str]]:
    return [
        ("modelscope", f"https://www.modelscope.cn/api/v1/models/{ms_repo}/repo?Revision=master&FilePath={filename}"),
        ("huggingface", f"https://huggingface.co/{hf_repo}/resolve/main/{filename}"),
    ]


def _download_file_with_resume(
    *,
    profile_id: str,
    urls: list[tuple[str, str]],
    dest_path: Path,
    prior_bytes: int,
    total_expected_bytes: int,
) -> int:
    import ssl
    import requests

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_name(dest_path.name + ".part")
    verify_arg: Any = _ca_bundle_path() or True
    last_exc: Optional[Exception] = None

    for source_name, url in urls:
        existing_part = part_path.stat().st_size if part_path.exists() else 0
        headers = {"User-Agent": "GradeForge/4.0.0"}
        if existing_part > 0:
            headers["Range"] = f"bytes={existing_part}-"
        try:
            with requests.get(
                url,
                headers=headers,
                stream=True,
                timeout=(20, 60),
                allow_redirects=True,
                verify=verify_arg,
            ) as resp:
                if resp.status_code == 416 and existing_part >= MIN_VALID_GGUF_BYTES:
                    part_path.replace(dest_path)
                    return dest_path.stat().st_size
                resp.raise_for_status()
                is_resume = resp.status_code == 206 and existing_part > 0
                mode = "ab" if is_resume else "wb"
                written = existing_part if is_resume else 0
                content_len = int(resp.headers.get("Content-Length") or 0)
                file_total = (existing_part + content_len) if is_resume and content_len else content_len
                eff_total = max(total_expected_bytes, prior_bytes + file_total)

                with _DOWNLOAD_LOCK:
                    _DOWNLOAD_STATE[profile_id]["activeSource"] = source_name

                with open(part_path, mode) as fh:
                    for chunk in resp.iter_content(chunk_size=1024 * 512):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        written += len(chunk)
                        with _DOWNLOAD_LOCK:
                            st = _DOWNLOAD_STATE[profile_id]
                            st["downloadedBytes"] = prior_bytes + written
                            if eff_total > 0:
                                st["totalBytes"] = eff_total
                                st["progressPct"] = round(min(99.9, 100.0 * (prior_bytes + written) / eff_total), 1)
            if part_path.exists() and part_path.stat().st_size >= 1024:
                part_path.replace(dest_path)
                return dest_path.stat().st_size
        except (Exception, ssl.SSLError) as exc:
            last_exc = exc
            continue

    raise RuntimeError(f"Failed downloading {dest_path.name} from ModelScope and Hugging Face: {last_exc}")


def download_local_model_sync(profile_id: str, *, models_dir: Optional[Path] = None) -> dict[str, Any]:
    prof = LOCAL_VLM_PROFILES.get(profile_id)
    if prof is None:
        raise ValueError(f"Unknown local VLM profile: {profile_id}")
    m_path, mm_path = get_profile_paths(profile_id, models_dir=models_dir)
    total_approx = prof.approx_model_bytes + prof.approx_mmproj_bytes

    with _DOWNLOAD_LOCK:
        _DOWNLOAD_STATE[profile_id] = {
            "status": "downloading",
            "progressPct": 0.0,
            "downloadedBytes": 0,
            "totalBytes": total_approx,
            "activeSource": "modelscope",
            "error": "",
        }
    try:
        done_m = m_path.stat().st_size if (m_path.exists() and m_path.stat().st_size >= MIN_VALID_GGUF_BYTES) else 0
        if done_m == 0:
            done_m = _download_file_with_resume(
                profile_id=profile_id,
                urls=_build_download_urls(prof.ms_repo, prof.hf_repo, prof.model_file),
                dest_path=m_path,
                prior_bytes=0,
                total_expected_bytes=total_approx,
            )
        done_mm = mm_path.stat().st_size if (mm_path.exists() and mm_path.stat().st_size >= MIN_VALID_GGUF_BYTES) else 0
        if done_mm == 0:
            done_mm = _download_file_with_resume(
                profile_id=profile_id,
                urls=_build_download_urls(prof.ms_repo, prof.hf_repo, prof.mmproj_file),
                dest_path=mm_path,
                prior_bytes=done_m,
                total_expected_bytes=done_m + prof.approx_mmproj_bytes,
            )
        with _DOWNLOAD_LOCK:
            _DOWNLOAD_STATE[profile_id] = {
                "status": "ready",
                "progressPct": 100.0,
                "downloadedBytes": done_m + done_mm,
                "totalBytes": done_m + done_mm,
                "activeSource": _DOWNLOAD_STATE[profile_id].get("activeSource", "modelscope"),
                "error": "",
            }
    except Exception as exc:
        with _DOWNLOAD_LOCK:
            _DOWNLOAD_STATE[profile_id]["status"] = "error"
            _DOWNLOAD_STATE[profile_id]["error"] = str(exc)
        raise
    return get_local_models_status(models_dir=models_dir)


def start_local_model_download(
    profile_id: str,
    *,
    blocking: bool = False,
    models_dir: Optional[Path] = None,
) -> dict[str, Any]:
    if profile_id not in LOCAL_VLM_PROFILES:
        raise ValueError(f"Unknown local VLM profile: {profile_id}")
    if is_local_vlm_profile_ready(profile_id, models_dir=models_dir):
        return get_local_models_status(models_dir=models_dir)
    if blocking:
        return download_local_model_sync(profile_id, models_dir=models_dir)
    with _DOWNLOAD_LOCK:
        cur = _DOWNLOAD_STATE.get(profile_id)
        if cur and cur.get("status") == "downloading":
            return get_local_models_status(models_dir=models_dir)
        _DOWNLOAD_STATE[profile_id] = {
            "status": "downloading",
            "progressPct": 0.0,
            "downloadedBytes": 0,
            "totalBytes": LOCAL_VLM_PROFILES[profile_id].approx_model_bytes + LOCAL_VLM_PROFILES[profile_id].approx_mmproj_bytes,
            "activeSource": "modelscope",
            "error": "",
        }
    t = threading.Thread(
        target=lambda: _safe_bg_download(profile_id, models_dir=models_dir),
        name=f"gf-dl-{profile_id}",
        daemon=True,
    )
    t.start()
    return get_local_models_status(models_dir=models_dir)


def _safe_bg_download(profile_id: str, *, models_dir: Optional[Path] = None) -> None:
    try:
        download_local_model_sync(profile_id, models_dir=models_dir)
    except Exception as exc:
        log(f"Local VLM download error ({profile_id}): {exc}")


class LocalVLMRuntimeManager:
    """
    Thermal-safe singleton managing at most ONE active `llama-server` child process.
    - Enforces `-t 4 -c 4096 -np 1 --no-warmup --log-disable`.
    - Falls back automatically to Apple M1 AMX (`--device none -ngl 0 --no-mmproj-offload -fit off -t 4`)
      if Metal initialization fails in headless/sandbox environments.
    - Automatically reaps idle processes after `600s` (`IDLE_UNLOAD_SECONDS`) to restore `0 MB` RAM.
    """

    def __init__(self, idle_seconds: float = IDLE_UNLOAD_SECONDS) -> None:
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._port: Optional[int] = None
        self._active_profile: Optional[str] = None
        self._active_backend: str = "unloaded"
        self._last_used: float = 0.0
        self._idle_seconds: float = idle_seconds
        self._reaper_timer: Optional[threading.Timer] = None
        self._log_file: Optional[Any] = None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._use_zero_socket_cli: bool = False
        self._cli_use_amx: bool = False

    @staticmethod
    def _allocate_port() -> int:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                return int(s.getsockname()[1])
        except PermissionError:
            return 18421

    def _schedule_idle_reaper(self) -> None:
        if self._reaper_timer is not None:
            self._reaper_timer.cancel()
        if self._proc is None:
            self._reaper_timer = None
            return
        timer = threading.Timer(self._idle_seconds, self._reap_if_idle)
        timer.daemon = True
        timer.start()
        self._reaper_timer = timer

    def _reap_if_idle(self) -> None:
        with self._lock:
            if self._proc is None:
                return
            elapsed = time.monotonic() - self._last_used
            if elapsed >= self._idle_seconds - 0.5:
                log(f"Unloading idle local VLM ({self._active_profile}) after {int(elapsed)}s to free RAM.")
                self.stop()
            else:
                self._schedule_idle_reaper()

    def status(self) -> dict[str, Any]:
        with self._lock:
            alive = self._proc is not None and self._proc.poll() is None
            if not alive and self._proc is not None:
                self._cleanup_handles_locked()
            prof = LOCAL_VLM_PROFILES.get(self._active_profile or "")
            idle_for = round(max(0.0, time.monotonic() - self._last_used), 1) if alive and self._last_used else 0.0
            return {
                "running": alive,
                "activeProfile": self._active_profile if alive else None,
                "port": self._port if alive else None,
                "backend": self._active_backend if alive else "unloaded",
                "estimatedRamGb": prof.peak_ram_gb if (alive and prof) else 0.0,
                "idleSeconds": idle_for,
                "idleUnloadLimitSeconds": self._idle_seconds,
            }

    def _cleanup_handles_locked(self) -> None:
        if self._reaper_timer is not None:
            self._reaper_timer.cancel()
            self._reaper_timer = None
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None
        self._proc = None
        self._port = None
        self._active_profile = None
        self._active_backend = "unloaded"

    def stop(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
            if proc is not None:
                try:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=3.0)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2.0)
                except Exception:
                    pass
            self._cleanup_handles_locked()
            return self.status()

    def _wait_health_locked(self, port: int, proc: subprocess.Popen[bytes], timeout_s: float = 45.0) -> tuple[bool, str]:
        deadline = time.monotonic() + timeout_s
        health_url = f"http://127.0.0.1:{port}/health"
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return False, f"llama-server exited with code {proc.returncode}"
            try:
                with self._opener.open(health_url, timeout=1.5) as resp:
                    if resp.status == 200:
                        return True, "ok"
            except urllib.error.HTTPError as exc:
                if exc.code == 503:
                    # 503 Loading Model — keep waiting until ready
                    time.sleep(0.25)
                    continue
            except Exception:
                pass
            time.sleep(0.25)
        return False, "llama-server health check timed out"

    def _spawn_profile_locked(self, profile_id: str, *, use_amx_cpu: bool, models_dir: Optional[Path] = None) -> tuple[bool, str]:
        binary = resolve_llama_server_binary()
        if binary is None:
            raise RuntimeError(
                "llama-server binary not found. Install llama.cpp (Homebrew) or use the packaged GradeForge.app."
            )
        model_path, mmproj_path = get_profile_paths(profile_id, models_dir=models_dir)
        if (not model_path.exists() or not mmproj_path.exists()) and models_dir is None:
            try:
                seed_existing_local_models(models_dir=models_dir)
            except Exception:
                pass
        if not model_path.exists() or not mmproj_path.exists():
            raise RuntimeError(
                f"Local VLM weights for '{profile_id}' are missing in {model_path.parent}. Seed or download them first."
            )

        port = self._allocate_port()
        cmd = [
            str(binary),
            "-m",
            str(model_path),
            "--mmproj",
            str(mmproj_path),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ]
        if use_amx_cpu:
            cmd.extend([
                "--device", "none", "-ngl", "0", "--no-mmproj-offload", "-fit", "off",
                "--image-max-tokens", "768", "-t", "4", "-tb", "4", "-c", "4096",
            ])
        else:
            cmd.extend(["-ngl", "99", "-t", "4", "-tb", "4", "-c", "8192"])
        cmd.extend(["-np", "1", "--repeat-penalty", "1.15", "--no-warmup", "--log-disable"])

        log_fh = tempfile.NamedTemporaryFile(prefix="gf_llama_", suffix=".log", delete=False)
        log_path = Path(log_fh.name)
        env = dict(os.environ)
        env.setdefault("NO_PROXY", "127.0.0.1,localhost")
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(binary.parent),
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                env=env,
            )
        except Exception:
            log_fh.close()
            log_path.unlink(missing_ok=True)
            raise
        self._proc = proc
        self._port = port
        self._active_profile = profile_id
        self._active_backend = "amx_cpu" if use_amx_cpu else "metal_gpu"
        self._log_file = log_fh
        self._last_used = time.monotonic()

        ok, msg = self._wait_health_locked(port, proc, timeout_s=50.0)
        stderr_tail = ""
        try:
            stderr_tail = log_path.read_text(encoding="utf-8", errors="ignore")[-1600:]
        except Exception:
            pass
        if not ok:
            self.stop()
            try:
                log_path.unlink(missing_ok=True)
            except Exception:
                pass
            return False, f"{msg} | {stderr_tail}".strip(" |")
        try:
            log_path.unlink(missing_ok=True)
        except Exception:
            pass
        self._schedule_idle_reaper()
        return True, "ok"

    def ensure_started(self, profile_id: str, *, models_dir: Optional[Path] = None) -> int:
        if profile_id not in LOCAL_VLM_PROFILES:
            raise ValueError(f"Unknown local VLM profile: {profile_id}")
        with self._lock:
            if (
                self._proc is not None
                and self._proc.poll() is None
                and self._active_profile == profile_id
                and self._port is not None
            ):
                self._last_used = time.monotonic()
                self._schedule_idle_reaper()
                return self._port

            if self._proc is not None:
                self.stop()

            ok, err_msg = self._spawn_profile_locked(profile_id, use_amx_cpu=False, models_dir=models_dir)
            if ok and self._port is not None:
                log(f"Started local VLM {profile_id} on 127.0.0.1:{self._port} (Metal GPU, -t 4 -c 4096)")
                return self._port

            # Automatic headless/sandbox fallback to Apple M1 AMX Accelerate
            if any(k in err_msg.lower() for k in ("metal", "ggml_metal", "mtl", "device", "abort", "exit")):
                log(f"Metal init unavailable for {profile_id} ({err_msg[:180]}); retrying with AMX CPU fallback...")
                ok2, err_msg2 = self._spawn_profile_locked(profile_id, use_amx_cpu=True, models_dir=models_dir)
                if ok2 and self._port is not None:
                    log(f"Started local VLM {profile_id} on 127.0.0.1:{self._port} (AMX CPU fallback)")
                    return self._port
                raise RuntimeError(f"Failed starting local VLM ({profile_id}): {err_msg2}")

            raise RuntimeError(f"Failed starting local VLM ({profile_id}): {err_msg}")

    def _chat_via_mtmd_cli(
        self,
        *,
        profile_id: str,
        user_prompt: str,
        system_prompt: str,
        images: Optional[list[bytes]],
        max_tokens: int,
        expect_json: bool,
        temperature: float,
        timeout_seconds: int,
        models_dir: Optional[Path],
    ) -> tuple[str, dict[str, Any]]:
        cli_bin = resolve_llama_mtmd_cli_binary()
        if cli_bin is None:
            raise RuntimeError("Neither llama-server loopback socket nor llama-mtmd-cli is available.")
        model_path, mmproj_path = get_profile_paths(profile_id, models_dir=models_dir)
        if (not model_path.exists() or not mmproj_path.exists()) and models_dir is None:
            try:
                seed_existing_local_models(models_dir=models_dir)
            except Exception:
                pass
        tmp_img_paths: list[str] = []
        try:
            eff_side = 768 if self._cli_use_amx else 1344
            for raw_img in (images or [])[:2]:
                resized = resize_image_bytes_for_vlm(raw_img, max_side=eff_side, quality=90)
                with tempfile.NamedTemporaryFile(prefix="gf_vlm_", suffix=".jpg", delete=False) as tf:
                    tf.write(resized)
                    tmp_img_paths.append(tf.name)

            p_threads = "4"
            n_threads = _optimal_vlm_threads()
            n_pred = min(900 if expect_json else 1200, max(512, int(max_tokens)))

            def _build_cli_cmd(use_amx: bool) -> list[str]:
                c = [str(cli_bin), "-m", str(model_path), "--mmproj", str(mmproj_path)]
                if tmp_img_paths:
                    c.extend(["--image", ",".join(tmp_img_paths)])
                    c.extend(["--image-max-tokens", "768" if use_amx else "1024"])
                if use_amx:
                    c.extend(["--device", "none", "-ngl", "0", "--no-mmproj-offload", "-fit", "off", "-t", p_threads, "-tb", p_threads, "-c", "6144"])
                else:
                    c.extend(["-ngl", "99", "-t", n_threads, "-tb", n_threads, "-c", "8192"])
                c.extend(
                    [
                        "-n", str(n_pred),
                        "--temp", str(float(max(0.0, min(1.0, temperature)))),
                        "--repeat-penalty", "1.15",
                        "--no-warmup",
                        "-sys", str(system_prompt or "Return valid JSON only."),
                        "-p", user_prompt,
                    ]
                )
                return c

            t0 = time.perf_counter()
            modes_to_try = [True] if self._cli_use_amx else [False, True]
            last_err = ""
            raw_out = ""
            backend_name = "metal_gpu_cli"
            for use_amx in modes_to_try:
                res = subprocess.run(
                    _build_cli_cmd(use_amx),
                    cwd=str(cli_bin.parent),
                    capture_output=True,
                    text=True,
                    timeout=max(45, int(timeout_seconds)),
                )
                if res.returncode == 0 and (res.stdout or "").strip():
                    if use_amx:
                        self._cli_use_amx = True
                        backend_name = "amx_cpu_cli"
                    raw_out = res.stdout
                    break
                last_err = (res.stderr or res.stdout or "").strip()[-600:]
                if not use_amx:
                    self._cli_use_amx = True
            else:
                raise RuntimeError(f"llama-mtmd-cli failed ({profile_id}): {last_err}")

            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            clean_text = strip_thinking_tokens(raw_out)
            return clean_text, {
                "provider": "local_vlm",
                "model": profile_id,
                "wireApi": "mtmd_cli_zero_socket",
                "reasoningEffort": "high",
                "backend": backend_name,
                "elapsedMs": elapsed_ms,
                "usage": {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0},
                "source": "on-device llama-mtmd-cli",
            }
        finally:
            for p_tmp in tmp_img_paths:
                try:
                    os.unlink(p_tmp)
                except OSError:
                    pass

    def chat(
        self,
        *,
        profile_id: str,
        prompt: str,
        system_prompt: str,
        images: Optional[list[bytes]] = None,
        max_tokens: int = 1600,
        expect_json: bool = False,
        temperature: float = 0.0,
        timeout_seconds: int = 180,
        models_dir: Optional[Path] = None,
    ) -> tuple[str, dict[str, Any]]:
        if profile_id not in LOCAL_VLM_PROFILES:
            raise ValueError(f"Unknown local VLM profile: {profile_id}")
        prof = LOCAL_VLM_PROFILES[profile_id]

        user_prompt = str(prompt or "")
        if prof.is_ocr_specialized:
            user_prompt = format_glm_ocr_prompt(user_prompt, mode="formula")
        if expect_json:
            wants_zone_schema = ("CroppedZoneGradingOutput" in user_prompt or '"point_ledger"' in user_prompt)
            if wants_zone_schema and "awarded_marks" not in user_prompt[:400]:
                user_prompt = (
                    "/no_think\nOutput valid JSON ONLY with \"awarded_marks\" (numeric) as the FIRST field in your JSON object. "
                    "Do NOT emit <think> blocks.\n\n" + user_prompt
                )
            elif not user_prompt.lstrip().startswith("/no_think"):
                user_prompt = "/no_think\n" + user_prompt

        port: Optional[int] = None
        if not self._use_zero_socket_cli:
            try:
                port = self.ensure_started(profile_id, models_dir=models_dir)
            except RuntimeError as srv_err:
                if resolve_llama_mtmd_cli_binary() is not None:
                    log(f"llama-server socket unavailable ({srv_err}); switching to zero-socket llama-mtmd-cli runtime.")
                    self._use_zero_socket_cli = True
                else:
                    raise
        if self._use_zero_socket_cli or port is None:
            return self._chat_via_mtmd_cli(
                profile_id=profile_id,
                user_prompt=user_prompt,
                system_prompt=system_prompt,
                images=images,
                max_tokens=max_tokens,
                expect_json=expect_json,
                temperature=temperature,
                timeout_seconds=timeout_seconds,
                models_dir=models_dir,
            )

        user_content: Any
        if images:
            parts: list[dict[str, Any]] = []
            srv_max_side = 768 if self._active_backend == "amx_cpu" else 1344
            for raw_img in images[:6]:
                resized = resize_image_bytes_for_vlm(raw_img, max_side=srv_max_side, quality=90 if srv_max_side < 1024 else 92)
                b64 = base64.b64encode(resized).decode("ascii")
                parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
            parts.append({"type": "text", "text": user_prompt})
            user_content = parts
        else:
            user_content = user_prompt

        payload: dict[str, Any] = {
            "model": profile_id,
            "messages": [
                {"role": "system", "content": str(system_prompt or "")},
                {"role": "user", "content": user_content},
            ],
            "max_tokens": max(256, min(3200, int(max_tokens))),
            "temperature": float(max(0.0, min(1.0, temperature))),
            "repeat_penalty": 1.15,
        }
        if expect_json:
            payload["response_format"] = {"type": "json_object"}

        req = urllib.request.Request(
            url=f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        t0 = time.perf_counter()
        with self._opener.open(req, timeout=max(30, int(timeout_seconds))) as resp:
            raw_body = resp.read().decode("utf-8", errors="replace")
        elapsed_ms = int((time.perf_counter() - t0) * 1000)

        with self._lock:
            self._last_used = time.monotonic()
            self._schedule_idle_reaper()
            backend_name = self._active_backend

        data = json.loads(raw_body)
        choices = data.get("choices") or []
        raw_content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            raw_content = str(msg.get("content") or "")
        clean_text = strip_thinking_tokens(raw_content)

        usage_raw = data.get("usage") or {}
        usage = {
            "inputTokens": int(usage_raw.get("prompt_tokens") or 0),
            "outputTokens": int(usage_raw.get("completion_tokens") or 0),
            "totalTokens": int(usage_raw.get("total_tokens") or 0),
        }
        meta = {
            "provider": "local_vlm",
            "model": profile_id,
            "wireApi": "chat_completions",
            "reasoningEffort": "high",
            "backend": backend_name,
            "elapsedMs": elapsed_ms,
            "usage": usage,
            "source": "on-device llama-server",
        }
        return clean_text, meta


LOCAL_VLM_MANAGER = LocalVLMRuntimeManager()
atexit.register(LOCAL_VLM_MANAGER.stop)


def get_local_models_status(*, models_dir: Optional[Path] = None, min_bytes: Optional[int] = None) -> dict[str, Any]:
    eff_min = _effective_min_gguf_bytes(min_bytes)
    if models_dir is None and not os.environ.get("GRADEFORGE_SEED_MODELS_DIR", "").strip():
        try:
            seed_existing_local_models(models_dir=None, min_bytes=eff_min)
        except Exception:
            pass
    target_root = Path(models_dir).resolve() if models_dir is not None else resolve_models_dir()
    binary = resolve_llama_server_binary()
    runtime = LOCAL_VLM_MANAGER.status()
    rows: list[dict[str, Any]] = []
    for pid, prof in LOCAL_VLM_PROFILES.items():
        m_path, mm_path = get_profile_paths(pid, models_dir=target_root)
        m_bytes = m_path.stat().st_size if m_path.exists() else 0
        mm_bytes = mm_path.stat().st_size if mm_path.exists() else 0
        ready = m_bytes >= eff_min and mm_bytes >= eff_min
        with _DOWNLOAD_LOCK:
            dl = dict(_DOWNLOAD_STATE.get(pid) or {})
        status_str = "ready" if ready else str(dl.get("status") or "missing")
        rows.append(
            {
                "id": pid,
                "choiceId": f"local_vlm:{pid}",
                "displayName": prof.display_name,
                "roleNote": prof.role_note,
                "ramBadge": prof.ram_badge,
                "peakRamGb": prof.peak_ram_gb,
                "modelFile": prof.model_file,
                "mmprojFile": prof.mmproj_file,
                "modelBytes": m_bytes,
                "mmprojBytes": mm_bytes,
                "totalBytes": m_bytes + mm_bytes,
                "approxTotalBytes": prof.approx_model_bytes + prof.approx_mmproj_bytes,
                "ready": ready,
                "loaded": bool(runtime["running"] and runtime["activeProfile"] == pid),
                "status": status_str,
                "progressPct": 100.0 if ready else float(dl.get("progressPct") or 0.0),
                "activeSource": dl.get("activeSource") or "local",
                "error": dl.get("error") or "",
            }
        )

    return {
        "modelsDir": str(target_root),
        "seedSourceDir": str(resolve_seed_source_dir()),
        "llamaServerAvailable": binary is not None,
        "llamaServerBinary": str(binary) if binary else "",
        "runtime": runtime,
        "models": rows,
    }
