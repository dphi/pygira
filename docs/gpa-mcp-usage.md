# pygira-gpa-mcp — usage guide

What a *good* session with this server looks like: concrete tool calls, in order, with the
shape of what each one returns, and the mistakes the server catches on purpose. Read
`docs/gpa-mcp-design.md` first for the session model and security boundaries; this document
is the "how to actually use it well" companion.

## Starting the server

```bash
pygira-gpa-mcp            # runs over stdio, the default MCP transport for a local tool
```

Point an MCP client at this command. No flags, no config file: every parameter (file paths,
host, credentials-by-reference) is passed per tool call.

## The three ways a session can end

1. `gpa_save_file` — write to a new local path. The original source file is never touched.
2. `gpa_preview_upload` → `gpa_upload_to_x1` — program the real X1 the project came from.
3. `gpa_close_session` — discard everything, no write anywhere.

A session that is neither saved nor uploaded before the server process exits is simply
gone — there is no autosave and no "did you mean to discard this?" prompt, because there is
no persistence layer to prompt from. Decide which of the three endings you want before you
start editing.

## Good pattern 1: add a light to an existing room, save as a new file

```jsonc
// 1. Open the project
gpa_open_file(path="/Users/pd/gpa/W16 Oben.gpa")
// -> {"session_id": "3fa8…", "summary": {"name": "W16 Oben", "entities": 842, ...}}

// 2. Find the room id -- do not guess it from a name string
gpa_list_rooms(session_id="3fa8…")
// -> [{"id": "abd9be1c-...", "name": "Wohnzimmer", "subtype": "Room", "parent_path": "..."},
//     {"id": "9ce7efd9-...", "name": "Küche", "subtype": "Room", "parent_path": "..."}, ...]

// 3. Trades are typedelements too, found the same way -- "Licht", "Beschattung",
//    "Temperatur", "Schalten" are the common ones in a real project
gpa_list_rooms(session_id="3fa8…")   # trades live under a different parent; same tool,
                                       # filter client-side on name if you only know "Licht"

// 4. Add the function
gpa_add_function(
  session_id="3fa8…",
  channel_type_urn="de.gira.schema.channels.Switch",
  name="Küche Arbeitslicht",
  room_id="9ce7efd9-...",       # Küche, from step 2
  trade_id="<Licht trade id>",
  bindings=[
    {"slot_name": "OnOff", "read_write_ga": "1/1/1", "dpt_knx": "1.001 DPT_Switch"}
  ]
)
// -> {"channelview_id": "f1a2…"}

// 5. Always check before saving -- this mirrors GPA's own "Prüfung" button
gpa_check(session_id="3fa8…")
// -> {"count": 0, "findings": []}    # clean; a non-empty "findings" lists each problem
//                                      with its GPA source class and exact message

// 6. Save to a NEW file, never over the source
gpa_save_file(session_id="3fa8…", path="/Users/pd/gpa/W16 Oben - mit Arbeitslicht.gpa")
// -> {"path": "...", "size": 14230112}
```

Group addresses are given as the human `"main/middle/sub"` string, e.g. `"1/1/1"` — never
compute the bit-packed integer by hand. (`gpa_add_function` still accepts a raw int for an
existing caller that already has one; every new caller should pass the string.)

## Good pattern 2: a switch whose status comes back on a different address

Many real KNX switches write a command to one group address but a device echoes the actual
state on a *separate* one. Binding both the same GA as "status" when the device doesn't
actually send there would leave GPA's "Initialwert: Vom KNX Bus lesen" requesting a value
nothing answers. Get this from the KNX project (xknx-editor, ETS, whatever produced the GA
list) **before** calling `gpa_add_function`, not after:

```jsonc
gpa_add_function(
  session_id="3fa8…",
  channel_type_urn="de.gira.schema.channels.Switch",
  name="Wohnen Esstisch",
  room_id="abd9be1c-...",
  trade_id="<Licht trade id>",
  bindings=[
    {
      "slot_name": "OnOff",
      "read_write_ga": "1/1/0",    // the switch command
      "status_ga": "1/4/0",        // a REAL status GA some device echoes on
      "dpt_knx": "1.001 DPT_Switch"
    }
  ]
)
```

Only pass `status_ga` when you have confirmed (from the KNX project itself) that some device
com-object actually sends on it with its own `read` flag set. A status GA that exists only as
a name with no real sender produces a GPA datapoint that waits forever for a reply that never
comes — silent until someone notices the UI never updates.

