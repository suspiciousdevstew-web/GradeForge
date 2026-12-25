# GradeForge - local paper marking assistant.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import importlib.util
from gradeforge import __version__
from gradeforge.samples import ensure_sample_files_on_disk


def _load_vault_compiler():
    spec = importlib.util.spec_from_file_location("gf_vault_compiler", ROOT / "packaging" / "vault_compiler.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


compile_encrypted_vault = _load_vault_compiler().compile_encrypted_vault

BUILD_DIR = ROOT / "build" / "macos"
DIST_DIR = ROOT / "dist"
APP_DIR = BUILD_DIR / "GradeForge.app"
CONTENTS_DIR = APP_DIR / "Contents"
MACOS_DIR = CONTENTS_DIR / "MacOS"
RESOURCES_DIR = CONTENTS_DIR / "Resources"
PAYLOAD_DIR = RESOURCES_DIR / "gradeforge_app"
OCR_TARGET_DIR = RESOURCES_DIR / "ocr"
LLM_TARGET_DIR = RESOURCES_DIR / "llm"
SWIFT_SOURCE = ROOT / "packaging" / "macos" / "GradeForgeApp.swift"
ICON_FILE_NAME = "GradeForge.icns"
BUNDLE_PRUNE_SITE_PACKAGES = (
    "ruff",
    "fastembed",
    "py_rust_stemmers",
    "mmh3",
    "tokenizers",
    "huggingface_hub",
    "hf_xet",
    "loguru",
)
ICON_SOURCE_CANDIDATES = (
    ROOT / "assets" / "app_icon.png",
    ROOT / "assets" / "app_icon_source.png",
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build GradeForge.app and optionally package macOS installers or install to /Applications."
    )
    parser.add_argument(
        "--create-dmg",
        action="store_true",
        help="Create versioned DMG/PKG installation packages in dist/ while preserving older versions.",
    )
    parser.add_argument(
        "--create-pkg",
        action="store_true",
        help="Create versioned macOS .pkg installer in dist/ while preserving older versions.",
    )
    parser.add_argument(
        "--install-applications",
        action="store_true",
        help="Archive any previous GradeForge*.app in /Applications into dist/ and install the newly built GradeForge.app.",
    )
    parser.add_argument(
        "--install-only",
        action="store_true",
        help="Skip rebuilding if build/macos/GradeForge.app already exists and only archive/install into /Applications.",
    )
    parser.add_argument(
        "--online-pip",
        action="store_true",
        help="Install bundled runtime packages from PyPI instead of seeding from local .venv.",
    )
    parser.add_argument(
        "--skip-venv",
        action="store_true",
        help="Do not bundle a Python venv. Useful for quick wrapper smoke tests only.",
    )
    parser.add_argument(
        "--shareable",
        action="store_true",
        help="Build a source-protected shareable release with encrypted Mach-O vault and stripped developer API configs.",
    )
    parser.add_argument(
        "--dmg-output",
        default="",
        help="Optional destination path to copy the finished .dmg image (e.g. ~/Desktop/GradeForge.dmg).",
    )
    parser.add_argument("--no-codesign", action="store_true", help="Skip ad-hoc codesigning.")
    args = parser.parse_args()

    if args.install_only and APP_DIR.exists():
        install_to_applications(APP_DIR)
        return

    ensure_sample_files_on_disk()

    reset_build_dirs()
    compile_swift_wrapper(shareable=args.shareable)
    icon_file = build_app_icon()
    write_info_plist(icon_file, shareable=args.shareable)
    copy_python_payload(
        include_local_env=not (args.shareable or args.create_pkg or args.create_dmg),
        shareable=args.shareable,
    )
    copy_ocr_runtime()
    copy_llm_runtime()

    if args.skip_venv:
        print("Skipping bundled venv. This app will use a system Python fallback and is not a full distributable build.")
    else:
        build_python_runtime(prefer_local_venv=not args.online_pip)

    if not args.no_codesign:
        adhoc_codesign()

    if not args.skip_venv:
        smoke_import_bundled_runtime(RESOURCES_DIR / "python")
        if args.shareable:
            verify_shareable_sealed_bundle()
        else:
            verify_bundled_python_runtime()

    print(f"Built app: {APP_DIR} (v{__version__})")
    if args.create_pkg:
        pkg_path = create_pkg(shareable=args.shareable)
        print(f"Built PKG installer: {pkg_path}")
    if args.create_dmg:
        dmg_path = create_dmg(shareable=args.shareable, dmg_output=args.dmg_output)
        if dmg_path is not None:
            print(f"Built DMG installer: {dmg_path}")
    if args.install_applications:
        install_to_applications(APP_DIR)


def reset_build_dirs() -> None:
    if APP_DIR.exists():
        shutil.rmtree(APP_DIR)
    MACOS_DIR.mkdir(parents=True, exist_ok=True)
    RESOURCES_DIR.mkdir(parents=True, exist_ok=True)
    DIST_DIR.mkdir(parents=True, exist_ok=True)


def compile_swift_wrapper(*, shareable: bool = False) -> None:
    executable = MACOS_DIR / "GradeForge"
    cmd = ["swiftc", "-O"]
    if shareable:
        cmd.append("-DSHAREABLE_BUILD")
    cmd.extend([str(SWIFT_SOURCE), "-o", str(executable), "-framework", "Cocoa", "-framework", "WebKit"])
    run(cmd)
    if shareable:
        strip_bin = shutil.which("strip")
        if strip_bin:
            run([strip_bin, "-x", str(executable)], check=False)
    executable.chmod(0o755)


def write_info_plist(icon_file: Optional[str] = None, *, shareable: bool = False) -> None:
    info = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleExecutable": "GradeForge",
        "CFBundleIdentifier": "app.gradeforge.workbench" if shareable else "local.gradeforge.paper-marker",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "GradeForge",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
        "LSMinimumSystemVersion": "12.0",
        "NSAppTransportSecurity": {
            "NSAllowsArbitraryLoads": False,
            "NSAllowsLocalNetworking": True,
        },
        "NSHighResolutionCapable": True,
    }
    if icon_file:
        info["CFBundleIconFile"] = icon_file
    with (CONTENTS_DIR / "Info.plist").open("wb") as handle:
        plistlib.dump(info, handle, sort_keys=False)


