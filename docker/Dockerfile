# Isolated sandbox for exercising docgen's own skills (extract -> fill ->
# build -> render, i.e. the .claude/commands/compare-fill.md workflow)
# without touching the host machine: a real headless LibreOffice for
# docx -> PDF conversion, pdfplumber/pypdfium2 for PDF page -> PNG
# rasterization ("open the PDF with whatever and screenshot it"), and a
# vision-capable LLM reached through docgen/extract/llm_clients.py
# (Anthropic or an OpenAI-compatible endpoint, chosen at `docker run`
# time via env vars -- see docker/README.md).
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
    && rm -rf /var/lib/apt/lists/*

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
RUN chmod +x /usr/local/bin/run_compare_fill.sh

ENV SOFFICE_PATH=/usr/bin/soffice \
    PYTHONUNBUFFERED=1

# No ENTRYPOINT: run any docgen module directly, e.g.
#   docker run ... python -m docgen.extract --input form.pdf --vision-backend llm_vision --output templates/form.yaml
#   docker run ... run_compare_fill.sh /data/form.pdf /out 42 ru_RU
CMD ["/bin/bash"]