## Good pattern 3: a write-only command slot (e.g. a blind's step/stop)

A shutter's "Step-Up-Down" slot is a pure command: GPA writes to it, nothing reads it back.
Mark it `write_only`, not just "no status_ga":

```jsonc
gpa_add_function(
  session_id="3fa8…",
  channel_type_urn="de.gira.schema.channels.BlindWithPos",
  name="Küche Fenster 1",
  room_id="9ce7efd9-...",
  trade_id="<Beschattung trade id>",
  bindings=[
    {"slot_name": "Up-Down", "read_write_ga": "2/1/0", "dpt_knx": "1.008 DPT_UpDown"},
    {"slot_name": "Step-Up-Down", "read_write_ga": "2/2/0", "dpt_knx": "1.007 DPT_Step",
     "write_only": true}
    // Position and Movement left out entirely -- see "when to leave a slot unbound" below
  ]
)
```

`BLIND_WITH_POS` has five slots (`Step-Up-Down`, `Up-Down`, `Movement`, `Position`,
`Slat-Position`); binding any subset is fine and matches GPA's own behaviour for a channel
with `AssignmentType="Datapoint"`. The channel type URNs this server knows, from
`pygira.gpa.templates.TEMPLATES`:

| `channel_type_urn` | Slots |
|---|---|
| `de.gira.schema.channels.Switch` | `OnOff` |
| `de.gira.schema.channels.BlindWithPos` | `Step-Up-Down`, `Up-Down`, `Movement`, `Position`, `Slat-Position` |
| `de.gira.schema.channels.KNX.HeatingCoolingSwitchable` | `Set-Point`, `Mode`, `Status`, `Presence`, `Heating`, `Cooling`, `Heat-Cool`, `OnOff`, `Current` |
| `de.gira.schema.channels.KNX.Dimmer` | `OnOff`, `Shift`, `Brightness` |
| `de.gira.schema.channels.Temperature` | `Temperature` |

An unknown URN is refused immediately with the full list of known ones in the error message
— `gpa_add_function` never silently falls back to a default template.

After adding a function, `gpa_function_datapoints(session_id, channelview_id)` reads its
bindings back with group addresses already formatted as `"main/middle/sub"` strings — use it
to confirm what was actually bound, rather than trusting the call that created it:

```jsonc
gpa_function_datapoints(session_id="3fa8…", channelview_id="f1a2…")
// -> [{"name": "Küche Arbeitslicht OnOff", "read_ga": "1/1/1", "write_ga": "1/1/1",
//      "dpt_knx": "1.001 DPT_Switch", "permit_read_from_bus": true}]
```

## When to leave a slot unbound

Not every slot needs a group address, and inventing one is worse than leaving it empty.
`BlindWithPos`'s `Movement` slot is a real example: it is documented as "the drive is
currently moving", but a real project may only have end-position sensors
("Status oben"/"Status unten") and a position percentage, neither of which actually means
"moving right now". Binding one of those anyway would show the wrong state in GPA. The rule
that was actually followed building a real project with this library: only bind a slot when
you have a specific group address for *that exact* signal, confirmed against the KNX project
itself — never approximate with an address that measures something adjacent.

## Reading the diff before an upload

```jsonc
gpa_export_from_x1(host="192.168.33.49", username="device",
                    password_env_var="X1_PASSWORD")
// -> {"session_id": "9b1c…", "summary": {...}}

// ... edits happen here (gpa_add_function, gpa_remove_function, ...) ...

gpa_preview_upload(session_id="9b1c…", host="192.168.33.49")
// -> {
//   "host": "192.168.33.49",
//   "check_findings": [],
//   "diff": {"added": ["Küche Arbeitslicht"], "removed": []},
//   "confirmation_token": "9b1c…:192.168.33.49:1:0"
// }
```

Read the `diff` before doing anything else. `"added": ["Küche Arbeitslicht"]` should match
what was actually asked for — if it lists something unexpected, something upstream added a
function nobody wanted, and the right move is `gpa_remove_function` and a fresh preview, not
uploading anyway. An empty `diff` on a session you believe you edited means the edit tool
call itself didn't take effect — check its return value, not the preview.

```jsonc
gpa_upload_to_x1(
  session_id="9b1c…",
  host="192.168.33.49",
  username="device",
  password_env_var="X1_PASSWORD",
  confirmation_token="9b1c…:192.168.33.49:1:0"   // copied EXACTLY from the preview
)
// -> {"host": "192.168.33.49", "diff": {...}, "device_message": "OK"}
```