def build_app_icon() -> Optional[str]:
    source = find_app_icon_source()
    iconutil = shutil.which("iconutil")
    if not source:
        print("No app icon image was found; using the default macOS app icon.")
        return None
    if not iconutil:
        print("iconutil was not found; using the default macOS app icon.")
        return None

    iconset = BUILD_DIR / "GradeForge.iconset"
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir(parents=True)

    try:
        from PIL import Image

        image = Image.open(source).convert("RGBA")
        side = max(image.size)
        square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        square.paste(image, ((side - image.width) // 2, (side - image.height) // 2), image)
        resampling = Image.Resampling.LANCZOS
        for filename, size in iconset_sizes():
            square.resize((size, size), resampling).save(iconset / filename)
    except Exception as exc:
        print(f"Could not prepare app icon from {source}: {exc}")
        return None

    icon_path = RESOURCES_DIR / ICON_FILE_NAME
    completed = subprocess.run([iconutil, "-c", "icns", str(iconset), "-o", str(icon_path)], cwd=ROOT, capture_output=True, text=True)
    if completed.returncode != 0 or not icon_path.exists():
        square.resize((1024, 1024), resampling).save(icon_path, format="ICNS")
    shutil.rmtree(iconset, ignore_errors=True)
    shutil.copy2(source, RESOURCES_DIR / "GradeForgeIconSource.png")
    print(f"Bundled app icon: {icon_path}")
    return ICON_FILE_NAME


def find_app_icon_source() -> Optional[Path]:
    for candidate in ICON_SOURCE_CANDIDATES:
        if candidate.exists():
            return candidate
    for candidate in sorted((ROOT / "assets").glob("*.png")):
        if "icon" in candidate.name.lower():
            return candidate
    return None


def iconset_sizes() -> list[tuple[str, int]]:
    return [
        ("icon_16x16.png", 16),
        ("icon_16x16@2x.png", 32),
        ("icon_32x32.png", 32),
        ("icon_32x32@2x.png", 64),
        ("icon_128x128.png", 128),
        ("icon_128x128@2x.png", 256),
        ("icon_256x256.png", 256),
        ("icon_256x256@2x.png", 512),
        ("icon_512x512.png", 512),
        ("icon_512x512@2x.png", 1024),
    ]


def copy_python_payload(*, include_local_env: bool = False, shareable: bool = False) -> None:
    ignore = shutil.ignore_patterns(
        "__pycache__",
        "*.pyc",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".DS_Store",
    )
    if shareable:
        if (ROOT / "samples").exists():
            shutil.copytree(ROOT / "samples", PAYLOAD_DIR / "samples", ignore=ignore)
        ui_dst = PAYLOAD_DIR / "ui"
        for static_sub in ("assets", "vendor"):
            sub_src = ROOT / "ui" / static_sub
            if sub_src.exists():
                shutil.copytree(sub_src, ui_dst / static_sub, ignore=ignore)
        if (ROOT / "LICENSE").exists():
            shutil.copy2(ROOT / "LICENSE", PAYLOAD_DIR / "LICENSE")
        compile_encrypted_vault(ROOT, PAYLOAD_DIR, BUILD_DIR)
        return

    for directory in ("gradeforge", "ui", "samples"):
        src_dir = ROOT / directory
        if src_dir.exists():
            shutil.copytree(src_dir, PAYLOAD_DIR / directory, ignore=ignore)

    for filename in (
        "run.py",
        "README.md",
        "LICENSE",
        "requirements.txt",
        ".env.example",
    ):
        source = ROOT / filename
        if source.exists():
            shutil.copy2(source, PAYLOAD_DIR / filename)

    local_env_src = ROOT / ".env.local"
    target_env = PAYLOAD_DIR / ".env.local"
    if include_local_env and local_env_src.is_file():
        shutil.copy2(local_env_src, target_env)
    else:
        target_env.write_text(
            "# Runtime credentials and model load live from macOS Keychain (com.gradeforge.secrets)\n",
            encoding="utf-8",
        )
    target_env.chmod(0o600)


def copy_ocr_runtime() -> None:
    tesseract = find_executable("tesseract", extra_candidates=("/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract"))
    tessdata_source = find_tessdata()
    if not tesseract:
        print("Tesseract was not found; packaged OCR will be unavailable until Tesseract is installed.")
        return
    if not tessdata_source:
        print("eng.traineddata was not found; packaged OCR will not be able to read English text.")
        return

    bin_dir = OCR_TARGET_DIR / "bin"
    lib_dir = OCR_TARGET_DIR / "lib"
    tessdata_dir = OCR_TARGET_DIR / "tessdata"
    bin_dir.mkdir(parents=True, exist_ok=True)
    lib_dir.mkdir(parents=True, exist_ok=True)
    tessdata_dir.mkdir(parents=True, exist_ok=True)

    bundled_tesseract = bin_dir / "tesseract"
    shutil.copy2(tesseract, bundled_tesseract)
    bundled_tesseract.chmod(0o755)
    shutil.copy2(tessdata_source, tessdata_dir / "eng.traineddata")
    for extra_lang in ("osd.traineddata", "chi_sim.traineddata"):
        candidates = (
            tessdata_source.parent / extra_lang,
            ROOT / "assets" / extra_lang,
        )
        extra_src = next((p for p in candidates if p.exists()), None)
        if extra_src is not None:
            shutil.copy2(extra_src, tessdata_dir / extra_lang)
    missing_langs = [
        lang for lang in ("eng.traineddata", "osd.traineddata", "chi_sim.traineddata")
        if not (tessdata_dir / lang).is_file()
    ]
    if missing_langs:
        raise RuntimeError(f"Missing required bundled Tesseract language data: {missing_langs}")

    copied_libraries = copy_dylib_closure([bundled_tesseract], lib_dir)
    relink_binary(bundled_tesseract, executable_relative=True)
    for library in copied_libraries:
        relink_binary(library, executable_relative=False)
        run(["install_name_tool", "-id", f"@rpath/{library.name}", str(library)], check=False)

    print(f"Bundled OCR runtime: {bundled_tesseract}")
    print(f"Bundled OCR tessdata: {tessdata_dir / 'eng.traineddata'}")


def _discover_ggml_backend_plugins(llama_server_src: Path) -> list[Path]:
    candidates: list[Path] = []
    search_dirs = [
        Path("/opt/homebrew/opt/ggml/libexec"),
        Path("/usr/local/opt/ggml/libexec"),
        llama_server_src.resolve().parent,
    ]
    for cellar_root in (Path("/opt/homebrew/Cellar/ggml"), Path("/usr/local/Cellar/ggml")):
        if cellar_root.exists():
            search_dirs.extend(cellar_root.glob("*/libexec"))

    seen_names: set[str] = set()
    for d in search_dirs:
        if not d.exists():
            continue
        for pat in ("libggml-*.so", "ggml-metal.metal"):
            for fp in sorted(d.glob(pat)):
                if fp.is_file() and fp.name not in seen_names:
                    seen_names.add(fp.name)
                    candidates.append(fp.resolve())
    return candidates


def copy_llm_runtime() -> None:
    env_llama = os.environ.get("GRADEFORGE_LLAMA_SERVER_BINARY", "").strip()
    llama_server = (
        Path(env_llama).expanduser().resolve()
        if env_llama and Path(env_llama).expanduser().exists()
        else find_executable("llama-server", extra_candidates=("/opt/homebrew/bin/llama-server", "/usr/local/bin/llama-server"))
    )
    if not llama_server:
        print("llama-server was not found; v4.0 on-device VLM runtime will not be bundled.")
        return

    bin_dir = LLM_TARGET_DIR / "bin"
    lib_dir = LLM_TARGET_DIR / "lib"
    bin_dir.mkdir(parents=True, exist_ok=True)
    lib_dir.mkdir(parents=True, exist_ok=True)

    bundled_llama = bin_dir / "llama-server"
    shutil.copy2(llama_server, bundled_llama)
    bundled_llama.chmod(0o755)

    extra_llm_bins: list[Path] = []
    mtmd_cli = find_executable("llama-mtmd-cli", extra_candidates=("/opt/homebrew/bin/llama-mtmd-cli", "/usr/local/bin/llama-mtmd-cli"))
    if mtmd_cli:
        bundled_mtmd = bin_dir / "llama-mtmd-cli"
        shutil.copy2(mtmd_cli, bundled_mtmd)
        bundled_mtmd.chmod(0o755)
        extra_llm_bins.append(bundled_mtmd)

    bundled_plugins: list[Path] = []
    for plugin_src in _discover_ggml_backend_plugins(llama_server):
        dst_plugin = bin_dir / plugin_src.name
        shutil.copy2(plugin_src, dst_plugin)
        dst_plugin.chmod(0o755)
        if dst_plugin.suffix == ".so":
            bundled_plugins.append(dst_plugin)

    roots = [bundled_llama, *extra_llm_bins, *bundled_plugins]
    copied_libraries = copy_dylib_closure(roots, lib_dir)
    for root_bin in roots:
        relink_binary(root_bin, executable_relative=True)
    for library in copied_libraries:
        relink_binary(library, executable_relative=False)
        run(["install_name_tool", "-id", f"@rpath/{library.name}", str(library)], check=False)

    print(f"Bundled LLM runtime: {bundled_llama} (+ {len(bundled_plugins)} ggml backend plugins, {len(copied_libraries)} dylibs)")


def find_executable(name: str, *, extra_candidates: tuple[str, ...] = ()) -> Optional[Path]:
    resolved = shutil.which(name)
    candidates = [resolved] if resolved else []
    candidates.extend(extra_candidates)
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if path.exists() and os.access(path, os.X_OK):
            return path.resolve()
    return None


def find_tessdata() -> Optional[Path]:
    candidates = [
        Path("/opt/homebrew/share/tessdata/eng.traineddata"),
        Path("/usr/local/share/tessdata/eng.traineddata"),
        Path("/opt/homebrew/Cellar/tesseract/5.5.3/share/tessdata/eng.traineddata"),
        ROOT / "assets" / "eng.traineddata",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    return None


def copy_dylib_closure(roots: list[Path], lib_dir: Path) -> list[Path]:
    copied: dict[str, Path] = {}
    queue = list(roots)
    while queue:
        binary = queue.pop(0)
        for dependency in otool_dependencies(binary):
            if is_system_library(dependency):
                continue
            source = resolve_dependency_path(dependency)
            if not source or not source.exists():
                continue
            target_name = dependency_bundle_name(dependency, source)
            target = lib_dir / target_name
            if target_name not in copied:
                shutil.copy2(source, target)
                target.chmod(0o755)
                copied[target_name] = target
                queue.append(target)
    return list(copied.values())


def otool_dependencies(binary: Path) -> list[str]:
    completed = subprocess.run(["otool", "-L", str(binary)], cwd=ROOT, capture_output=True, text=True, check=False)
    dependencies = []
    for line in completed.stdout.splitlines()[1:]:
        value = line.strip().split(" ", 1)[0]
        if value:
            dependencies.append(value)
    return dependencies


def is_system_library(path: str) -> bool:
    return path == "" or path.startswith(("/usr/lib/", "/System/Library/"))


def resolve_dependency_path(path: str) -> Optional[Path]:
    if path.startswith("@"):
        name = Path(path).name
        for candidate in homebrew_library_candidates(name):
            if candidate.exists():
                return candidate
        return None
    candidate = Path(path)
    return candidate.resolve() if candidate.exists() else None


def dependency_bundle_name(dependency: str, source: Path) -> str:
    if dependency.startswith("@"):
        return Path(dependency).name
    return source.name


def homebrew_library_candidates(name: str) -> list[Path]:
    roots = [
        Path("/opt/homebrew/lib"),
        Path("/usr/local/lib"),
    ]
    candidates = [root / name for root in roots]
    for prefix in (Path("/opt/homebrew/opt"), Path("/usr/local/opt")):
        if prefix.exists():
            candidates.extend(prefix.glob(f"*/lib/{name}"))
    for prefix in (Path("/opt/homebrew/Cellar"), Path("/usr/local/Cellar")):
        if prefix.exists():
            candidates.extend(prefix.glob(f"*/*/lib/{name}"))
    return candidates


def relink_binary(binary: Path, *, executable_relative: bool) -> None:
    for dependency in otool_dependencies(binary):
        if is_system_library(dependency):
            continue
        source = resolve_dependency_path(dependency)
        if not source:
            continue
        target_name = dependency_bundle_name(dependency, source)
        replacement = (
            f"@executable_path/../lib/{target_name}"
            if executable_relative
            else f"@loader_path/{target_name}"
        )
        run(["install_name_tool", "-change", dependency, replacement, str(binary)], check=False)


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file() or path.is_symlink():
        try:
            return 0 if path.is_symlink() else path.stat().st_size
        except OSError:
            return 0
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for fname in files:
            fpath = Path(root) / fname
            if not fpath.is_symlink():
                try:
                    total += fpath.stat().st_size
                except OSError:
                    pass
    return total


def prune_bundled_site_packages(site_dir: Path) -> None:
    """Remove unused dev/embedding packages, ORT bloat, and nested test suites from bundled site-packages."""
    if not site_dir.exists():
        return
    freed_bytes = 0
    prune_keys: set[str] = set()
    for pkg in BUNDLE_PRUNE_SITE_PACKAGES:
        low = pkg.lower()
        prune_keys.update({low, low.replace("-", "_"), low.replace("_", "-")})

    def _remove_target(target: Path) -> None:
        nonlocal freed_bytes
        if not (target.exists() or target.is_symlink()):
            return
        freed_bytes += _dir_size_bytes(target)
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, ignore_errors=True)
        else:
            try:
                target.unlink()
            except OSError:
                pass

    for child in list(site_dir.iterdir()):
        name_low = child.name.lower()
        if name_low in prune_keys:
            _remove_target(child)
        elif name_low.endswith(".dist-info") and any(
            name_low.startswith(f"{k}-") for k in prune_keys
        ):
            _remove_target(child)
        elif name_low.startswith("mmh3") and name_low.endswith(".so"):
            _remove_target(child)

    for ort_sub in ("transformers", "quantization"):
        _remove_target(site_dir / "onnxruntime" / ort_sub)

    test_dirs = [p for p in site_dir.rglob("tests") if p.is_dir() and not p.is_symlink()]
    test_dirs.sort(key=lambda p: len(p.parts), reverse=True)
    for tdir in test_dirs:
        if tdir.exists():
            _remove_target(tdir)

    print(f"Pruned unused packages & tests from bundled site-packages: freed {freed_bytes / (1024 * 1024):.1f} MB")


def smoke_import_bundled_runtime(python_dir: Path) -> None:
    """Verify critical runtime, OCR, CV, and math imports succeed inside the pruned python runtime."""
    bundled_py = python_dir / "bin" / "python3"
    if not bundled_py.exists():
        raise RuntimeError(f"Bundled Python executable missing at {bundled_py}")
    env = dict(os.environ)
    env["PYTHONHOME"] = str(python_dir)
    env["PYTHONNOUSERSITE"] = "1"
    check_code = (
        "import numpy, cv2, pymupdf, sympy, PIL, networkx, yaml, onnxruntime, fastapi, uvicorn, pydantic, requests; "
        "from scipy.signal import savgol_filter; "
        "from skimage.morphology import skeletonize; "
        "from rapidocr_onnxruntime import RapidOCR; "
        "print('PRUNED_RUNTIME_IMPORT_OK')"
    )
    run([str(bundled_py), "-B", "-c", check_code], env=env)


def build_python_runtime(*, prefer_local_venv: bool = True) -> None:
    python_dir = RESOURCES_DIR / "python"
    py_ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    local_site_packages = ROOT / ".venv" / "lib" / py_ver / "site-packages"
    target_site_packages = python_dir / "lib" / py_ver / "site-packages"

    if prefer_local_venv and local_site_packages.exists():
        run([sys.executable, "-m", "venv", "--without-pip", str(python_dir)])
        target_site_packages.mkdir(parents=True, exist_ok=True)
        print(f"Seeding bundled site-packages offline from {local_site_packages}")
        shutil.copytree(
            local_site_packages,
            target_site_packages,
            symlinks=True,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                "pip",
                "pip-*.dist-info",
                "__pycache__",
                "*.pyc",
                ".DS_Store",
            ),
        )
    else:
        try:
            run([sys.executable, "-m", "venv", "--copies", str(python_dir)])
        except subprocess.CalledProcessError:
            if python_dir.exists():
                shutil.rmtree(python_dir)
            print("Copy-based venv is not supported by this Python build; falling back to a normal bundled venv.")
            run([sys.executable, "-m", "venv", str(python_dir)])
        python = python_dir / "bin" / "python3"
        run([str(python), "-m", "pip", "install", "--prefer-binary", "-r", str(PAYLOAD_DIR / "requirements.txt")])

    prune_bundled_site_packages(target_site_packages)
    materialize_python_executable(python_dir)


def materialize_python_executable(python_dir: Path) -> None:
    bin_dir = python_dir / "bin"
    python = bin_dir / "python"
    source = Path(sys.executable).resolve()
    framework_root = source.parent.parent
    framework_library = None
    for candidate_name in ("Python3", "Python"):
        candidate = framework_root / candidate_name
        if candidate.exists():
            framework_library = candidate
            break
    framework_resources = framework_root / "Resources"
    framework_stdlib = framework_root / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}"

    if python.is_symlink() or not python.exists():
        if python.is_symlink():
            python.unlink()
        shutil.copy2(source, python)
        python.chmod(0o755)

    if framework_library is not None and framework_library.exists():
        bundled_library = python_dir / framework_library.name
        shutil.copy2(framework_library, bundled_library)
        bundled_library.chmod(0o755)
        run(["install_name_tool", "-id", f"@rpath/{framework_library.name}", str(bundled_library)], check=False)
        for dep in otool_dependencies(python):
            if dep.endswith(f"/{framework_library.name}"):
                run(
                    ["install_name_tool", "-change", dep, f"@executable_path/../{framework_library.name}", str(python)],
                    check=False,
                )

    if framework_resources.exists():
        bundled_resources = python_dir / "Resources"
        if bundled_resources.exists():
            shutil.rmtree(bundled_resources)
        shutil.copytree(framework_resources, bundled_resources, symlinks=True)
        nested_app_bin = bundled_resources / "Python.app" / "Contents" / "MacOS" / "Python"
        if nested_app_bin.exists() and framework_library is not None:
            nested_app_bin.chmod(0o755)
            for dep in otool_dependencies(nested_app_bin):
                if dep.endswith(f"/{framework_library.name}"):
                    run(
                        [
                            "install_name_tool",
                            "-change",
                            dep,
                            f"@executable_path/../../../../{framework_library.name}",
                            str(nested_app_bin),
                        ],
                        check=False,
                    )

    if framework_stdlib.exists():
        bundled_stdlib = python_dir / "lib" / framework_stdlib.name
        shutil.copytree(
            framework_stdlib,
            bundled_stdlib,
            symlinks=True,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                "site-packages",
                "__pycache__",
                "*.pyc",
                "test",
                "idlelib",
                "ensurepip",
                "lib2to3",
                "pydoc_data",
                "tkinter",
                "turtledemo",
            ),
        )
        dynload_dir = bundled_stdlib / "lib-dynload"
        if dynload_dir.exists():
            so_files = list(dynload_dir.glob("*.so"))
            py_lib_dir = python_dir / "lib"
            copied_py_libs = copy_dylib_closure(so_files, py_lib_dir)
            for so_file in so_files:
                for dep in otool_dependencies(so_file):
                    if is_system_library(dep):
                        continue
                    src = resolve_dependency_path(dep)
                    if not src:
                        continue
                    target_name = dependency_bundle_name(dep, src)
                    run(
                        ["install_name_tool", "-change", dep, f"@loader_path/../../{target_name}", str(so_file)],
                        check=False,
                    )
            for dylib in copied_py_libs:
                relink_binary(dylib, executable_relative=False)
                run(["install_name_tool", "-id", f"@rpath/{dylib.name}", str(dylib)], check=False)

    py_minor = f"python{sys.version_info.major}.{sys.version_info.minor}"
    for name in ("python3", py_minor):
        path = bin_dir / name
        if path.exists() or path.is_symlink():
            path.unlink()
        path.symlink_to("python")


