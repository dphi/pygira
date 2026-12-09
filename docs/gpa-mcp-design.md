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
- `gpa_add_room(parent_id, name, subtype, icon_id)` / `gpa_update_room` / `gpa_remove_room` /
  `gpa_add_function(channel_type_urn, name, room_id, trade_id, bindings)` /
  `gpa_update_function` / `gpa_remove_function(channelview_id)` / `gpa_room_functions` — full
  CRUD on rooms and functions, thin wrappers over the matching `generate.py` functions.
- `gpa_build_logic_sheet(device_id, name, nodes, connections, auto_layout)` — build a whole
  logic sheet (page + nodes + wires) in one call, nodes keyed by a caller-chosen name
  resolved to real ids internally; the one-call alternative to the six tools below.
- `gpa_add_logic_page` / `gpa_list_logic_pages` / `gpa_list_logic_node_types` /
  `gpa_add_logic_node` / `gpa_set_logic_node_param` / `gpa_bind_logic_node_datapoint` /
  `gpa_connect_logic_nodes` / `gpa_remove_logic_node` / `gpa_list_logic_nodes` — the
  step-by-step logic-sheet tools `gpa_build_logic_sheet` is built from. See "Logic sheets
  and the converter problem" below — an `ANY`-typed port (every `DatapointEvent`/
  `DatapointAction`) needs a tagged `AnyToAny` converter node, not a direct wire, before it
  can feed a strictly-typed input; this is the single hardest-to-get-right part of this
  tool surface.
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

## Logic sheets and the converter problem

A logic node's port carries a static type from `pygira.gpa.catalog` (e.g. `BINARY`, `DATE`,
`DATAPOINT`) — except `DatapointEvent`/`DatapointAction`, whose `Output`/`Input` port is
`ANY`, since the real datapoint type is only known once a group address is bound. GPA's own
`LogicEditorValidator.CheckConnectionTypes` (decompiled, see `docs/gpa-source-analysis.md`)
rejects a direct wire from an `ANY` output into a strictly-typed input (e.g.
`DateTimeConverter.Input`, type `DATE`) — this is a real GPA rule `check_project` now copies
faithfully, not a bug to route around.

The fix GPA itself uses is a converter node (`LogicModule.Nodes.AnyToAny`, "Typ-Konverter" in
the UI, `is_converter=true` in the catalog) placed between the two — but **not wired** via a
normal `LogicConnection`. GPA resolves a converter's real input by two fields on the
converter's own XML, `PreviousNode`/`PortName`, naming the source node+port it converts;
`LogicEditorValidator.TraverseConverters` walks this chain to resolve the type, and the
connection in `page.connections` still runs directly from the true source to the true
destination — the converter is never an extra hop in the wire graph.

`generate.set_converter_source(project, converter_node_id, source_node_id, source_port,
resolved_type=...)` sets exactly these two fields, plus (optionally) bakes `resolved_type`
(e.g. `"BINARY"`) into the converter's own `EffectivePortType`/`MinimalPortType`. That last
part stands in for something this project has no equivalent of: real GPA runs live,
bidirectional type inference across the whole graph on every edit
(`TypeInferenceHelper.CalculateEffectivePortType`, decompiled) and bakes the *resolved*
concrete type into each port it touches — a converter's ports are never left as the
catalog's literal `ANY` once GPA has resolved them against their real neighbours. Passing
`resolved_type` by hand is how this project gets the same saved-XML shape without that
inference pass.

`check_project` knows about this: `_traverse_converters` (in `check.py`) copies
`TraverseConverters`, and a converter node's own ports are exempt from the usual
port-unconnected/port-null checks (`node.IsConverter` returns immediately in GPA's own
`ValidatePortsInternal`) — a converter's `Input`/`Output` are *supposed* to look unwired;
they are resolved via the two tagging fields, never via a wire.

**Status: built but unverified against real GPA.** No real GPA export with a converter
node existed to check the XML shape against when this was built (2026-12-08); it was
derived entirely from the decompiled validator source, then confirmed only by `check_project`
agreeing with itself and by a successful real-device upload (`w16oben-x1`,
`firmware/W16 Oben - Jalousien Automatik.gpa`, 2026-12-09) — the device accepted the project,
which is strong evidence the shape is right, but the GPA desktop UI has not been opened on
this file to visually confirm the converter nodes render and behave as expected.

## A real-device lesson: the catalog's `default` values are not trustworthy

