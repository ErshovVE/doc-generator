# `view_image` patch for Coddy Agent

**Why**: Coddy's built-in `read` tool reads files "as text" only (see its own
`docs/reference/tools.md`, and confirmed by reading the actual Go source --
`internal/tools/fs/read.go`, `internal/agent/react.go`). There is no built-in
way for the model to ever see an image; the `compare-fill` skill's core step
("look at `side_by_side.png`/`diff.png`") was silently a no-op under Coddy.

The multimodal transport itself already exists end-to-end
(`internal/llm/openai.go` serializes `llm.Message.ImageParts` into a real
OpenAI-compatible `image_url` content part) -- it's just only ever populated
from a user's own prompt attachment (`inline_files` in the HTTP/ACP surfaces),
never from a tool call mid-turn. This patch adds that missing path.

**What it does**: adds a `view_image` tool that base64-encodes an image file
and queues it via a new `Env.QueueImageParts` hook
(`session.State.AppendPendingImageParts`). Right after the tool result is
appended, `internal/agent/react.go`'s ReAct loop drains that queue and injects
a synthetic `role: "user"` message carrying the image(s) -- a tool RESULT
(`role: "tool"`) cannot legally carry image content per the OpenAI-compatible
chat completions schema, only `user`/`assistant` messages can, so the image
has to arrive as its own follow-up turn, not inside the tool's own response.

**Files touched** (see `view_image.patch` for the diff, `view_image.go` for
the new file dropped in as-is by `docker/Dockerfile`):

- `internal/tools/fs/view_image.go` (new) -- the tool itself
- `internal/tools/fs/register.go` -- registers it as a built-in
- `internal/tooling/env.go` -- adds the `QueueImageParts` hook field
- `internal/agent/react.go` -- wires the hook, drains the queue after each
  tool result, and adds `AppendPendingImageParts` to the `SessionState`
  interface
- `internal/agent/resume_permission.go` -- wires the same hook on the second
  `tools.Env` construction site (permission-resume path)
- `internal/session/state.go` -- `AppendPendingImageParts` (adds to whatever
  is already pending, instead of `SetPendingImageParts`'s overwrite, so
  several `view_image` calls in one turn -- e.g. `side_by_side.png` then
  `diff.png` -- are delivered together)

**Verified**: `go build -tags=cli ./...` and `go vet` clean against upstream
tag `1.1.38`; a real one-shot run (`coddy cli -p "Use the view_image tool on
side_by_side.png..."`) against a live Gemini endpoint actually received and
described the image's content -- not a guess from the filename.

**Maintenance note**: this is a source patch against a specific upstream tag
(`docker/Dockerfile`'s `CODDY_VERSION` build arg), not a config option --
bumping that version requires re-checking `git apply --check
docker/coddy/patches/view_image.patch` still applies cleanly, and reapplying
by hand (or re-deriving the patch against the new tag) if upstream has since
touched any of the same functions.
