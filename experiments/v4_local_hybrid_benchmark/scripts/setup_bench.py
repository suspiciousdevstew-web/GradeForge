import os
import subprocess
import sys
from pathlib import Path
import certifi

WORKSPACE = Path(os.environ["GEMINI_WORKSPACE_DIR"])
VENV_DIR = WORKSPACE / "bench_venv"
MODELS_DIR = WORKSPACE / "models"
MODELS_DIR.mkdir(parents=True, exist_ok=True)

# If command runs with RequiresNetworkAccess=true, a sandbox proxy CA may be injected in SSL_CERT_FILE/REQUESTS_CA_BUNDLE;
# respect any existing valid file in SSL_CERT_FILE/REQUESTS_CA_BUNDLE, otherwise use certifi.where()!
existing_ca = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE") or ""
CA_CERT = existing_ca if (existing_ca and Path(existing_ca).is_file()) else certifi.where()
print(f"Using CA bundle: {CA_CERT}")

env = os.environ.copy()
env["SSL_CERT_FILE"] = CA_CERT
env["REQUESTS_CA_BUNDLE"] = CA_CERT
env["CURL_CA_BUNDLE"] = CA_CERT
env["PIP_CERT"] = CA_CERT

BENCH_PY = str(VENV_DIR / "bin/python")

# Run pip with pip._vendor.truststore disabled so it uses OpenSSL + CA_CERT instead of sandbox-blocked macOS SecTrust (-26276)
pip_shim = f"""
import sys
import ssl
import certifi
sys.modules['pip._vendor.truststore'] = None
from pip._internal.cli.main import main
sys.exit(main([
    'install',
    '--cert', {CA_CERT!r},
    '--trusted-host', 'pypi.org',
    '--trusted-host', 'files.pythonhosted.org',
    '--quiet',
    '--disable-pip-version-check',
    'sympy',
    'scipy',
    'scikit-image',
    'rapid-latex-ocr',
    'huggingface_hub',
]))
"""
print("Installing sympy, scipy, scikit-image, rapid-latex-ocr, huggingface_hub via OpenSSL...")
subprocess.run([BENCH_PY, "-c", pip_shim], check=True, env=env)
print("Python packages installed successfully!")

dl_code = """
import os
from pathlib import Path
from huggingface_hub import HfApi, hf_hub_download

api = HfApi()
models_dir = Path(os.environ["GEMINI_WORKSPACE_DIR"]) / "models"

targets = [
    ("ggml-org/GLM-OCR-GGUF", "glm_ocr"),
    ("Qwen/Qwen3-VL-2B-Instruct-GGUF", "qwen3_vl_2b"),
    ("unsloth/Qwen3-VL-4B-Instruct-GGUF", "qwen3_vl_4b"),
]

for repo_id, sub in targets:
    dest = models_dir / sub
    dest.mkdir(parents=True, exist_ok=True)
    files = api.list_repo_files(repo_id)
    ggufs = [f for f in files if f.endswith(".gguf")]
    print(f"Repo {repo_id}: {len(ggufs)} GGUF files", flush=True)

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

    print(f" -> Downloading {sub}: main={chosen_main}, mmproj={chosen_mm}", flush=True)
    for fname in [chosen_main, chosen_mm]:
        if fname:
            p = hf_hub_download(repo_id=repo_id, filename=fname, local_dir=str(dest))
            print(f"    Saved: {Path(p).name} ({Path(p).stat().st_size / 1e6:.1f} MB)", flush=True)
"""
subprocess.run([BENCH_PY, "-c", dl_code], check=True, env=env)
print("ALL BENCHMARK PACKAGES AND GGUF MODELS READY.")
