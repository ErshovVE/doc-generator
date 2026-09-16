# Isolated sandbox for testing docgen's extract/fill skills

Runs docgen's own python pipeline (`docgen.extract`, `docgen.fill`,
`docgen.samples.compare_to_source` -- the same steps
`.claude/commands/compare-fill.md` walks through) inside a container that
has nothing else in it: a real headless LibreOffice for docx -> PDF, and
pdfplumber/pypdfium2 to rasterize PDF pages to PNG ("open the PDF with
whatever and screenshot it"). No Claude Code, no other skills.

The vision-capable LLM used by the `llm_vision` extraction backend
(`docgen/extract/llm_vision_backend.py`) is reached through
`docgen/extract/llm_clients.py`, which is provider-agnostic: point it at
Anthropic or at any OpenAI-compatible endpoint via env vars, url/key/model
included.

## Build

```bash
docker compose build
```

## Configure the LLM

Put your values in a `.env` file next to `docker-compose.yml` (or export
them in your shell before `docker compose run`):

```bash
# Anthropic (default provider)
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
ANTHROPIC_BASE_URL=https://api.anthropic.com   # optional: custom endpoint/proxy
ANTHROPIC_MODEL=claude-sonnet-5                 # optional override

# OR an OpenAI-compatible endpoint, e.g. Groq
LLM_PROVIDER=openai
OPENAI_API_KEY=gsk_...
OPENAI_BASE_URL=https://api.groq.com/openai/v1
OPENAI_MODEL=qwen/qwen3.6-27b
LLM_REASONING_EFFORT=none   # disable extended thinking on reasoning-capable models
```

`LLM_MODEL` also works as a provider-agnostic override (checked before
falling back to the per-provider default) if you don't want to set
`ANTHROPIC_MODEL`/`OPENAI_MODEL` separately.

`LLM_REASONING_EFFORT` is forwarded as-is to the request's
`reasoning_effort` field for reasoning-capable models that support one
(e.g. Groq's hosted qwen3/gpt-oss models) -- set it to `none` to turn
thinking off and get a plain, non-reasoning response. It's ignored by the
`anthropic` provider, which has no equivalent switch here.

The `openai` adapter targets chat-completions-style vision + tool-calling
models (gpt-4o, Groq-hosted qwen3/gpt-oss, and similar); a
`max_completion_tokens`-only reasoning-model endpoint (OpenAI's own o1/o3,
gpt-5-class) is not supported -- see `docgen/extract/llm_clients.py`'s
docstring.

## Run compare-fill against a real PDF

Create `./data/` next to `docker-compose.yml` and put the source PDF in
it (the directory is mounted read-only into the container), then:

```bash
docker compose run --rm sandbox run_compare_fill.sh /data/form.pdf
```

Outputs land in `./out_sandbox/` on the host: `template.yaml`,
`filled.docx`, `original.png`, `generated.png`, `side_by_side.png` --
open `side_by_side.png` to judge fidelity. `generated.png` is rendered by
converting `filled.docx` to PDF via LibreOffice and rasterizing it with
pdfplumber (`--renderer libreoffice`), the same rasterizer used for
`original.png`, so both sides of the comparison go through one renderer
family instead of two different ones.

Extra positional args: `run_compare_fill.sh <pdf> [out-dir] [seed]
[locale] [vision-backend]`. For a scanned/no-text-layer PDF, pass
`llm_vision` as the vision-backend to route that page through the
configured LLM:

```bash
docker compose run --rm sandbox run_compare_fill.sh /data/scan.pdf /out 42 ru_RU llm_vision
```

## Run other docgen commands directly

The image has no fixed entrypoint, so any module works:

```bash
docker compose run --rm sandbox python -m docgen.extract \
    --input /data/form.pdf --vision-backend llm_vision --output /out/form.yaml

docker compose run --rm sandbox python -m docgen.fill \
    --template /out/form.yaml --seed 1 --locale ru_RU --output /out/filled.docx

docker compose run --rm sandbox python -m pytest -q
```

## Notes

- `SOFFICE_PATH` is preset to `/usr/bin/soffice` in the image; override it
  with `-e SOFFICE_PATH=...` if you swap the LibreOffice package.
- The image intentionally does not include mammoth/playwright (the
  Chromium-based preview renderer) -- the sandbox's render path is
  LibreOffice + pdfplumber only, per `docgen/samples/render_via_libreoffice.py`.
- `ANTHROPIC_API_KEY`/`OPENAI_API_KEY` are read from the environment only
  -- nothing is baked into the image, and nothing is logged.
