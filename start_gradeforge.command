#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

APP_HOST="${GRADEFORGE_HOST:-127.0.0.1}"
APP_PORT="${GRADEFORGE_PORT:-3000}"
APP_URL="http://${APP_HOST}:${APP_PORT}"
VENV_DIR=".venv"
STAMP_FILE="${VENV_DIR}/.requirements.stamp"

pick_python() {
  if [ -n "${PYTHON_BIN:-}" ]; then
    echo "${PYTHON_BIN}"
    return 0
  fi
  for candidate in python3.12 python3.11 python3.13 python3.10 python3; do
    if command -v "${candidate}" >/dev/null 2>&1; then
      if "${candidate}" -c "import sys; raise SystemExit(0 if (3, 10) <= sys.version_info[:2] <= (3, 14) else 1)" >/dev/null 2>&1; then
        command -v "${candidate}"
        return 0
      fi
    fi
  done
  command -v python3 || true
}

PYTHON_BIN="$(pick_python)"

echo "GradeForge startup"
echo "Project: $(pwd)"

if [ -z "${PYTHON_BIN}" ] || ! command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
  echo "Compatible Python (3.10+) was not found. Install Python 3.12, then run this file again."
  exit 1
fi

if [ ! -d "${VENV_DIR}" ]; then
  echo "Creating Python environment with ${PYTHON_BIN}..."
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
fi

# shellcheck disable=SC1091
source "${VENV_DIR}/bin/activate"

if [ ! -f "${STAMP_FILE}" ] || [ requirements.txt -nt "${STAMP_FILE}" ]; then
  echo "Installing GradeForge dependencies..."
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt
  date > "${STAMP_FILE}"
fi

if ! command -v tesseract >/dev/null 2>&1; then
  echo "Warning: Tesseract OCR is not installed or not on PATH."
  echo "  brew install tesseract"
fi

echo "Opening ${APP_URL}"
if command -v open >/dev/null 2>&1; then
  (sleep 1.5 && open "${APP_URL}") >/dev/null 2>&1 &
fi

exec python run.py --host "${APP_HOST}" --port "${APP_PORT}" --no-browser