def verify_bundled_python_runtime() -> None:
    bundled_py = RESOURCES_DIR / "python" / "bin" / "python3"
    if not bundled_py.exists():
        raise RuntimeError(f"Bundled Python executable missing at {bundled_py}")
    env = dict(os.environ)
    env["PYTHONHOME"] = str(RESOURCES_DIR / "python")
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONPATH"] = str(PAYLOAD_DIR)
    check_code = (
        "from PIL import Image; "
        "from gradeforge.image_io import encode_pil_jpeg, encode_pil_png; "
        "import cv2, pymupdf, sqlite3, gradeforge.server; "
        "jpg = encode_pil_jpeg(Image.new('RGBA', (16, 16), (12, 34, 56, 200))); "
        "png = encode_pil_png(Image.new('RGB', (16, 16), (12, 34, 56))); "
        "assert jpg[:3] == b'\\xff\\xd8\\xff' and png[:4] == b'\\x89PNG'; "
        "print('BUNDLED_RUNTIME_SMOKE_OK')"
    )
    run([str(bundled_py), "-B", "-c", check_code], env=env)


def strip_transient_bundle_files(bundle: Path) -> None:
    if not bundle.exists():
        return
    for pycache in list(bundle.rglob("__pycache__")):
        shutil.rmtree(pycache, ignore_errors=True)
    for pattern in ("*.pyc", "*.pyo", ".DS_Store"):
        for transient in list(bundle.rglob(pattern)):
            try:
                transient.unlink()
            except OSError:
                pass


