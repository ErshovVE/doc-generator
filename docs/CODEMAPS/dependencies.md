<!-- Generated: 2026-09-29 | Source: requirements*.txt, docker/, llm_clients.py | Token estimate: ~450 -->
# Dependencies

## Python (requirements.txt)
python-docx (build .docx) · pdfplumber (words/rects/tables, rasterize) · pypdfium2 (render pages)
Pillow (PNG, diff, view images) · PyYAML (templates, config) · Faker + mimesis (field values)
requests + beautifulsoup4 + lxml (wikipedia source) · anthropic + openai (llm_vision, judge)

Dev (requirements-dev.txt): pytest, pdfminer.six; optional mammoth + playwright (HTML preview).
Optional runtime: `g4f` (LLM_PROVIDER=g4f).

## External tools
- LibreOffice `soffice` (convert.find_soffice / SOFFICE_PATH): docx→pdf for render + metric.
- Fonts in image: Liberation, DejaVu, Carlito, PT (paratype) — metric-compatible substitutes.
- Coddy Agent 1.2.37 (Go binary, built in Dockerfile): runs `/compare-fill` skill headless,
  config docker/coddy/config.yaml (provider `custom` type openai, multimodal, pacing/retry).

## External services (all opt-in, billed or third-party)
- Anthropic API / any OpenAI-compatible API (Groq, Google AI Studio, …) / gpt4free
  via extract/llm_clients.py: `--vision-backend llm_vision`, `--judge`, Coddy agent.
- Wikipedia REST/HTML (content/wikipedia.py) for `docgen.generate --source wikipedia`.