## What a rejected preview/upload looks like, and why

```jsonc
// Edited the project, then tried to reuse an OLD token:
gpa_upload_to_x1(session_id="9b1c…", host="192.168.33.49", ...,
                  confirmation_token="9b1c…:192.168.33.49:1:0")
// -> InvalidInputError: "confirmation_token does not match the current session/host/diff;
//     call gpa_preview_upload again (it is invalidated by any edit made since)"
```

This is not a bug to work around by recomputing the token yourself — the token's whole job
is to make a stale preview unusable. Call `gpa_preview_upload` again, read the new diff, then
upload with *that* token.

```jsonc
// Session came from exporting 192.168.33.49, but the call names a different host:
gpa_preview_upload(session_id="9b1c…", host="10.0.0.5")
// -> InvalidInputError: "this session was exported from '192.168.33.49', not '10.0.0.5';
//     pass allow_different_source=true to override"
```

This is the server catching "wrong device" before any write is attempted. Overriding with
`allow_different_source=true` is for the deliberate case (cloning one X1's project onto
another), not something to pass reflexively when the error appears — confirm the target is
actually intended first.

```jsonc
// gpa_check still finds an error-level issue:
gpa_preview_upload(session_id="9b1c…", host="192.168.33.49")
// -> InvalidInputError: "1 error-level finding(s) from gpa_check must be fixed before an
//     upload preview can be confirmed: [\"Parameter 'datapoint' of 'Ausgang' has no value.\"]"
```

Fix the finding `gpa_check` names (it includes the GPA source class and exact message) before
retrying the preview — do not add `app_data_reset=true` or any other flag hoping it bypasses
validation; it does not, and app data reset is unrelated to a logic validation error.

## Updating and deleting rooms and functions

Both rooms and functions have full CRUD: `gpa_add_room`/`gpa_update_room`/`gpa_remove_room`,
`gpa_add_function`/`gpa_update_function`/`gpa_remove_function`.

```jsonc
// Rename a function and replace ALL of its bindings (not a per-slot patch):
gpa_update_function(
  session_id="3fa8…",
  channelview_id="f1a2…",
  channel_type_urn="de.gira.schema.channels.Switch",   // the function's OWN type, not a conversion
  name="Küche Arbeitslicht (neu)",
  bindings=[{"slot_name": "OnOff", "read_write_ga": "1/1/9", "status_ga": "1/4/9"}]
)
// -> {"updated": true}

// Rename only, bindings untouched:
gpa_update_function(session_id="3fa8…", channelview_id="f1a2…",
                     channel_type_urn="de.gira.schema.channels.Switch", name="Neuer Name")

// Rename/re-icon a room (never re-parents it):
gpa_update_room(session_id="3fa8…", room_id="9ce7efd9-...", name="Küche (EG)")

// A room refuses deletion while it still has functions:
gpa_remove_room(session_id="3fa8…", room_id="9ce7efd9-...")
// -> ValueError: "room 9ce7efd9-... still has 1 function(s) (f1a2…); pass force=True to remove them too"

// force=true removes the room's functions first, then the room itself:
gpa_remove_room(session_id="3fa8…", room_id="9ce7efd9-...", force=true)
```

`gpa_update_function`'s id, device link, timer slot and room/trade placement never change —
only its name and/or bindings do. `gpa_update_room` never moves a room to a new parent; a
room's children do not follow a bare field edit, so re-parenting is not offered here.

## Building a logic sheet in one call

For more than a couple of nodes, `gpa_build_logic_sheet` beats threading ids through
several individual calls: describe every node and wire by a short key you choose, and it
resolves them to real GPA ids itself.

```jsonc
gpa_build_logic_sheet(
  session_id="3fa8…", device_id="dd2a2fb3-...", name="Sonnenschutz",
  nodes={
    "and1": {"type": "LogicModule.Nodes.AndGate", "params": {"Input1": "True"}},
    "not1": {"type": "LogicModule.Nodes.NotGate"}
    // omit "x"/"y" to let auto_layout place them; set either to pin that node yourself
  },
  connections=[
    {"from": "and1", "from_port": "Output", "to": "not1", "to_port": "Input"}
  ]
)
// -> {"page_id": "...", "node_ids": {"and1": "<uuid>", "not1": "<uuid>"},
//     "connection_ids": ["<uuid>"]}
```

