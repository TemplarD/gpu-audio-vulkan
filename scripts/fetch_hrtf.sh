#!/usr/bin/env bash
# fetch_hrtf.sh — download public HRTF datasets (optional, large).
set -euo pipefail
OUT="${1:-$HOME/.local/share/gpu-audio/hrtf}"
mkdir -p "$OUT"
echo "CIPIC HRTF database: public domain, ~170 MB"
echo "official: https://ece.ucdavis.edu/cipic/spatial-sound/hrtf-data"
echo "zip:      http://interface.cipic.ucdavis.edu/data/CIPIC_hrtf_database.zip"
if [ "${2:-}" != "--yes" ]; then
    echo "Run: $0 $OUT --yes   to download"
    exit 0
fi
cd "$OUT"
curl -L --fail --progress-bar -o CIPIC_hrtf_database.zip \
    http://interface.cipic.ucdavis.edu/data/CIPIC_hrtf_database.zip
unzip -o CIPIC_hrtf_database.zip
echo "done: $OUT"
echo "Convert CIPIC HRIRs to WAV pairs and add them as hrtf entries with az/el."
