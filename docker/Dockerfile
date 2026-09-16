# Isolated sandbox for exercising docgen's own skills (extract -> fill ->
# build -> render, i.e. the .claude/commands/compare-fill.md workflow)
# without touching the host machine: a real headless LibreOffice for
# docx -> PDF conversion, pdfplumber/pypdfium2 for PDF page -> PNG
# rasterization ("open the PDF with whatever and screenshot it"), a
# vision-capable LLM reached through docgen/extract/llm_clients.py
# (Anthropic or an OpenAI-compatible endpoint, chosen at `docker run`
# time via env vars -- see docker/README.md), and Coddy Agent (a single
# static binary, see the ARG CODDY_VERSION block below) to run the
# compare-fill *skill* itself as a real agentic loop against that same
# endpoint, not just the underlying docgen pipeline commands.
FROM python:3.12-slim

# libreoffice-writer: headless docx -> PDF (docgen/convert.py).
# fonts-liberation/fonts-dejavu-core: metric-compatible substitutes for
# Times New Roman/Arial/Courier New/Calibri etc, the same ones LibreOffice
# itself falls back to -- see .claude/commands/compare-fill.md's font
# notes for why these specific families matter for a faithful render.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libreoffice-writer \
        fonts-liberation \
        fonts-dejavu-core \
        fontconfig \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Coddy Agent (github.com/coddy-project/coddy-agent): a single static Go
# binary, model-agnostic headless coding agent, used to actually run the
# compare-fill *skill* as an agentic loop (look at side_by_side.png,
# diagnose, edit code, re-run) inside this sandbox -- not just the
# underlying docgen pipeline run_compare_fill.sh already exercises
# directly. Pinned version + sha256 verified against the release's own
# SHA256SUMS (checked by hand when this pin was set -- re-check
# https://github.com/coddy-project/coddy-agent/releases/tag/${CODDY_VERSION}
# if you bump it). A single binary + config.yaml here, no dashboard/
# gateway/supervision tree to boot on every run (tried Hermes Agent
# first; its s6-overlay + 58-skill-bundle cold start made a one-shot
# headless run impractical -- see git history for that abandoned path).
ARG CODDY_VERSION=1.1.38
ARG CODDY_SHA256=f7e428c52b97722c472500296ea222e66065d98dee9788a819daa9dc5c0f1891
RUN curl -fsSL -o /tmp/coddy.tar.gz \
        "https://github.com/coddy-project/coddy-agent/releases/download/${CODDY_VERSION}/coddy_${CODDY_VERSION}_linux_amd64.tar.gz" \
    && echo "${CODDY_SHA256}  /tmp/coddy.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/coddy.tar.gz -C /usr/local/bin coddy \
    && rm /tmp/coddy.tar.gz \
    && chmod +x /usr/local/bin/coddy

WORKDIR /app

COPY requirements.txt ./
# pytest/pdfminer.six: enough to run the test suite inside the sandbox
# too (tests/_pdf_contract_utils.py needs pdfminer). Deliberately NOT
# requirements-dev.txt's mammoth/playwright -- this sandbox's render path
# is LibreOffice + pdfplumber (--renderer libreoffice), not the
# mammoth+Chromium approximation, so there's no need for a second browser
# stack here.
RUN pip install --no-cache-dir -r requirements.txt pytest==8.* pdfminer.six

COPY docgen ./docgen
COPY config.yaml ./config.yaml
COPY tests ./tests
COPY docker/run_compare_fill.sh /usr/local/bin/run_compare_fill.sh
COPY docker/run_compare_fill_coddy.sh /usr/local/bin/run_compare_fill_coddy.sh
RUN chmod +x /usr/local/bin/run_compare_fill.sh /usr/local/bin/run_compare_fill_coddy.sh

# Coddy's own config (docker/coddy/config.yaml) -- provider/model wiring
# only; the ported compare-fill skill itself lives at
# .coddy/skills/compare-fill/SKILL.md in the repo root, NOT copied here,
# since docker-compose.yml already bind-mounts the whole repo at /app
# and Coddy discovers project-local skills at ${CWD}/.coddy/skills on its
# own (see run_compare_fill_coddy.sh's -cwd /app).
COPY docker/coddy/config.yaml /root/.coddy/config.yaml

ENV SOFFICE_PATH=/usr/bin/soffice \
    PYTHONUNBUFFERED=1

# No ENTRYPOINT: run any docgen module directly, e.g.
#   docker run ... python -m docgen.extract --input form.pdf --vision-backend llm_vision --output templates/form.yaml
#   docker run ... run_compare_fill.sh /data/form.pdf /out 42 ru_RU
#   docker run ... run_compare_fill_coddy.sh /data/form.pdf /out 42 ru_RU
CMD ["/bin/bash"]
