# pygira.gpa_mcp — MCP server design

## Goal

Let an AI agent open a GPA (Gira Project Assistant) `.gpa` project — from a local file or a
read-only export from a live Gira X1 — inspect it, add or remove functions and rooms, run
GPA's own validation, and save the result, all through MCP tool calls instead of hand-written
scripts. This wraps `pygira.gpa` (reader, generator, checker, device export), already built
and tested against real GPA 6.1.2 imports; see the module docstrings there for the GPA file
format findings this server relies on.

## Session model

One MCP tool call is stateless. Editing a `GpaProject` needs several calls against the same
object (and, for `gpa_add_room`, a re-open between dependent calls to pick up a just-created
parent — the same gotcha `add_room`'s own docstring documents). `sessions.py` holds one
`GpaProject` per `session_id`, created by `gpa_open_file` or `gpa_export_from_x1`, and every
editing tool re-opens the project (`GpaProject(project.to_bytes())`) after its edit before
returning, so IDs returned from one call are valid in the next without the caller having to
know about the reparse.

Sessions are in-memory only: they do not survive a server restart. A long AI task spanning
server restarts should `gpa_save_file` to a path it can `gpa_open_file` again later.

## Tool surface

- `gpa_open_file(path)` / `gpa_export_from_x1(host, username, password_env_var)` — open a
  project, return `session_id` + `GpaProject.summary()`.
- `gpa_summary` / `gpa_list_rooms` / `gpa_list_functions` — read-only inspection.
- `gpa_check` — runs `check_project()`, the same rule set GPA's own "Prüfung" toolbar button
  triggers (confirmed by reading GPA's decompiled `ValidationStepFactory` /
  `ProjectIntegrityStepFactory`, see `pygira gpa check`'s own module docstring).
- `gpa_add_room(parent_id, name, subtype, icon_id)` / `gpa_add_function(channel_type_urn,
  name, room_id, trade_id, bindings)` / `gpa_remove_function(channelview_id)` — the editing
  tools, thin wrappers over `generate.add_room` / `add_function` / `remove_function`.
- `gpa_save_file(path)` — write the current in-memory project to a path. Never the source
  path implicitly; the caller always states where to write.
- `gpa_preview_upload(host, allow_different_source)` / `gpa_upload_to_x1(host, username,
  password_env_var, confirmation_token, app_data_reset)` — the upload gate; see below.
- `gpa_close_session` — drop a session without saving.

`channel_type_urn` for `gpa_add_function` must be a key of `pygira.gpa.templates.TEMPLATES`
(`Switch`, `BlindWithPos`, `KNX.HeatingCoolingSwitchable`, `KNX.Dimmer`, `Temperature` at the
time of writing); an unknown URN raises `InvalidInputError` listing the known ones.

## Security boundaries

- **No tool takes a password as a value.** `gpa_export_from_x1` takes `password_env_var`, the
  *name* of an environment variable the server process already has; it never accepts or logs
  the secret itself. This matches the project's existing rule that credentials go in `.env`,
  never typed or passed around by an agent.
- **Uploading to a real device is a two-call gate, X1 only.** `gpa_preview_upload` is
  read-only: it runs `check_project` (refusing on any error-level finding), diffs the
  session's function names against the project it was opened/exported from
  (`Session.source_snapshot`), and refuses a `host` that does not match
  `Session.source_host` unless the caller explicitly passes `allow_different_source=true`.
  It returns a `confirmation_token` binding together the session id, target host, and the
  exact diff counts at that moment. `gpa_upload_to_x1` requires that exact token back; any
  edit made after the preview changes the diff and therefore the expected token, so a stale
  preview is refused rather than silently applied to a project the caller never actually
  reviewed. This mirrors the project's standing rule: no device programming without an
  explicit per-device "yes" — the token *is* that yes, scoped to one specific diff.
  `import_project` (`device.py`) itself still has no confirmation logic of its own; the gate
  lives entirely in these two tools.
- **Every edit is additive, or an explicit removal of an id the caller named.** No tool
  rewrites or deletes anything the caller did not ask for by id. `gpa_save_file` only ever
  writes to the path given in that call.

See `docs/gpa-mcp-usage.md` for worked examples of good usage, the common mistakes the server
is built to catch, and what a rejected preview/upload looks like and why.

## What is deliberately not built yet

- Upload for G1 or TKS-IP (neither carries a GPA project the same way the X1 does; X1-only
  for now).
- Multi-user/concurrent-session isolation beyond a plain dict keyed by `session_id` — fine for
  a single local agent session, not hardened for a multi-tenant deployment.
- Persistence of sessions across a server restart.
