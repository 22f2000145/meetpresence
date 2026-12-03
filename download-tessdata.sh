#!/usr/bin/env bash
# Fetch the English OCR model used by the scanner.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
mkdir -p tessdata
if [ -s tessdata/eng.traineddata ]; then
  echo "tessdata/eng.traineddata already present"
  exit 0
fi
curl -fsSL --retry 2 -o tessdata/eng.traineddata \
  https://github.com/tesseract-ocr/tessdata_fast/raw/main/eng.traineddata
echo "saved tessdata/eng.traineddata"
