<!-- Generated: 2026-10-06 | Source: requirements*.txt, docker/, llm_clients.py, balance/extract.py | Token estimate: ~650 -->
# Dependencies

## Python (requirements.txt)
python-docx (build .docx) · pdfplumber (words/rects/tables, rasterize) · pypdfium2 (render pages)
Pillow (PNG, diff, view images, balance: lossless WebP crops) · numpy (balance: IPF, planning) · PyYAML (templates, config) · Faker + mimesis (field values)
requests + beautifulsoup4 + lxml (wikipedia source) · anthropic + openai (llm_vision, judge)
augraphy (MIT; numba, opencv-python, scikit-image) -- only for balancer.degrade, called through ocr_markup

Dev (requirements-dev.txt): pytest, pdfminer.six; optional mammoth + playwright (HTML preview).
Optional runtime: `g4f` (LLM_PROVIDER=g4f).

## External tools
- LibreOffice `soffice` (convert.find_soffice / SOFFICE_PATH): docx→pdf for render + metric.
- Fonts in image: Liberation, DejaVu, Carlito, PT (paratype) — metric-compatible substitutes.
- Coddy Agent 1.2.37 (Go binary, built in Dockerfile): runs `/compare-fill` skill headless,
  config docker/coddy/config.yaml (provider `custom` type openai, multimodal, pacing/retry).

- `ocr_markup` repo (github.com/ErshovVE/ocr_markup, OCR_MARKUP_PATH / `balancer.ocr_markup_path`): balance imports
  `backend/pdf_extract.py` (`render_page`, `extract_page_text_lines` with font/size/bold/italic), `backend/labels.py`
  (label normalization) and `backend/degrade.py` (page degradation layer, optional) via sys.path.
- Stdlib in balance: `multiprocessing` spawn pool (`--parallel N`, page-level PDF parsing), `concurrent.futures`
  threads (WebP encode, effort 20), `hashlib`/`json` (snapshot.json).

## External services (all opt-in, billed or third-party)
- Anthropic API / any OpenAI-compatible API (Groq, Google AI Studio, …) / gpt4free
  via extract/llm_clients.py: `--vision-backend llm_vision`, `--judge`, Coddy agent.
- Wikipedia REST/HTML (content/wikipedia.py) for `docgen.generate --source wikipedia`.
