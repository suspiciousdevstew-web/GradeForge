from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import time
import certifi
import requests

existing_ca = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE") or ""
CA_CERT = existing_ca if (existing_ca and Path(existing_ca).is_file()) else certifi.where()

WORKSPACE = Path(os.environ["GEMINI_WORKSPACE_DIR"])
MODELS_DIR = WORKSPACE / "models"
MODELS_DIR.mkdir(parents=True, exist_ok=True)

MIRRORS = ["https://hf-mirror.com", "https://huggingface.co"]
best_mirror = MIRRORS[0]
for m in MIRRORS:
    try:
        t0 = time.perf_counter()
        r = requests.head(
            f"{m}/ggml-org/GLM-OCR-GGUF/resolve/main/GLM-OCR-Q8_0.gguf",
            verify=CA_CERT,
            timeout=6,
            allow_redirects=True,
        )
        if r.status_code < 400:
            best_mirror = m
            print(f"Mirror {m} reachable in {(time.perf_counter()-t0)*1000:.0f}ms (HTTP {r.status_code})", flush=True)
            break
    except Exception as exc:
        print(f"Mirror {m} probe failed: {exc}", flush=True)

FILES_TO_FETCH = [
    ("glm_ocr", "ggml-org/GLM-OCR-GGUF", "GLM-OCR-Q8_0.gguf"),
    ("glm_ocr", "ggml-org/GLM-OCR-GGUF", "mmproj-GLM-OCR-Q8_0.gguf"),
    ("qwen3_vl_2b", "Qwen/Qwen3-VL-2B-Instruct-GGUF", "Qwen3VL-2B-Instruct-Q4_K_M.gguf"),
    ("qwen3_vl_2b", "Qwen/Qwen3-VL-2B-Instruct-GGUF", "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf"),
    ("qwen3_vl_4b", "unsloth/Qwen3-VL-4B-Instruct-GGUF", "Qwen3-VL-4B-Instruct-Q4_K_M.gguf"),
    ("qwen3_vl_4b", "unsloth/Qwen3-VL-4B-Instruct-GGUF", "mmproj-F16.gguf"),
]


def fetch_gguf(item):
    sub, repo_id, fname = item
    dest = MODELS_DIR / sub
    dest.mkdir(parents=True, exist_ok=True)
    out_file = dest / Path(fname).name
    if out_file.exists() and out_file.stat().st_size > 100_000_000:
        return f"CACHED {sub}/{out_file.name} ({out_file.stat().st_size/1e6:.1f} MB)"
    tmp_file = out_file.with_suffix(out_file.suffix + ".part")
    t0 = time.perf_counter()

    for attempt in range(1, 8):
        mirror = best_mirror if attempt <= 5 else "https://huggingface.co"
        url = f"{mirror}/{repo_id}/resolve/main/{fname}"
        existing = tmp_file.stat().st_size if tmp_file.exists() else 0
        headers = {"Range": f"bytes={existing}-"} if existing > 0 else {}
        try:
            with requests.get(
                url,
                headers=headers,
                stream=True,
                verify=CA_CERT,
                timeout=(15, 45),
                allow_redirects=True,
            ) as r:
                if r.status_code == 416:
                    break
                if existing > 0 and r.status_code == 200:
                    existing = 0
                    mode = "wb"
                else:
                    r.raise_for_status()
                    mode = "ab" if existing > 0 else "wb"
                total = existing + int(r.headers.get("Content-Length") or 0)
                done = existing
                last_log = time.perf_counter()
                with open(tmp_file, mode) as f:
                    for chunk in r.iter_content(chunk_size=4 * 1024 * 1024):
                        if chunk:
                            f.write(chunk)
                            done += len(chunk)
                            now = time.perf_counter()
                            if now - last_log > 8.0:
                                rate = (done - existing) / max(0.1, now - t0) / 1e6
                                pct = (100.0 * done / total) if total else 0.0
                                print(
                                    f"  [{sub}/{out_file.name}] {done/1e6:.0f}/{total/1e6:.0f} MB ({pct:.0f}%, {rate:.1f} MB/s)",
                                    flush=True,
                                )
                                last_log = now
                break
        except Exception as exc:
            print(f"  [Retry {attempt}/7 {sub}/{out_file.name}] {exc}", flush=True)
            time.sleep(2 * attempt)
    else:
        raise RuntimeError(f"Could not finish downloading {sub}/{out_file.name}")

    tmp_file.rename(out_file)
    return f"READY {sub}/{out_file.name} ({out_file.stat().st_size/1e6:.1f} MB in {time.perf_counter()-t0:.1f}s)"


if __name__ == "__main__":
    print(f"Downloading 6 GGUF files from {best_mirror}...", flush=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(fetch_gguf, it) for it in FILES_TO_FETCH]
        for fut in as_completed(futs):
            print(" ->", fut.result(), flush=True)
    print("ALL GGUF MODELS READY!", flush=True)
