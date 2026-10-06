# Coddy Agent (github.com/coddy-project/coddy-agent), built from an
# upstream release tag. Since 1.2.34 its own `read` tool shows a PNG/JPEG/
# GIF/WebP file to a model marked `multimodal: true` (docker/coddy/
# config.yaml) as a real picture -- which is what the compare-fill skill's
# core "look at the render" step (read the *_view.png files) relies on.
# Before that we carried a local `view_image` source patch here; it was
# upstreamed (coddy-project/coddy-agent#397) and folded into `read`.
FROM golang:1.25-bookworm AS coddy-builder
ARG CODDY_VERSION=1.2.37
RUN git clone --depth 1 --branch ${CODDY_VERSION} \
        https://github.com/coddy-project/coddy-agent.git /src
WORKDIR /src
# -tags=cli: the interactive/one-shot console mode this sandbox actually
# uses (`coddy cli -p ...`). Omitting http/ui/scheduler/memory/gateway/swarm
# skips an npm build step (the "ui" tag) and several subsystems this
# sandbox never starts -- a slimmer, faster build, not a capability cut for
# anything run_compare_fill_coddy.sh relies on.
RUN go build -tags=cli \
        -ldflags "-X github.com/EvilFreelancer/coddy-agent/internal/version.Version=${CODDY_VERSION}" \
        -o /out/coddy ./cmd/coddy/

# Isolated sandbox for exercising docgen's own skills (extract -> fill ->
# build -> render, i.e. the .claude/commands/compare-fill.md workflow)
# without touching the host machine: a real headless LibreOffice for
# docx -> PDF conversion, pdfplumber/pypdfium2 for PDF page -> PNG
# rasterization ("open the PDF with whatever and screenshot it"), a
# vision-capable LLM reached through docgen/extract/llm_clients.py
# (Anthropic or an OpenAI-compatible endpoint, chosen at `docker run`
# time via env vars -- see docker/README.md), and the Coddy Agent
# above to run the compare-fill *skill* itself as a real agentic loop
# against that same endpoint, not just the underlying docgen pipeline
# commands.
FROM python:3.12-slim AS sandbox

# libreoffice-writer: headless docx -> PDF (docgen/convert.py).
# fonts-liberation/fonts-dejavu-core: metric-compatible substitutes for
# Times New Roman/Arial/Courier New/Calibri etc, the same ones LibreOffice
# itself falls back to -- see .claude/commands/compare-fill.md's font
# notes for why these specific families matter for a faithful render.
# fonts-crosextra-carlito: Carlito, the metric-compatible Calibri
# substitute (Liberation has none for Calibri).
# fonts-paratype: PT Sans/Serif/Mono -- common in Russian documents, and
# kept under their own name by pdf_layout.py's font mapping (no Word core
# font is metric-compatible with them). DejaVu comes from fonts-dejavu-core.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libreoffice-writer \
        fonts-liberation \
        fonts-dejavu-core \
        fonts-crosextra-carlito \
        fonts-paratype \
        fontconfig \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=coddy-builder /out/coddy /usr/local/bin/coddy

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

# Dataset balancer (docgen.balance): the sandbox plus more free (OFL/GPL/
# Apache) Cyrillic font families with real regular/italic/bold/bold-italic
# faces, so the OCR line dataset is not limited to five fonts. Kept out of the
# sandbox so compare-fill renders and their layout baselines do not shift.
# Extra font files (data/fonts, licenses in data/fonts/licenses) are mounted by docker-compose.
FROM sandbox AS balancer
# fonts-ibm-plex is in contrib on Debian trixie (the python:3.12-slim base enables only main).
# libgl1/libglib2.0-0: opencv-python, which augraphy (balancer.degrade) depends on.
RUN sed -i 's/^Components: main$/Components: main contrib/' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
        fonts-dejavu-extra \
        fonts-freefont-ttf \
        fonts-noto-core \
        fonts-ibm-plex \
        fonts-cmu \
        fonts-roboto-unhinted \
        fonts-open-sans \
        libgl1 \
        libglib2.0-0 \
    && fc-cache -f \
    && rm -rf /var/lib/apt/lists/*
