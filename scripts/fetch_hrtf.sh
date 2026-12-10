#!/usr/bin/env bash
# fetch_hrtf.sh — download public HRTF datasets (optional, large).
set -euo pipefail
OUT="${1:-$HOME/.local/share/gpu-audio/hrtf}"
mkdir -p "$OUT"
echo "CIPIC HRTF database: public domain, ~170 MB"
echo "official: https://ece.ucdavis.edu/cipic/spatial-sound/hrtf-data"
echo "github mirror: https://github.com/amini-allight/cipic-hrtf-database"
echo "zip:      http://interface.cipic.ucdavis.edu/data/CIPIC_hrtf_database.zip"
if [ "${2:-}" != "--yes" ]; then
    echo "Run: $0 $OUT --yes   to download"
    exit 0
fi
cd "$OUT"
# Official archive first; it is sometimes offline/slow. Fall back to the
# public GitHub mirror (raw .mat files, no archive).
if curl -L --fail --connect-timeout 20 --max-time 180 --progress-bar \
    -o CIPIC_hrtf_database.zip \
    http://interface.cipic.ucdavis.edu/data/CIPIC_hrtf_database.zip; then
    unzip -o CIPIC_hrtf_database.zip
else
    rm -f CIPIC_hrtf_database.zip
    echo "official mirror failed; cloning GitHub mirror..."
    if [ ! -d cipic-github/.git ]; then
        git clone --depth 1 https://github.com/amini-allight/cipic-hrtf-database.git cipic-github
    else
        git -C cipic-github pull --ff-only
    fi
fi
echo "done: $OUT"
echo "CIPIC .mat files: standard_hrir_database/subject_*/hrir_final.mat"
echo "Convert CIPIC HRIRs to WAV pairs and add them as hrtf entries with az/el."
