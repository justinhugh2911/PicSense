#!/usr/bin/env bash
# Linux build script
#
# Usage (from the project root):
#   bash build/build_linux.sh                  # onedir (recommended)
#   PICSENSE_BUILD_MODE=onefile bash build/build_linux.sh
#   SKIP_TESTS=1 CONSOLE=1 bash build/build_linux.sh
#
# Notes:
#   * The intermediate artifact build/<app>/<app> is NOT runnable (no _internal/);
#     always run dist/<app>/<app>. The script removes the intermediate binary.
#   * Video preview needs a Qt Multimedia backend (GStreamer):
#       Debian/Ubuntu: sudo apt install libgstreamer1.0-0 gstreamer1.0-plugins-good
#       Fedora:        sudo dnf install gstreamer1-plugins-good
set -euo pipefail

PYTHON="${PYTHON:-python3}"
APP_NAME="PicSense"
MODE="${PICSENSE_BUILD_MODE:-onedir}"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

export PICSENSE_BUILD_MODE="$MODE"
if [ "${CONSOLE:-0}" = "1" ]; then export PICSENSE_BUILD_CONSOLE=1; fi
if [ "${SHIP_CONFIG:-0}" = "1" ]; then export PICSENSE_SHIP_CONFIG=1; fi

echo "=== 1/5 Environment check ==="
"$PYTHON" --version
"$PYTHON" -c "import PySide6, PIL, piexif, mutagen, hachoir; print('runtime deps OK, PySide6=' + PySide6.__version__)"
if [ -f assets/icon.ico ]; then echo "  icon: assets/icon.ico"; else echo "  WARNING: assets/icon.ico missing"; fi

if [ "${SKIP_TESTS:-0}" = "1" ]; then
    echo "=== 2/5 Self-check skipped (SKIP_TESTS=1) ==="
else
    echo "=== 2/5 Self-check (compile + pyflakes + tests + GUI smoke) ==="
    QT_QPA_PLATFORM=offscreen "$PYTHON" tools/verify.py
fi

echo "=== 3/5 PyInstaller ($MODE) ==="
"$PYTHON" -m PyInstaller PicSense.spec --noconfirm --clean

echo "=== 4/5 Smoke test ==="
if [ "$MODE" = "onefile" ]; then
    TARGET="dist/${APP_NAME}"
else
    TARGET="dist/${APP_NAME}/${APP_NAME}"
fi
if [ ! -x "$TARGET" ]; then
    echo "Artifact not found or not executable: $TARGET" >&2
    exit 1
fi
chmod +x "$TARGET"
QT_QPA_PLATFORM=offscreen setsid "$TARGET" >/tmp/bp_smoke_out.txt 2>/tmp/bp_smoke_err.txt &
SMOKE_PID=$!
sleep 12
if ! kill -0 "$SMOKE_PID" 2>/dev/null; then
    echo "FAILED: the artifact exited immediately" >&2
    tail -n 20 /tmp/bp_smoke_err.txt >&2 || true
    exit 1
fi
kill "$SMOKE_PID" 2>/dev/null || true
echo "  OK: artifact started and stayed alive."

echo "=== 5/5 Summary ==="
VERSION="$(date +%Y%m%d)"
if command -v zip >/dev/null 2>&1; then
    if [ "$MODE" = "onefile" ]; then
        (cd dist && zip -q "${APP_NAME}-linux-${VERSION}.zip" "${APP_NAME}")
    else
        (cd dist && zip -qr "${APP_NAME}-linux-${VERSION}.zip" "${APP_NAME}")
    fi
    echo "  Package: dist/${APP_NAME}-linux-${VERSION}.zip"
else
    (cd dist && tar -czf "${APP_NAME}-linux-${VERSION}.tar.gz" "${APP_NAME}"*)
    echo "  Package: dist/${APP_NAME}-linux-${VERSION}.tar.gz (zip not installed)"
fi
echo "  Run: $TARGET"
echo "  config.json / patterns.json are created on first run next to the binary."