`auto_layout` (default true) places nodes left-to-right by how many wires separate them
from a node with no incoming connection in this same batch — not GPA's own layout
algorithm, just enough spacing that a sheet with many nodes is not stacked unreadably at
(0, 0). A node's own `"x"`/`"y"` always wins over the auto-placed position, whether or not
`auto_layout` is on. Use the returned `node_ids` to look up a specific node afterwards, e.g.
with `gpa_bind_logic_node_datapoint` for a DATAPOINT port this call's own `params` cannot
set (a `DATAPOINT` port needs a real KnxDataPoint id, not a plain string value).

## Building a logic sheet step by step

The lower-level tools behind `gpa_build_logic_sheet`, useful when you want to inspect or
react between each step rather than describing the whole sheet up front. The three-step
shape: add a page, add nodes onto it, wire them together.

```jsonc
// 1. Create an empty sheet for a device (usually the X1)
gpa_add_logic_page(session_id="3fa8…", device_id="dd2a2fb3-...", name="Sonnenschutz")
// -> {"page_id": "8746164b-..."}

// 2. See a node type's real ports before using it -- never guess a port name
gpa_list_logic_node_types()
// -> [{"type": "LogicModule.Nodes.AndGate", "name": "AND gate", "is_converter": false,
//      "ports": [{"name": "Output", "kind": "output", "port_type": "BINARY",
//                 "required": true, "list_prefix": null, "default": null},
//                {"name": "Input", "kind": "input", "port_type": "BINARY",
//                 "required": true, "list_prefix": "Input", "default": null},
//                {"name": "InputCount", "kind": "parameter", "port_type": "INTEGER",
//                 "required": false, "list_prefix": null, "default": "1"}]}, ...]
// list_prefix="Input" means this is a numbered port: pass "Input1"/"Input2" (not "Input")
// in params and to gpa_set_logic_node_param/gpa_connect_logic_nodes.

// 3. Add nodes. params fills initial values by their real on-wire name.
gpa_add_logic_node(session_id="3fa8…", page_id="8746164b-...",
                    node_type="LogicModule.Nodes.AndGate", x=0, y=0,
                    params={"Input1": "True"})
// -> {"node_id": "ad29a19a-..."}
gpa_add_logic_node(session_id="3fa8…", page_id="8746164b-...",
                    node_type="LogicModule.Nodes.NotGate", x=200, y=0)
// -> {"node_id": "2bb3c453-..."}

// 4. Set a value after creation, or on a slot you didn't fill at add-time
gpa_set_logic_node_param(session_id="3fa8…", node_id="ad29a19a-...",
                          port_name="Input2", value="False")

// 5. Wire an output to an input
gpa_connect_logic_nodes(session_id="3fa8…", page_id="8746164b-...",
                         from_node="ad29a19a-...", from_port="Output",
                         to_node="2bb3c453-...", to_port="Input")
// -> {"connection_id": "..."}

// 6. Bind a DATAPOINT-typed port (e.g. an "Eingang"/"Ausgang" node's "datapoint" port)
//    to a KnxDataPoint a function's own binding already created:
gpa_function_datapoints(session_id="3fa8…", channelview_id="f1a2…")   // human GA strings only
// to get the real KnxDataPoint id, read it from the project directly (the id itself is
// not part of gpa_function_datapoints' own result -- that tool only shows GA strings).
gpa_bind_logic_node_datapoint(session_id="3fa8…", node_id="...", port_name="datapoint",
                               knx_datapoint_id="<a KnxDataPoint id>")

// 7. Inspect what is on a sheet, or remove a node (also drops its connections)
gpa_list_logic_nodes(session_id="3fa8…", page_id="8746164b-...")
gpa_remove_logic_node(session_id="3fa8…", node_id="ad29a19a-...")

// 8. Validate like everything else
gpa_check(session_id="3fa8…")
```

A required port left unfilled, or an output never wired anywhere, shows up in `gpa_check`
the same way an unwired node does in a real GPA project — that is GPA's own rule, not a bug
in this tool. A type mismatch (e.g. an `ANY` output feeding a `BINARY` input) is flagged the
same way. `gpa_connect_logic_nodes` does not check port type compatibility itself; it only
wires the connection and marks both ends `IsConnected` — `gpa_check` is what catches a bad
wire.

## Binding a group address that has no function yet

Not every group address you need for a logic sheet belongs to an existing function. A KNX
system object like "Uhrzeit" (time-of-day, DPST-10-1) or a central command GA like "Zentral
Bewegen" may have no `KnxDataPoint` at all yet — `gpa_bind_logic_node_datapoint` needs an
*existing* `KnxDataPoint` id, it does not create one. For this, add a standalone one first:

```jsonc
// generate.add_knx_datapoint has no MCP wrapper yet -- call it directly from pygira.gpa
from pygira.gpa.generate import add_knx_datapoint
from pygira.gpa.reader import parse_group_address

uhrzeit_id = add_knx_datapoint(
    project, name="Uhrzeit", datapoint_type_urn="de.gira.schema.datapoints.Time",
    read_ga=parse_group_address("9/0/2"), dpt_knx="10.001 DPT_TimeOfDay",
)
zentral_bewegen_id = add_knx_datapoint(
    project, name="Zentral Bewegen", datapoint_type_urn="de.gira.schema.datapoints.Switch",
    write_ga=parse_group_address("2/0/0"), dpt_knx="1.008 DPT_UpDown",
)
```

This `KnxDataPoint` has no `DataPointView`/room/trade placement, so it never shows up in
GPA's "Gebäude und Geräte" UI — it exists purely to be read by a logic node. At least one of
`read_ga`/`write_ga` is required; give only the one direction you actually need (`read_ga`
for a sensor you read from, `write_ga` for a command you send).

## Bridging an ANY-typed datapoint port into a strictly-typed input

`DatapointEvent`'s (and `DatapointAction`'s) `Output`/`Input` port is `ANY` — the real
datapoint's type is only known once bound. Wiring it straight into a strictly-typed input
(a `BINARY` gate, a `DATE` converter, anything not `ANY`/`STRING`) is rejected by both GPA
and `gpa_check`. Fix it with a tagged `AnyToAny` ("Typ-Konverter") node — **not an extra
wire**: the converter is tagged to its source, and the real connection skips straight past
it to the true destination.

```jsonc
// 1. Build the sheet normally; the connection runs DIRECTLY from the real source to the
//    real destination -- the converter node you add is never itself part of a connection.
gpa_build_logic_sheet(
  session_id="3fa8…", device_id="dd2a2fb3-...", name="Zeitprüfung",
  nodes={
    "uhrzeit_in": {"type": "LogicModule.Nodes.DatapointEvent"},
    "uhrzeit_conv": {"type": "LogicModule.Nodes.AnyToAny"},   // tagged below, never wired
    "time_split": {"type": "LogicModule.Nodes.DateTimeConverter"},
  },
  connections=[
    {"from": "uhrzeit_in", "from_port": "Output", "to": "time_split", "to_port": "Input"}
    // NOT "uhrzeit_in" -> "uhrzeit_conv" -> "time_split" -- that is the wrong model and
    // produces TWO logic.conn-type errors instead of zero (confirmed by trying it).
  ],
)
// -> {"node_ids": {"uhrzeit_in": "...", "uhrzeit_conv": "...", "time_split": "..."}, ...}

// 2. Tag the converter: which source port it resolves, and (since this project has no
//    live type-inference pass of its own) what type it resolves TO.
from pygira.gpa.generate import set_converter_source
set_converter_source(
    project, node_ids["uhrzeit_conv"], node_ids["uhrzeit_in"], "Output",
    resolved_type="DATE",   # must match what the real destination(s) actually need
)

# 3. Bind the real KnxDataPoint and check as usual
gpa_bind_logic_node_datapoint(session_id="3fa8…", node_id="<uhrzeit_in id>",
                               port_name="datapoint", knx_datapoint_id="<Uhrzeit KDP id>")
gpa_check(session_id="3fa8…")
// -> 0 errors if the converter is tagged correctly
```

One tagged converter resolves its source port **everywhere** that port is used, not just
for the one connection you happened to add it near — GPA looks converters up by
`(PreviousNode, PortName)` alone, regardless of which connection is asking. A second
converter on the exact same `(node, port)` pair, resolving to the same type, is redundant
but harmless; it is not a second, independent resolution.

`SetResetNorLatch`'s inputs (`InputS`/`InputR`) are stricter still: type `BOOL`, not
`BINARY`. A plain `AndGate`/`EdgeDetector` output is `BINARY`, one level above `BOOL` in the
type hierarchy — narrower than `ANY` but still not narrow enough. The same `AnyToAny` +
`set_converter_source(..., resolved_type="BOOL")` pattern bridges `BINARY → BOOL` too; it is
not only for the `ANY` case, any narrowing step needs one.