`pygira.gpa.catalog`'s `PortSpec.default` comes from a regex scrape of decompiled C#
source (`scripts/gpa_extract_nodes.py`) and, for a real but meaningful fraction of enum-
and complex-typed ports, the regex captured an **unresolved source expression** instead of
the actual runtime value — e.g. `"YesNoEnum.AllowedValues"` (a helper's *allowed values
list*, not its default), `"DeactivateOption.AllowedDeactivationActionOptions"`,
`"string.Empty"`, `"TimeSpan.FromMinutes(120.0)"`, `"MultiBase.DefaultIconNumber"`. A real
upload that relied on one of these (`OnOffDelay.HasRestart` defaulting to this broken
string instead of a resolved value) crashed GPA's own logic editor with a
`NullReferenceException` on open — confirmed from the device's own GPA client log,
2026-12-09. `check_project` has no enum-allowed-values validation at all right now, so it
did not catch this either.

**Always pass an explicit value for `HasRestart`/`HasReinitialize`/`DeactivateAction`/
`ActivateAction`/any enum-typed parameter a node actually uses** — never rely on the
catalog's `default` for these. The confirmed real allowed values found so far:
`YesNoEnum`: `"Yes"`/`"No"` (`NodeHelperExtensions.cs`); `NumericCompare.Operator`:
`"=="`, `"<"`, `"<="`, `">"`, `">="` (`NumericCompare.cs` -- not `"GreaterEqual"` or any
other spelled-out name, confirmed as a second real upload failure, 2026-12-09).

**`HasRestart`/`HasReinitialize` must be `"Yes"` whenever the matching `Restart`/
`Reinitialize` port is wired to anything.** `"Yes"` is what actually creates that port at
all (`CreateRestartAndReinitializeInputs` in the decompiled source sets
`self.Restart = ... IsNewValue.Equals("Yes") ? CreateValueObject(...) : null`); wiring
`Restart` while leaving `HasRestart` at an unresolved/wrong value leaves the port null on
the device side even though the local XML round-trips fine through `check_project`.

## A real-device lesson: a logic node needs a real FileContainerId

A `LogicNode`'s `FileContainerId` names the node package's filecontainer entity -- not the
package's own GUID (`NodeSpec.package_id` is a different value entirely). `add_logic_node`
originally always wrote this empty. The project loaded fine (a `.gpa` with an empty
`FileContainerId` round-trips and passes `check_project`), but the real device could not
open its own logic editor afterwards at all: `"Unable to find NodeMetaData"` at project
load, then a `NullReferenceException` in `LogicNodeViewModelFactory.Create` every time the
sheet was opened -- confirmed from the device's own GPA client log, 2026-12-10.

`generate._FILE_CONTAINER_IDS` now maps every catalog node type to its real id, confirmed
stable across two independently-exported `.gpa` files of the same GPA/device version (same
id for the same node type in both). `add_logic_node` raises a clear error for a type not in
this table rather than silently writing empty again. Still unverified: no proof this id is
stable across a *different* GPA/device version than 6.1.2.1729, since only one has been
checked.

## A real-device lesson: rebuild from a fresh export, every time

`import_project` failed once with HTTP 500 ("Access to the path ... is denied") on a
pre-existing, untouched `devicetiles` entity — traced to the uploaded project's own id
(`Project.EntityId`, inherited from whatever `.gpa` file the sheet was built on top of) not
matching the id the live X1 currently has for its running configuration. Every path in a
`.gpa` file is rooted under `projects/$<project-id>/...`; uploading one built from a stale
export fails this way even though every entity *inside* the sheet you added is perfectly
valid on its own.

**Always `gpa_export_from_x1` right before building anything intended for upload**, not an
old local file, even one that was itself exported from the same device at some earlier
point — rebuild on the freshest possible export, upload, done. `gpa_preview_upload`'s own
`allow_different_source` check catches a *different* host, but it has no way to detect a
*stale* export of the *same* host; that gap is closed only by this habit, not by a tool.

## What is deliberately not built yet

- Upload for G1 or TKS-IP (neither carries a GPA project the same way the X1 does; X1-only
  for now).
- Multi-user/concurrent-session isolation beyond a plain dict keyed by `session_id` — fine for
  a single local agent session, not hardened for a multi-tenant deployment.
- Persistence of sessions across a server restart.
- An MCP tool for `generate.add_knx_datapoint` — call it directly from `pygira.gpa` inside
  the same process the MCP server runs in (see `docs/gpa-mcp-usage.md`'s "Binding a group
  address that has no function yet"); no `gpa_add_knx_datapoint` tool exists yet.
