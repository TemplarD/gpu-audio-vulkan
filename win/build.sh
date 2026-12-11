#!/usr/bin/env bash
# Cross-compile the WASAPI streaming front-end from Linux.
# Requires: x86_64-w64-mingw32-gcc
set -euo pipefail
cd "$(dirname "$0")"
CC="${CC:-x86_64-w64-mingw32-gcc}"
OUT="${1:-fft_wasapi.exe}"
$CC -O2 -Wall -D_WIN32_WINNT=0x0601 \
    fft_wasapi.c wasapi.c -lole32 -luuid -o "$OUT"
echo "built: $(realpath "$OUT")"
