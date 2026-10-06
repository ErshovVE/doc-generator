# Isolated sandbox for testing docgen's extract/fill skills

Runs docgen's own python pipeline (`docgen.extract`, `docgen.fill`,
`docgen.samples.compare_to_source` -- the same steps
`.claude/commands/compare-fill.md` walks through) inside a container that
has nothing else in it: a real headless LibreOffice for docx -> PDF, and
pdfplumber/pypdfium2 to rasterize PDF pages to PNG ("open the PDF with
whatever and screenshot it"). No Claude Code.

It does include one headless coding-agent harness -- **Coddy Agent**
(github.com/coddy-project/coddy-agent, a single static Go binary, no
dashboard/gateway/supervision tree) -- with compare-fill ported as its
own skill (`.coddy/skills/compare-fill/SKILL.md`, project-local in the
repo root, discovered automatically), so the *actual agentic loop* the
Claude Code skill describes (look at `side_by_side.png`/`diff.png`,
diagnose, edit code, re-run) can run end-to-end against whatever model
`OPENAI_MODEL` configures -- not just the underlying docgen pipeline
command by itself. See "Run the compare-fill skill as an agent (Coddy)"
below, and its reliability caveat before expecting a free-tier model to
pull this off. (Hermes Agent was tried first and abandoned: its
s6-overlay supervision tree plus a 58-skill-bundle rebuild on every cold
start made a one-shot headless run impractical.)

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

# OR gpt4free (needs `pip install g4f`; no API key for its free providers)
LLM_PROVIDER=g4f
G4F_MODEL=gpt-4o             # must be vision-capable on the chosen provider
G4F_PROVIDER=PollinationsAI  # optional: unset = g4f picks/rotates a provider
G4F_BASE_URL=http://localhost:1337/v1   # optional: local `g4f api` server
```

The `g4f` adapter does not rely on native tool calling (most free g4f
providers ignore it): it puts the tool's JSON schema into the prompt and
parses the JSON reply. Requests go to whatever third-party site g4f
routes to, so don't use it for confidential documents.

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

## Run the compare-fill skill as an agent (Coddy)

This runs the actual iterating agent loop, not just the pipeline command:

```bash
docker compose run --rm agent run_compare_fill_coddy.sh /app/data/form.pdf
```

The agent treats docgen as a finished tool: it extracts the PDF into `out/.../template.yaml`
once, renders a filled document from it, compares (layout score, the `DIAGNOSIS` list,
per-page diff images) and then improves **only that YAML**, re-rendering with
`compare_to_source --template` after each edit. The `agent` service enforces this: it is the
`sandbox` service with the repo mounted read-only and only `out/` writable, so a code edit
fails at the filesystem. (Fixing docgen's own code from a comparison is the developer loop in
`.claude/commands/compare-fill.md`, run outside this sandbox.)

Extra positional args: `run_compare_fill_coddy.sh <pdf> [out-dir] [seed] [locale]`. Under the
hood this is `coddy cli -cwd /app -permission-mode bypass -p "/compare-fill <pdf> --out ... --seed ... --locale ..."` --
`-permission-mode bypass` skips the interactive tool-approval prompts (there's no terminal to
answer them in a headless `docker run`), and `/compare-fill` is resolved from
`.coddy/skills/compare-fill/SKILL.md` in the repo root (Coddy auto-discovers project-local
skills at `${CWD}/.coddy/skills`; unlike Hermes, no baking into the image was needed).

Coddy reads the same `OPENAI_API_KEY`/`OPENAI_BASE_URL`/`OPENAI_MODEL` env vars docgen's own
`llm_vision` backend uses (`docker/coddy/config.yaml`'s `${VAR}` substitution, one `providers`
entry named `custom` of `type: openai`) -- one set of credentials, no separate agent-vs-OCR
config to keep in sync. Verified live against Groq end-to-end (config validated with `coddy cli
--dry-run`, a real one-shot call reached Groq's real endpoint with correct auth) before this
was wired in -- currently only tested against an `openai`-type endpoint; switching `docgen`'s
own `LLM_PROVIDER` to `anthropic` does NOT currently retarget Coddy's config too (it would need
its own `type: anthropic` provider entry, not done here since nothing in this session exercised
it).

**`OPENAI_MODEL` must accept images.** The skill looks at the comparison renders by calling
Coddy's built-in `read` on `side_by_side_view.png`/`diff_view.png` (since Coddy 1.2.34 `read`
shows a PNG to the model as a picture). `docker/coddy/config.yaml` marks the model
`multimodal: true` for that; a text-only model (e.g. `openai/gpt-oss-120b`) would fail
every request that carries an image, so use a vision-capable one.

**Reliability caveat, read before running this on a real document**: driving an actual coding
agent (read code, judge a visual diff, edit Python, decide when to stop) is a much higher bar
than the single OCR-style vision call `--vision-backend llm_vision` makes. Sandbox-testing free
vision models against just that OCR call already turned up wildly inconsistent behavior between
providers and even between repeated calls to the *same* free model (see the project's own
findings) -- expect a free/cheap model to struggle with, or simply fail, the multi-step agentic
version of this task. A capable coding model (Claude, GPT-4o-class, or a strong open model like
`openai/gpt-oss-120b`) is far more likely to get anywhere.

**Silent no-op on edit tasks, from live testing**: with `gemini-3.1-flash-lite`, any custom
one-shot `-p` task that required actually editing a file (fixing a regex bug in
`docgen/extract/classify.py` + adding a test; adding `FieldSlot`s across a large template YAML)
came back with exit code 0, no file changed, and no final message at all -- twice, on two
different tasks. The same setup handled a trivial single-tool-call task (write one small file)
and the packaged `/compare-fill` skill's read-and-judge steps (1-4, 7 below) without issue, so
this isn't the edit tool being broken outright; it's specific to a longer edit-then-verify
tool-call chain, and specific to a prompt that doesn't spell out each step as explicitly as
`SKILL.md` does. `docker/coddy/config.yaml`'s `models[].max_tokens` was raised from 8192 as one
plausible (unconfirmed) fix, and `.coddy/skills/compare-fill/SKILL.md` steps 5-6 now require
naming the edit tool explicitly and always closing the turn with a summary -- but for anything
you actually need fixed rather than just judged, don't trust a "-lite"-class free model
unattended; use a stronger model or review the result yourself.

**Free-tier rate limits, from live testing**: a full `/compare-fill` turn makes several LLM
calls (read the skill file, run the pipeline, inspect `template.yaml`/`side_by_side.png`, ...),
which burns through a free tier fast. `docker/coddy/config.yaml`'s `agent.llm_min_interval_ms`/
`llm_retry_max`/`wait_for_limit_reset*` settings pace calls and retry through a transient
per-minute limit -- but Groq's free `on_demand` tier failed differently and unfixably: Coddy's
own baseline tool/system prompt alone (~13k tokens) already exceeds Groq's 7-8k
tokens-per-minute cap for every model tried, before the conversation even starts. Google AI
Studio's free Gemini tier worked, but hit a **per-day** request quota (20/day for a specific
model at the time) that no amount of backoff fixes -- switching `OPENAI_MODEL` to a lighter
model with quota left (e.g. `gemini-3.1-flash-lite` over `gemini-3.6-flash`) is what actually
got a full run through end to end without a single rate-limit error.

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
- Coddy's own provider config lives at `/root/.coddy/config.yaml` inside
  the image (baked in at build time from `docker/coddy/config.yaml`) --
  editing it requires `docker compose build` to take effect. Its skills
  live at `.coddy/skills/` in the repo root instead, which IS bind-mounted
  -- editing `.coddy/skills/compare-fill/SKILL.md` takes effect on the
  next `docker compose run`, same as `docgen` itself.

## OCR line balancer (`balancer` service)

`docker compose --profile balancer run --rm balancer --n-lines 20000 --parallel 4` runs
`python -m docgen.balance` in its own image stage (`target: balancer` in `docker/Dockerfile`): the sandbox plus
more free Cyrillic font families from Debian (DejaVu extra, FreeFont, Noto, IBM Plex -- from `contrib`, which the
stage enables -- CMU, Roboto, Open Sans) and `libgl1`/`libglib2.0-0` for opencv-python, which Augraphy needs for
page degradation (`balancer.degrade`). Extra font files from `./data/fonts` are mounted into
`/usr/local/share/fonts/docgen`. The sibling `ocr_markup` checkout is mounted read-only at `/ocr_markup`
(`OCR_MARKUP_PATH`); the balancer imports its `backend/pdf_extract.py` and, with degradation on,
`backend/degrade.py`. Output goes to `./out/balance` on the host. See `docs/BALANCER.md`.

Rebuild after a dependency change (e.g. `requirements.txt`): `docker compose --profile balancer build balancer`.
