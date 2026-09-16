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
OPENAI_MODEL=qwen/qwen3.8-27b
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

## Shared folder -- no copying files in or out

`docker-compose.yml` mounts the whole repo at `/app` inside the
container (read-write), the same path the image itself is built from.
That means `./data`, `./templates`, `./out` are the exact same
directories inside and outside the container -- a command run via
`docker compose run` reads/writes them like any local `python -m
docgen...` command would, and the result is already sitting in the
matching host folder the moment the container exits. No `docker cp`, no
separate `out_sandbox/` to dig a file back out of.

## Run compare-fill against a real PDF

Put the source PDF under `./data/` (create it if it doesn't exist), then:

```bash
docker compose run --rm sandbox run_compare_fill.sh /app/data/form.pdf
```

Outputs land in `./out/compare/` on the host: `template.yaml`,
`filled.docx`, `original.png`, `generated.png`, `side_by_side.png`, and
`diff.png` -- open `side_by_side.png` to judge fidelity, or `diff.png`
(a local, no-network pixel-difference heatmap, red = differs) to spot a
subtle gap easy to miss eyeballing the side-by-side alone.
`generated.png` is rendered by converting `filled.docx` to PDF via
LibreOffice and rasterizing it with pdfplumber (`--renderer
libreoffice`), the same rasterizer used for `original.png`, so both
sides of the comparison go through one renderer family instead of two
different ones.

Add `--judge` (edit `run_compare_fill.sh`'s exec line, or call
`docgen.samples.compare_to_source` directly with it -- see below) to
also send original/generated/diff to the configured LLM for a written
fidelity verdict in `judge_verdict.txt`. This makes a real, billed API
call, so it's opt-in and never runs unless you pass it.

Extra positional args: `run_compare_fill.sh <pdf> [out-dir] [seed]
[locale] [vision-backend]`. For a scanned/no-text-layer PDF, pass
`llm_vision` as the vision-backend to route that page through the
configured LLM:

```bash
docker compose run --rm sandbox run_compare_fill.sh /app/data/scan.pdf /app/out/scan_compare 42 ru_RU llm_vision
```

## Run other docgen commands directly

The image has no fixed entrypoint, so any module works, and every path
below (`/app/data/...`, `/app/templates/...`, `/app/out/...`) is a path
you can also open directly on the host at `./data/...`, `./templates/...`,
`./out/...`:

```bash
docker compose run --rm sandbox python -m docgen.extract \
    --input /app/data/form.pdf --vision-backend llm_vision --output /app/templates/form.yaml

docker compose run --rm sandbox python -m docgen.fill \
    --template /app/templates/form.yaml --seed 1 --locale ru_RU --out /app/out/form_demo

docker compose run --rm sandbox python -m docgen.samples.compare_to_source \
    --pdf /app/data/form.pdf --out /app/out/compare --renderer libreoffice --judge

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
- Since `/app` is a live bind mount of the repo, `docgen` code edits on
  the host take effect on the next `docker compose run` without rebuilding
  the image -- only `docker compose build` is needed again when
  `requirements.txt` or the Dockerfile itself changes.