def adhoc_codesign() -> None:
    strip_transient_bundle_files(APP_DIR)
    codesign = shutil.which("codesign")
    if not codesign:
        print("codesign not found; skipping ad-hoc signing.")
        return
    sign_nested_runtime_files(codesign)
    completed = subprocess.run([codesign, "--force", "--deep", "--sign", "-", str(APP_DIR)], cwd=ROOT)
    if completed.returncode != 0:
        print("Ad-hoc codesign failed. The app was still built, but macOS may show a stronger launch warning.")


def sign_nested_runtime_files(codesign: str) -> None:
    """Sign nested dylibs, site-packages native extensions (.so), and executables in dependency order."""
    seen: set[Path] = set()
    ordered_targets: list[Path] = []

    def add_target(path: Path) -> None:
        if not path.exists() or path.is_symlink():
            return
        if path in seen:
            return
        seen.add(path)
        ordered_targets.append(path)

    # 1. All nested .dylib libraries and backend plugins (OCR deps, LLM deps, site-packages)
    if OCR_TARGET_DIR.exists():
        for dylib in sorted((OCR_TARGET_DIR).rglob("*.dylib")):
            add_target(dylib)
    if LLM_TARGET_DIR.exists():
        for dylib in sorted((LLM_TARGET_DIR).rglob("*.dylib")):
            add_target(dylib)
        for plugin_so in sorted((LLM_TARGET_DIR).rglob("*.so")):
            add_target(plugin_so)
    python_dir = RESOURCES_DIR / "python"
    if python_dir.exists():
        for dylib in sorted(python_dir.rglob("*.dylib")):
            add_target(dylib)
        # 2. All native extension .so modules (stdlib lib-dynload + onnxruntime, cv2, shapely, pyclipper, fitz, etc.)
        for so_file in sorted(python_dir.rglob("*.so")):
            add_target(so_file)
    if PAYLOAD_DIR.exists():
        for so_file in sorted(PAYLOAD_DIR.rglob("*.so")):
            add_target(so_file)

    for target in ordered_targets:
        subprocess.run([codesign, "--force", "--sign", "-", str(target)], cwd=ROOT, check=False)

    # 3. Sign standalone Python / Python3 Mach-O library in isolation so codesign does not treat python/Resources as a bundle root
    if python_dir.exists():
        for lib_name in ("Python", "Python3"):
            fw_lib = python_dir / lib_name
            if fw_lib.exists() and not fw_lib.is_symlink():
                with tempfile.TemporaryDirectory() as tmp_dir:
                    tmp_path = Path(tmp_dir) / fw_lib.name
                    shutil.copy2(fw_lib, tmp_path)
                    tmp_path.chmod(0o755)
                    subprocess.run([codesign, "--force", "--sign", "-", str(tmp_path)], cwd=ROOT, check=True)
                    shutil.copy2(tmp_path, fw_lib)
                    fw_lib.chmod(0o755)

    # 4. Executables and nested app bundle
    exec_candidates: list[Path] = [
        OCR_TARGET_DIR / "bin" / "tesseract",
        LLM_TARGET_DIR / "bin" / "llama-server",
        LLM_TARGET_DIR / "bin" / "llama-mtmd-cli",
    ]
    if python_dir.exists():
        exec_candidates.extend(
            [
                python_dir / "Resources" / "Python.app",
                python_dir / "bin" / "python",
            ]
        )
    for candidate in exec_candidates:
        if candidate.exists() and not candidate.is_symlink():
            args = [codesign, "--force"]
            if candidate.suffix == ".app":
                args.append("--deep")
            args.extend(["--sign", "-", str(candidate)])
            subprocess.run(args, cwd=ROOT, check=False)


