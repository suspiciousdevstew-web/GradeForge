from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import time
import certifi
import rapid_latex_ocr
import requests
from huggingface_hub import HfApi

os.environ["HF_HUB_DISABLE_XET"] = "1"
existing_ca = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE") or ""
CA_CERT = existing_ca if (existing_ca and Path(existing_ca).is_file()) else certifi.where()
os.environ["SSL_CERT_FILE"] = CA_CERT
os.environ["REQUESTS_CA_BUNDLE"] = CA_CERT

WORKSPACE = Path(os.environ["GEMINI_WORKSPACE_DIR"])
MODELS_DIR = WORKSPACE / "models"
MODELS_DIR.mkdir(parents=True, exist_ok=True)

download_jobs = []

# 1) RapidLaTeX-OCR ONNX assets
latex_models_dir = Path(rapid_latex_ocr.__file__).resolve().parent / "models"
latex_models_dir.mkdir(parents=True, exist_ok=True)
gh_base = "https://github.com/RapidAI/RapidLaTeXOCR/releases/download/v0.0.0"
for fn in ["image_resizer.onnx", "encoder.onnx", "decoder.onnx", "tokenizer.json"]:
    download_jobs.append(("rapid_latex_ocr", fn, f"{gh_base}/{fn}", latex_models_dir / fn, 10_000))

# 2) Three compact local GGUF VLMs
api = HfApi()
targets = [
    ("ggml-org/GLM-OCR-GGUF", "glm_ocr"),
    ("Qwen/Qwen3-VL-2B-Instruct-GGUF", "qwen3_vl_2b"),
    ("unsloth/Qwen3-VL-4B-Instruct-GGUF", "qwen3_vl_4b"),
]

for repo_id, sub in targets:
    dest = MODELS_DIR / sub
    dest.mkdir(parents=True, exist_ok=True)
    files = api.list_repo_files(repo_id)
    ggufs = [f for f in files if f.endswith(".gguf")]
    mmprojs = [f for f in ggufs if "mmproj" in f.lower()]
    mains = [f for f in ggufs if "mmproj" not in f.lower()]

    chosen_main = None
    for pref in ["q4_k_m", "q4_k", "q8_0", "f16"]:
        for m in mains:
            if pref in m.lower():
                chosen_main = m
                break
        if chosen_main:
            break
    if not chosen_main and mains:
        chosen_main = mains[0]

    chosen_mm = None
    for pref in ["q8_0", "f16", "bf16"]:
        for mm in mmprojs:
            if pref in mm.lower():
                chosen_mm = mm
                break
        if chosen_mm:
            break
    if not chosen_mm and mmprojs:
        chosen_mm = mmprojs[0]

    for fname in [chosen_main, chosen_mm]:
        if fname:
            url = f"https://huggingface.co/{repo_id}/resolve/main/{fname}"
            out_file = dest / Path(fname).name
            download_jobs.append((sub, fname, url, out_file, 50_000_000))


def fetch_file_resumable(job):
    sub, fname, url, out_file, min_bytes = job
    if out_file.exists() and out_file.stat().st_size >= min_bytes:
        return f"SKIP (cached) {sub}/{out_file.name}: {out_file.stat().st_size / 1e6:.2f} MB"
    tmp_file = out_file.with_suffix(out_file.suffix + ".part")
    t0 = time.perf_counter()

    for attempt in range(1, 7):
        existing = tmp_file.stat().st_size if tmp_file.exists() else 0
        headers = {"Range": f"bytes={existing}-"} if existing > 0 else {}
        try:
            with requests.get(url, headers=headers, stream=True, verify=CA_CERT, timeout=(20, 60), allow_redirects=True) as r:
                if r.status_code == 416:
                    break
                if existing > 0 and r.status_code == 200:
                    existing = 0
                    mode = "wb"
                else:
                    r.raise_for_status()
                    mode = "ab" if existing > 0 else "wb"
                rem = int(r.headers.get("Content-Length") or 0)
                total = existing + rem
                done = existing
                last_log = time.perf_counter()
                with open(tmp_file, mode) as f:
                    for chunk in r.iter_content(chunk_size=2 * 1024 * 1024):
                        if chunk:
                            f.write(chunk)
                            done += len(chunk)
                            now = time.perf_counter()
                            if now - last_log > 10.0:
                                pct = (100.0 * done / total) if total else 0.0
                                print(f"   [{sub}/{out_file.name}] {done/1e6:.0f}/{total/1e6:.0f} MB ({pct:.0f}%)", flush=True)
                                last_log = now
                break
        except Exception as exc:
            print(f"   [RETRY {attempt}/6 {sub}/{out_file.name}] {exc}", flush=True)
            time.sleep(2 * attempt)
    else:
        raise RuntimeError(f"Failed to download {sub}/{out_file.name} after 6 attempts")

    tmp_file.rename(out_file)
    dt = time.perf_counter() - t0
    return f"DONE {sub}/{out_file.name}: {out_file.stat().st_size / 1e6:.2f} MB in {dt:.1f}s"


print(f"Downloading {len(download_jobs)} model files with HTTP Range resume...", flush=True)
with ThreadPoolExecutor(max_workers=4) as pool:
    futs = [pool.submit(fetch_file_resumable, j) for j in download_jobs]
    for fut in as_completed(futs):
        print("  ->", fut.result(), flush=True)

print("Verifying LaTeXOCR() initialization...", flush=True)
from rapid_latex_ocr import LaTeXOCR
_ = LaTeXOCR()
print("ALL ONNX AND GGUF MODELS READY!", flush=True)
