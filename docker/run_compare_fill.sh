#!/usr/bin/env bash
# Convenience wrapper around the compare-fill workflow
# (.claude/commands/compare-fill.md), using the sandbox's LibreOffice
# renderer so generated.png goes through the same PDF-rasterization path
# as original.png.
#
#   run_compare_fill.sh <pdf-path> [out-dir] [seed] [locale] [vision-backend]
#
# Defaults: out-dir=/app/out/compare (i.e. ./out/compare on the host --
# docker-compose.yml mounts the whole repo at /app, so this needs no
# separate copy-out step), seed=42, locale=ru_RU, vision-backend=none.
# Set vision-backend=llm_vision (for scanned/no-text-layer PDFs) once
# LLM_PROVIDER + the matching API key env vars are set -- see
# docker/README.md.
set -euo pipefail

PDF_PATH="${1:?usage: run_compare_fill.sh <pdf-path> [out-dir] [seed] [locale] [vision-backend]}"
OUT_DIR="${2:-/app/out/compare}"
SEED="${3:-42}"
LOCALE="${4:-ru_RU}"
VISION_BACKEND="${5:-none}"

exec python -m docgen.samples.compare_to_source \
    --pdf "$PDF_PATH" \
    --out "$OUT_DIR" \
    --seed "$SEED" \
    --locale "$LOCALE" \
    --vision-backend "$VISION_BACKEND" \
    --renderer libreoffice
