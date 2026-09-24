#!/usr/bin/env bash
# Run it in the `agent` compose service (repo read-only, only out/ writable):
#   docker compose run --rm agent run_compare_fill_coddy.sh <pdf-path>
# The agent may only edit the extracted template YAML, never docgen's code.
#
# Runs the ported compare-fill skill (.coddy/skills/compare-fill/SKILL.md,
# discovered project-locally via Coddy's ${CWD}/.coddy/skills) through
# Coddy Agent (github.com/coddy-project/coddy-agent) in headless one-shot
# mode -- the actual agentic loop (look at side_by_side.png/diff.png,
# diagnose, edit code, re-run), not just the underlying docgen pipeline
# `run_compare_fill.sh` already runs directly. Driven by whichever model
# OPENAI_MODEL selects (see .env / docker/coddy/config.yaml) -- a real,
# billed (or free-tier) agent run, not a one-off API call, so expect
# several LLM calls in a row while it iterates.
#
# -permission-mode bypass: no interactive tool-approval prompts (there is
# no interactive terminal in a headless docker run to answer them).
#
#   run_compare_fill_coddy.sh <pdf-path> [out-dir] [seed] [locale]
#
# Defaults: out-dir=/app/out/compare-fill, seed=42, locale=ru_RU.
set -euo pipefail

PDF_PATH="${1:?usage: run_compare_fill_coddy.sh <pdf-path> [out-dir] [seed] [locale]}"
OUT_DIR="${2:-/app/out/compare-fill}"
SEED="${3:-42}"
LOCALE="${4:-ru_RU}"

# The PDF path is quoted *inside* the prompt text (not a shell escaping
# concern -- this whole -p value is one already-quoted bash argument) so
# a path containing spaces reads as one token to the model, matching the
# quoting convention the skill's own step 2 command uses for <path>.
exec coddy cli \
    -cwd /app \
    -permission-mode bypass \
    -p "/compare-fill \"$PDF_PATH\" --out \"$OUT_DIR\" --seed $SEED --locale $LOCALE"