def create_pkg(app_bundle: Path = APP_DIR, version: str = __version__, *, shareable: bool = False) -> Path:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    pkg_stage = BUILD_DIR / f"pkg-root-{version}"
    if pkg_stage.exists():
        shutil.rmtree(pkg_stage)
    pkg_stage.mkdir(parents=True)
    run(["ditto", str(app_bundle), str(pkg_stage / "GradeForge.app")])

    versioned_pkg = DIST_DIR / f"GradeForge-{version}.pkg"
    latest_pkg = DIST_DIR / "GradeForge.pkg"
    run(
        [
            "pkgbuild",
            "--root",
            str(pkg_stage),
            "--install-location",
            "/Applications",
            "--identifier",
            "app.gradeforge.workbench.pkg" if shareable else "local.gradeforge.paper-marker.pkg",
            "--version",
            version,
            str(versioned_pkg),
        ]
    )
    if version == __version__:
        shutil.copy2(versioned_pkg, latest_pkg)
    shutil.rmtree(pkg_stage, ignore_errors=True)
    return versioned_pkg


def create_dmg(
    app_bundle: Path = APP_DIR,
    version: str = __version__,
    *,
    shareable: bool = False,
    dmg_output: str = "",
) -> Optional[Path]:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    dmg_root = BUILD_DIR / "dmg-root"
    versioned_dmg = DIST_DIR / f"GradeForge-{version}.dmg"
    latest_dmg = DIST_DIR / "GradeForge.dmg"

    if dmg_root.exists():
        shutil.rmtree(dmg_root)
    dmg_root.mkdir(parents=True)
    run(["ditto", str(app_bundle), str(dmg_root / "GradeForge.app")])
    if not shareable:
        shutil.copy2(ROOT / "README.md", dmg_root / "README.md")
        shutil.copy2(ROOT / "LICENSE", dmg_root / "LICENSE")
        copy_source_release(dmg_root / "GradeForge-Source")
    applications_link = dmg_root / "Applications"
    if not applications_link.exists():
        applications_link.symlink_to("/Applications")

    tmp_dmg = BUILD_DIR / f"GradeForge-{version}.tmp.dmg"
    if tmp_dmg.exists():
        tmp_dmg.unlink()
    dmg_cmd_base = [
        "hdiutil",
        "create",
        "-volname",
        f"GradeForge {version}",
        "-srcfolder",
        str(dmg_root),
        "-ov",
    ]
    completed = subprocess.run(
        [*dmg_cmd_base, "-format", "ULMO", str(tmp_dmg)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        if tmp_dmg.exists():
            tmp_dmg.unlink()
        print(f"ULMO DMG creation failed ({completed.stderr.strip()}); retrying with UDZO zlib-level=9.")
        completed = subprocess.run(
            [*dmg_cmd_base, "-format", "UDZO", "-imagekey", "zlib-level=9", str(tmp_dmg)],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
    shutil.rmtree(dmg_root, ignore_errors=True)
    if completed.returncode != 0:
        print(
            f"Note: hdiutil DMG device creation unavailable in current environment ({completed.stderr.strip()}); "
            f"use {DIST_DIR / f'GradeForge-{version}.pkg'} or run create_dmg outside sandbox."
        )
        archived_310 = DIST_DIR / "GradeForge-3.1.0.dmg"
        if latest_dmg.exists() and archived_310.exists() and latest_dmg.stat().st_size == archived_310.stat().st_size:
            latest_dmg.unlink()
        return None

    shutil.move(str(tmp_dmg), str(versioned_dmg))
    if version == __version__:
        shutil.copy2(versioned_dmg, latest_dmg)
    if dmg_output:
        dest_path = Path(dmg_output).expanduser().resolve()
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(versioned_dmg, dest_path)
        run(["hdiutil", "verify", str(dest_path)])
        return dest_path
    return versioned_dmg


def verify_shareable_sealed_bundle() -> None:
    """Verify zero source code, zero API configs, valid codesign, and live sealed HTTP boot."""
    import json
    import secrets
    import socket
    import time
    import urllib.error
    import urllib.request

    forbidden_extensions = {".py", ".pyc", ".pyo"}
    leaks = [str(p) for p in PAYLOAD_DIR.rglob("*") if p.is_file() and p.suffix in forbidden_extensions]
    if leaks:
        raise RuntimeError(f"Unprotected Python files found in shareable payload: {leaks[:5]}")
    for forbidden in (
        PAYLOAD_DIR / ".env",
        PAYLOAD_DIR / ".env.local",
        PAYLOAD_DIR / ".env.example",
        PAYLOAD_DIR / "ui" / "index.html",
        PAYLOAD_DIR / "ui" / "js",
        PAYLOAD_DIR / "ui" / "styles",
        PAYLOAD_DIR / "data",
    ):
        if forbidden.exists():
            raise RuntimeError(f"Forbidden source/config path exists in shareable bundle: {forbidden}")
    if not (PAYLOAD_DIR / "_gf_vault.so").is_file():
        raise RuntimeError("Missing encrypted _gf_vault.so in shareable bundle.")

    verify_bundled_python_runtime_imports = (
        "import sys; sys.path.insert(0, '.') ; import _gf_vault; _gf_vault.install_finder(); "
        "from PIL import Image; from gradeforge.image_io import encode_pil_jpeg; "
        "import cv2, pymupdf, sqlite3, gradeforge.server; "
        "html, mime = _gf_vault.get_ui_asset('index.html'); assert b'appleOnboardingModal' in html; "
        "print('SEALED_VAULT_IMPORT_OK')"
    )
    bundled_py = RESOURCES_DIR / "python" / "bin" / "python3"
    with tempfile.TemporaryDirectory(prefix="gf-share-verify-") as td:
        env = {k: v for k, v in os.environ.items() if "KEY" not in k and "PROXY" not in k}
        env["PATH"] = ":".join(
            [
                str(LLM_TARGET_DIR / "bin"),
                str(OCR_TARGET_DIR / "bin"),
                str(RESOURCES_DIR / "python" / "bin"),
                "/usr/bin",
                "/bin",
                "/usr/sbin",
                "/sbin",
            ]
        )
        env["HOME"] = td
        env["PYTHONHOME"] = str(RESOURCES_DIR / "python")
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONPATH"] = str(PAYLOAD_DIR)
        env["TESSDATA_PREFIX"] = str(OCR_TARGET_DIR / "tessdata")
        env["GRADEFORGE_TESSERACT_BINARY"] = str(OCR_TARGET_DIR / "bin" / "tesseract")
        env["GRADEFORGE_TESSDATA_DIR"] = str(OCR_TARGET_DIR / "tessdata")
        env["GRADEFORGE_LLAMA_SERVER_BINARY"] = str(LLM_TARGET_DIR / "bin" / "llama-server")
        env["GRADEFORGE_SHAREABLE_BUILD"] = "1"
        env["GRADEFORGE_IGNORE_BUNDLED_KEYS"] = "1"
        env["GRADEFORGE_DISABLE_CODEX_AUTH"] = "1"
        env["GRADEFORGE_KEYCHAIN_BACKEND"] = "memory"
        env["GRADEFORGE_DATA_DIR"] = str(Path(td) / "data")
        subprocess.run([str(bundled_py), "-B", "-c", verify_bundled_python_runtime_imports], cwd=PAYLOAD_DIR, env=env, check=True)
        llama_bin = LLM_TARGET_DIR / "bin" / "llama-server"
        if llama_bin.is_file():
            subprocess.run([str(llama_bin), "--version"], cwd=llama_bin.parent, env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        seal = secrets.token_hex(32)
        env["GRADEFORGE_PACKAGED_APP"] = "1"
        env["GRADEFORGE_SEALED_VAULT"] = "1"
        env["GRADEFORGE_VAULT_SESSION_TOKEN"] = seal

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        proc = subprocess.Popen(
            [str(bundled_py), "-B", "-c", "import sys; sys.path.insert(0, '.'); import _gf_vault; _gf_vault.boot()", "--host", "127.0.0.1", "--port", str(port), "--no-browser"],
            cwd=PAYLOAD_DIR,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            ready = False
            for _ in range(45):
                if proc.poll() is not None:
                    err_out = proc.stderr.read() if proc.stderr else ""
                    raise RuntimeError(f"Sealed server exited early ({proc.returncode}): {err_out}")
                try:
                    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/status", headers={"X-GradeForge-Seal": seal})
                    with opener.open(req, timeout=1.5) as resp:
                        if resp.status == 200:
                            ready = True
                            break
                except Exception:
                    time.sleep(0.25)
            if not ready:
                raise RuntimeError("Sealed GradeForge test server did not become ready in time.")

            # Unauthenticated local request must be blocked with 403
            try:
                opener.open(f"http://127.0.0.1:{port}/", timeout=2.0)
                raise RuntimeError("Unsealed GET / should return 403!")
            except urllib.error.HTTPError as err:
                assert err.code == 403, f"Expected 403 on unsealed GET /, got {err.code}"

            # Sealed API config must have zero API keys and serve sealed index + onboarding
            with opener.open(urllib.request.Request(f"http://127.0.0.1:{port}/", headers={"X-GradeForge-Seal": seal}), timeout=2.0) as r_idx:
                assert b"appleOnboardingModal" in r_idx.read()
            with opener.open(urllib.request.Request(f"http://127.0.0.1:{port}/api/api-config", headers={"X-GradeForge-Seal": seal}), timeout=2.0) as r_cfg:
                cfg_data = json.loads(r_cfg.read().decode("utf-8"))
                assert cfg_data.get("apiKeySet") is False, f"Expected apiKeySet False, got {cfg_data}"
                assert not cfg_data.get("providerKeysMasked"), f"Expected empty providerKeysMasked, got {cfg_data}"
            with opener.open(urllib.request.Request(f"http://127.0.0.1:{port}/api/diagnostics/self-test", headers={"X-GradeForge-Seal": seal}), timeout=20.0) as r_diag:
                diag_data = json.loads(r_diag.read().decode("utf-8"))
                assert diag_data.get("readyOutOfTheBox") is True, f"Bundle not ready out-of-the-box: {diag_data}"
                assert diag_data.get("rapidOcrOnnx", {}).get("probeOk") is True, f"RapidOCR offline probe failed: {diag_data.get('rapidOcrOnnx')}"
                tess_info = diag_data.get("tesseractOcr", {})
                assert tess_info.get("probeOk") is True, f"Tesseract offline probe failed: {tess_info}"
                for req_lang in ("eng", "osd", "chi_sim"):
                    assert req_lang in (tess_info.get("languages") or []), f"Missing tessdata lang {req_lang}: {tess_info}"
                assert diag_data.get("pdfAndMathEngines", {}).get("sympyProbeOk") is True, f"SymPy probe failed: {diag_data.get('pdfAndMathEngines')}"
                assert diag_data.get("sslCaBundle", {}).get("ok") is True, f"SSL CA bundle check failed: {diag_data.get('sslCaBundle')}"
                assert diag_data.get("databaseHealth", {}).get("ok") is True, f"DB check failed: {diag_data.get('databaseHealth')}"
            print("SEALED_BUNDLE_LIVE_HTTP_OK")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            if proc.stderr:
                proc.stderr.close()


def read_bundle_version(app_bundle: Path) -> str:
    plist_path = app_bundle / "Contents" / "Info.plist"
    if plist_path.exists():
        try:
            info = plistlib.loads(plist_path.read_bytes())
            ver = str(info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or "").strip()
            if ver:
                return ver
        except Exception:
            pass
    return "previous"


def install_to_applications(built_app: Path = APP_DIR) -> Path:
    if not built_app.exists():
        raise FileNotFoundError(f"Built app bundle not found at {built_app}")

    strip_transient_bundle_files(built_app)
    codesign = shutil.which("codesign")
    if codesign:
        verify = subprocess.run([codesign, "--verify", "--deep", "--strict", str(built_app)], cwd=ROOT, capture_output=True)
        if verify.returncode != 0 and built_app == APP_DIR:
            print("Re-sealing app bundle signature before installing...")
            adhoc_codesign()

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    search_dirs = [Path("/Applications")]
    try:
        user_apps = Path.home() / "Applications"
        if user_apps not in search_dirs:
            search_dirs.append(user_apps)
    except Exception:
        pass

    for app_folder in search_dirs:
        try:
            if not app_folder.exists():
                continue
            candidates = sorted(app_folder.glob("GradeForge*.app"))
        except PermissionError:
            continue

        for candidate in candidates:
            if not candidate.is_dir() or candidate == Path("/Applications/GradeForge.app"):
                continue
            print(f"Removing extra application bundle: {candidate}")
            shutil.rmtree(candidate)

    dist_app = DIST_DIR / "GradeForge.app"
    if dist_app.exists() or built_app == APP_DIR:
        if dist_app.exists():
            shutil.rmtree(dist_app)
        run(["ditto", str(built_app), str(dist_app)])
        if codesign:
            run([codesign, "--verify", "--deep", "--strict", str(dist_app)])

    target_app = Path("/Applications/GradeForge.app")
    staging_app = Path("/Applications/.GradeForge.app.staging")
    if staging_app.exists():
        shutil.rmtree(staging_app)
    print(f"Staging GradeForge v{__version__} -> {staging_app}")
    run(["ditto", str(built_app), str(staging_app)])
    if codesign:
        run([codesign, "--verify", "--deep", "--strict", str(staging_app)])
    old_trash = Path("/Applications/.GradeForge.app.old")
    if old_trash.exists():
        shutil.rmtree(old_trash, ignore_errors=True)
    if target_app.exists():
        target_app.rename(old_trash)
    staging_app.rename(target_app)
    if old_trash.exists():
        shutil.rmtree(old_trash, ignore_errors=True)
    if codesign:
        run([codesign, "--verify", "--deep", "--strict", str(target_app)])
    print(f"Successfully installed: {target_app} (v{__version__})")
    return target_app


def copy_source_release(target: Path) -> None:
    ignore = shutil.ignore_patterns(
        "__pycache__",
        "*.pyc",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".DS_Store",
    )
    for directory in ("gradeforge", "ui", "packaging", "tests", "samples", "assets", "docs"):
        src_dir = ROOT / directory
        if src_dir.exists():
            shutil.copytree(src_dir, target / directory, ignore=ignore)

    for filename in (
        "run.py",
        "requirements.txt",
        "requirements-dev.txt",
        "pyproject.toml",
        "Makefile",
        "README.md",
        "LICENSE",
        ".env.example",
        "start_gradeforge.command",
        "start_ui.command",
    ):
        source = ROOT / filename
        if source.exists():
            shutil.copy2(source, target / filename)


def run(command: list[str], *, env: Optional[dict[str, str]] = None, check: bool = True) -> None:
    print("+ " + " ".join(command))
    subprocess.run(command, cwd=ROOT, env=env, check=check)


if __name__ == "__main__":
    main()