**Unverified**: no real GPA export with a converter node existed when this was built
(2026-12-08); derived from GPA's decompiled `LogicEditorValidator`/`TraverseConverters`, not
from a real example. A real-device upload succeeded with this pattern
(`w16oben-x1`, 2026-12-09), which is strong evidence the shape is right, but it has not been
visually confirmed open in the GPA desktop UI.

## Rebuild on a fresh export before every upload

A project built on a stale local `.gpa` file can fail upload with HTTP 500 ("Access to the
path ... is denied") on an entity you never touched — the real cause is the whole project's
own id (inherited from whatever file you built on) no longer matching the live device's
current one, not anything wrong with your edit. `gpa_preview_upload`'s host check cannot
catch this; a stale export of the *correct* host still looks fine to it.

```jsonc
// Right before building anything you intend to upload -- not an old local file, even one
// exported from the same device earlier:
gpa_export_from_x1(host="192.168.33.49", username="device", password_env_var="X1_PASSWORD")
// ... build the sheet/function edits on THIS session, not a previously-saved file ...
gpa_preview_upload(session_id="...", host="192.168.33.49")
gpa_upload_to_x1(session_id="...", host="192.168.33.49", ..., confirmation_token="...")
```

If an upload does fail with "Access to the path ... is denied", the device itself rolls
back safely ("Previous configuration successfully loaded" in the error body) — nothing is
lost, but the fix is a fresh export and a full rebuild on it, not a retry of the same bytes.

## Never trust the catalog's enum/complex-type defaults

`gpa_list_logic_node_types`' `default` field is scraped from decompiled source and, for a
real fraction of enum/complex-typed ports, is an unresolved source expression, not the
real runtime value -- confirmed by two real upload failures, 2026-12-09:

- `OnOffDelay`/`Delay`/`ClockGenerator`/`Oscillator`/etc.'s `HasRestart`/
  `HasReinitialize`/`DeactivateAction`/`ActivateAction` show a broken default like
  `"YesNoEnum.AllowedValues"`. If you wire the matching `Restart`/`Reinitialize` port to
  anything, you MUST also set `HasRestart`/`HasReinitialize` to the literal string
  `"Yes"` yourself -- leaving the broken default in place left the port null on the real
  device and crashed GPA's own logic editor on open.
- `NumericCompare.Operator`'s real allowed values are the literal strings `"=="`, `"<"`,
  `"<="`, `">"`, `">="` -- not `"GreaterEqual"`, `"LessThan"`, or any spelled-out name.
  Passing an invalid one is accepted silently by `gpa_add_logic_node`/`gpa_check` (no
  enum-allowed-values validation exists yet) and only fails on the real device.

If a node you are using has an enum/complex-typed parameter, assume its catalog `default`
is wrong until you confirm otherwise against `docs/gpa-source-analysis.md` or the node's
own decompiled source -- never leave it at the default when the node's behaviour actually
depends on that value.

## Common mistakes this server is built to catch

- **Guessing a room/trade id from a name instead of calling `gpa_list_rooms`.** IDs are
  UUIDs generated per project; the same room name in two different `.gpa` files has two
  different ids.
- **Computing the group address integer by hand instead of passing `"main/middle/sub"`.**
  `read_write_ga` and `status_ga` accept the human string directly; an int is only still
  accepted for backward compatibility. Use `gpa_function_datapoints` after adding a function
  to read the bindings back as strings and confirm they are what was intended.
- **Treating `status_ga` as optional decoration.** Omitting it when a real status GA exists
  leaves GPA's own UI showing "Initialwert: Kein" when it should show "Vom KNX Bus lesen" —
  the function will work, but a device restart will not refresh its displayed state.
- **Calling `gpa_upload_to_x1` without a fresh `gpa_preview_upload` right before it.** The
  token is deliberately single-use for one exact diff; treat a preview as "I am about to
  upload this diff right now", not "I checked once a while ago".
- **Assuming `gpa_save_file` overwrites the file `gpa_open_file` read from.** It never does;
  state the output path explicitly every time.
- **Wiring a `DatapointEvent`/`DatapointAction`'s `ANY` port straight into a typed input.**
  Needs a tagged `AnyToAny` converter (see "Bridging an ANY-typed datapoint port" above),
  not a direct wire — both GPA and `gpa_check` reject the direct wire.
- **Building an upload on an old local `.gpa` file instead of a fresh export.** The whole
  project id can go stale even when every entity you touched is valid; see "Rebuild on a
  fresh export before every upload" above.
