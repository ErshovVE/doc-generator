# `view_image` patch for Coddy Agent

**Why**: Coddy's built-in `read` tool reads files as text only (see its own
`docs/reference/tools.md`, and the Go source -- `internal/tools/fs/read.go`,
`internal/agent/react.go`). Since 1.2 it refuses a binary file (image, PDF,
archive) with its type and size instead of returning its bytes, but there is
still no built-in way for the model to see an image; without this patch the
`compare-fill` skill's core step ("look at `side_by_side.png`/`diff.png`")
is a no-op under Coddy. Checked again against 1.2.19: images still reach
the model only from a user's own prompt attachment, and MCP tool results
drop image content too.

The multimodal transport itself already exists end-to-end
(`internal/llm/openai.go` serializes `llm.Message.ImageParts` into a real
OpenAI-compatible `image_url` content part) -- it's just only ever populated
from a user's own prompt attachment (`inline_files` in the HTTP/ACP surfaces),
never from a tool call mid-turn. This patch adds that missing path.

**What it does**: adds a `view_image` tool that base64-encodes an image file
and queues it via a new `Env.QueueImageParts` hook
(`session.State.AppendPendingImageParts`). Once every tool call of the
current batch has its result, `internal/agent/react.go`'s ReAct loop drains
that queue (`deliverQueuedImages`) and injects a synthetic `role: "user"`
message carrying the image(s). Two schema rules force that shape: a tool
RESULT (`role: "tool"`) cannot carry image content in the OpenAI-compatible
chat completions schema, only `user`/`assistant` messages can; and the tool
results of one batch must directly follow the assistant message that
requested them, so the image message goes after the whole batch, not after
each tool result (the 1.1.38 version of this patch did the latter, which
breaks on strict endpoints when the model calls `view_image` in parallel).

**Files touched** (see `view_image.patch` for the diff, `view_image.go` for
the new file dropped in as-is by `docker/Dockerfile`):

- `internal/tools/fs/view_image.go` (new) -- the tool itself
- `internal/tools/fs/register.go` -- registers it as a built-in
- `internal/tooling/env.go` -- adds the `QueueImageParts` hook field
- `internal/agent/react.go` -- wires the hook, adds `deliverQueuedImages`
  (drains the queue after each tool batch), and adds
  `AppendPendingImageParts` to the `SessionState` interface
- `internal/agent/resume_permission.go` -- wires the same hook on the second
  `tools.Env` construction site (permission-resume path) and delivers what
  the approved call queued before the loop continues
- `internal/session/state.go` -- `AppendPendingImageParts` (adds to whatever
  is already pending, instead of `SetPendingImageParts`'s overwrite, so
  several `view_image` calls in one turn -- e.g. `side_by_side.png` then
  `diff.png` -- are delivered together)

**Verified** against upstream tag `1.2.19` (ported from `1.1.38`):
`go build -tags=cli ./...` and `go vet` clean; `go test` for
`internal/{agent,session,tooling,tools/fs}` passes except
`TestBackgroundWakeFeature`'s git-submodule scenario, which fails the same
way on unpatched 1.2.19 (it needs network access to GitHub). End to end: the
patched `coddy cli -p` against a local stub OpenAI endpoint that answers
with two parallel `view_image` calls sends the next request as
`assistant(tool_calls) -> tool -> tool -> user(text + 2 image_url parts)`.
The earlier 1.1.38 build was also checked live against Gemini, which
described the image's actual content.

**Maintenance note**: this is a source patch against a specific upstream tag
(`docker/Dockerfile`'s `CODDY_VERSION` build arg), not a config option --
bumping that version requires re-checking `git apply --check
docker/coddy/patches/view_image.patch` still applies cleanly, and reapplying
by hand (or re-deriving the patch against the new tag) if upstream has since
touched any of the same functions.
