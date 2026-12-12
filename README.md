# CATIA V5 MCP Server

> Connect AI agents to Dassault Systemes CATIA V5 via the Model Context Protocol (MCP) — works with Claude, Cursor, Windsurf, Cline, VS Code, Codex and any MCP-compatible client.

[![Release](https://img.shields.io/github/v/release/daiemon12/catia-v5-mcp-server)](https://github.com/daiemon12/catia-v5-mcp-server/releases)
[![CI](https://github.com/daiemon12/catia-v5-mcp-server/actions/workflows/ci.yml/badge.svg)](https://github.com/daiemon12/catia-v5-mcp-server/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Clones](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/daiemon12/catia-v5-mcp-server/main/traffic/badge-clones.json)](traffic/clones.json)
[![Views](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/daiemon12/catia-v5-mcp-server/main/traffic/badge-views.json)](traffic/views.json)

The first open-source MCP server for CATIA V5. Drive parametric CAD modeling, measurement, drawing export and COM automation in natural language, from any AI agent that speaks MCP.

![Repository traffic](traffic/chart.png)

## What it does

This MCP server exposes **121 tools** that let an AI agent:

- **Create and manage documents** — new Part, Product (assembly), open, save, close
- **2D Sketching** — lines, rectangles, circles, arcs, splines, points, constraints
- **Part Design** — Pad, Pocket, Shaft, Groove, Fillet, Chamfer, Hole, Shell, Draft, Thickness, Split Solid, Patterns (rectangular/circular/user), Mirror, Body management, Boolean operations (Add, Remove, Intersect, Assemble, Union Trim)
- **Generative Shape Design (GSD)** — 3D wireframe (points, lines, planes, splines, circles), Multi-sections Surface (loft), Sweep, Extrude, Revolve, Fill, Blend, Offset, Join, Split, Trim, Symmetry, ThickSurface/CloseSurface to solids
- **Assembly** — add components, Fix/Coincidence/Offset/Angle constraints, move/rotate
- **Measurement** — distance, inertia, bounding box, parameters
- **Knowledgeware** — user parameters, formulas, design tables, relations
- **Kinematics** — DMU revolute and prismatic joints, mechanism inspection and driving (needs the DMU Kinematics license)
- **Export** — STEP, IGES, STL, 3DXML, VRML, screenshots
- **View control** — set standard views, fit all, capture screenshots
- **Drafting** — Drawing documents, generative views (axis- or face-driven), projection/section/detail views, 3D-driven dimensions, text and tables (experimental, field-contributed)
- **Diagnostics** — report the CATIA release and probe which automation APIs the installation exposes
- **Inspection for agents** — the model tree in one call, a part health check, a picture of the 3D view returned to the agent as an image, closed-sketch geometry, face/edge filters (`normal="z"`, `direction="z"`, `curve="circle"`), angles, switching the active document

## Requirements

- **Windows** (COM automation is Windows-only)
- **CATIA V5** installed and licensed (R2016+)
- **Python 3.10+**
- Any **MCP client**: Claude Desktop, Claude Code, Cursor, Windsurf, Cline, VS Code (Copilot/MCP), Codex CLI, ChatGPT via an HTTP bridge, and others

### Compatibility notes (field reports)

- **V5R20 (2010)**: core workflow confirmed working end to end (document
  management, sketcher, Part Design pad creation, GSD geometrical sets,
  views, screenshots). An initial report of `ShapeFactory.AddNewPad` being
  missing turned out to be a **stale pywin32 `gen_py` cache**, not the
  release: clearing the cache restored the methods (see Troubleshooting).
  Measurement notes for R20: volume, area and parameters work directly;
  array-returning measures go through the SystemService.Evaluate detour
  (proven there for GetPlane; GetCOG and GetPoint use the same route and
  the same mm coordinate convention). The inertia matrix (Inertia object)
  and the vertex-sweep bounding box await live confirmation.
  Live-checked on R20 through the live suite: relative component moves
  (`Move.Apply`, column-major rotation), component positions, new CATPart
  components, part numbers as document names, DMU Kinematics revolute
  joints driven by an angle command, circular patterns around an origin
  axis in parts with geometrical sets, symmetric pads (length on each
  side). **Never measure an empty body on R20**: the measurement fails and
  every later measurement of that body fails too, even after features are
  added; the tools skip or refuse it.
  Also live-checked on R20: closed-sketch geometry through Evaluate (line
  ends, circle centre/radius, construction flags), `Part.IsUpToDate` /
  `IsInactive` per feature, camera save and restore around a capture,
  `GetAngleBetween`. Limits found on R20: the material manager
  (`GetMaterialOnPart`, `ApplyMaterialOnPart`) is not reachable through
  automation, so there is no material tool and `catia_get_inertia` reports
  the density CATIA used (`material_density_kg_m3`, 1000 without a
  material); a part loaded only as an assembly component cannot be made
  the active document (`NewWindow` reopens the root product); after the
  tools' per-feature updates the part reports a pending full update, which
  `catia_check_part` does not count as an error; since Faz 3 the feature
  tools run that full update themselves (milliseconds), so the mark is
  gone after a successful feature.
  Faz 3, live-checked on R20: sketches on a planar face (`Face.N`) or a GSD
  plane by name; `Sketches.Add` puts a sketch after the in-work object, so
  the tools make the body in-work first (otherwise a sketch made after a
  GSD element landed in the geometrical set); rib and slot
  (`AddNewRib`/`AddNewSlot`, volumes equal to pi r^2 L); sketch constraint
  status 0 = satisfied, 1 = in conflict; `CreateLine` adds no corner
  constraints, so rectangles get four coincidences.
  Faz 4, live-checked on R20: `ExportData(path, "pdf")` on a drawing returns
  without error and writes no file, so `catia_export` answers PDF with
  `UNSUPPORTED_CAPABILITY` there (print to PDF in CATIA instead);
  `SystemService.Evaluate` runs agent VBScript with `CATIA` as the global
  object.
  Faz 5, live-checked on R20 (found by the agent evaluation): a part made
  with `AddNewComponent` inside an assembly has no window and cannot be
  activated, so it cannot get geometry through the tools; instead the agent
  models each part as its own document and inserts it with
  `catia_add_component(document_name)` (`Products.AddComponent`, works for
  unsaved documents, the part keeps its window). `DefineIsometricView` makes
  an isometric drawing view (`catia_drawing_add_view(plane="isometric")`).
  `Reframe` also fits a drawing sheet, so `catia_capture_view(fit=true)`
  works there.
  Faz 6, live-checked on R20: `DrawingView.ViewType` gives the view kind (0
  background, 1 front, 2 left, 3 right, 4 top, 5 bottom, 6 rear, 8 isometric,
  9 section view, 10 section cut, 11 detail, 13 main) and
  `GetProjectionPlane` (through VBScript) its axis; the geometry a view
  projects from the part is not reachable (GeometricElements and
  Selection.Search see only the view axis); `Views.Remove(index)` removes a
  view; `Measurable.Area` of a GSD surface is in m2, `Length` and `Perimeter`
  in mm; a fresh CATIA session loads its `.CATfct` feature catalogs as
  documents with the first part or drawing.
- **V5R21 (2011)**: connection, diagnostics, parameters, views, screenshots
  and saving confirmed through the server, with no cache issue (issue #18).
  On this release, sketch point coordinates cannot be read through late
  binding and SPA measurement rejects 2D sketch elements.
- **V5-6 2020**: full tool surface in active use by contributors.
- **Working alongside the agent**: a contributor reports dimensioning and
  testing by hand in the same CATIA session while an agent runs tools in
  the background, for a whole night, without conflicts. The automation
  layer is nearly invisible to the interactive user. The one thing to
  avoid is switching the active document while a tool call is in flight,
  since most tools resolve "the active document" at call time.

`catia_measure_distance` accepts tree names (`Pad.1`, `Sketch.2`) and indexed
topology (`Face.N` / `Edge.N` from `catia_list_faces` / `catia_list_edges`).
The topology path follows a V5R20 field diagnosis (selection Reference
property instead of `CreateReferenceFromObject`, which rejects HSO topology)
and awaits live confirmation on real CATIA; reports welcome.

Reports from other releases are welcome, open an issue with your CATIA version
and the tool results (the `catia_diagnose` tool output is the ideal payload).

## Quick Install (Recommended)

```bash
git clone https://github.com/daiemon12/catia-v5-mcp-server.git
cd catia-v5-mcp-server
bash setup.sh
```

The script handles everything: dependencies, Claude Desktop configuration, and verification. Using another MCP client? See the per-client setup below.

## Manual Installation

### 1. Clone the repository

```bash
git clone https://github.com/daiemon12/catia-v5-mcp-server.git
cd catia-v5-mcp-server
```

### 2. Install dependencies

```bash
pip install -e .
```

Or manually:
```bash
pip install mcp pywin32
```

### 3. Connect your MCP client

The server speaks standard MCP over stdio, so it works with every
MCP-compatible client. The command is always the same:
`python -m catia_mcp` (or an absolute path to `catia_mcp/server.py`).

<details>
<summary><b>Claude Desktop</b></summary>

Edit the config file:
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`
- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "catia-v5": {
      "command": "python",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```
</details>

<details>
<summary><b>Claude Code</b></summary>

```bash
claude mcp add catia-v5 python -- -m catia_mcp
```
</details>

<details>
<summary><b>Cursor</b></summary>

Add to `~/.cursor/mcp.json` (or `.cursor/mcp.json` in your project):

```json
{
  "mcpServers": {
    "catia-v5": {
      "command": "python",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```
</details>

<details>
<summary><b>Windsurf</b></summary>

Add to `~/.codeium/windsurf/mcp_config.json`:

```json
{
  "mcpServers": {
    "catia-v5": {
      "command": "python",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```
</details>

<details>
<summary><b>Cline</b></summary>

In VS Code: Cline icon > MCP Servers > Configure, then add:

```json
{
  "mcpServers": {
    "catia-v5": {
      "command": "python",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```
</details>

<details>
<summary><b>VS Code (GitHub Copilot / native MCP)</b></summary>

Add to `.vscode/mcp.json`:

```json
{
  "servers": {
    "catia-v5": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```
</details>

<details>
<summary><b>Codex CLI (OpenAI)</b></summary>

Add to `~/.codex/config.toml`:

```toml
[mcp_servers.catia-v5]
command = "python"
args = ["-m", "catia_mcp"]
```
</details>

<details>
<summary><b>ChatGPT (desktop / web)</b></summary>

ChatGPT only connects to remote MCP servers over HTTP, not to local
stdio processes. Expose this server through a stdio-to-HTTP bridge such
as `mcp-proxy` or `supergateway` on the CATIA machine, then add the
resulting URL as a connector in ChatGPT's developer mode. A native HTTP
transport is on the roadmap.
</details>

<details>
<summary><b>Other MCP hosts</b></summary>

Any client that launches stdio MCP servers works: configure a server
named `catia-v5` with command `python` and args `["-m", "catia_mcp"]`,
run from a machine where CATIA V5 is installed.
</details>

### Remote use: agent on a Mac or another machine

CATIA only runs on Windows, but the agent does not have to. Start the server
in HTTP mode next to CATIA (local PC or cloud workstation) and connect from a
Mac with Claude Code, Cursor, VS Code or Claude Desktop:

```bat
catia-mcp --new-token
set CATIA_MCP_TOKEN=<token>
catia-mcp --http --host 0.0.0.0
```

The server refuses to listen beyond localhost without a token, and should be
reached through a private network such as Tailscale or an SSH tunnel, never
the open internet. Full setup and client configurations:
[docs/remote-access.md](docs/remote-access.md).

### Read-only mode

For evaluations, audits or data extraction, start the server with
`--read-only` (or `CATIA_MCP_READ_ONLY=1`). Only inspection and measurement
tools are exposed: documents can be opened and read, nothing can be created,
modified, saved or exported, and CATIA is never started by the server. See
[SECURITY.md](SECURITY.md) for the network behaviour, data flows and the
hash-pinned dependency lock file.

### What the agent sees

- **Server instructions** (sent at initialization) explain the active-document
  model, the sketch → pad workflow, `Face.N` renumbering, units and the error
  codes. Every tool carries a title and MCP annotations (`readOnlyHint`,
  `destructiveHint`, `idempotentHint`, `openWorldHint=false`); input schemas
  are closed (`additionalProperties: false`), so a misspelt argument is an
  `INVALID_ARGUMENT` error instead of being ignored.
- **Error codes**: `INVALID_ARGUMENT`, `FILE_NOT_FOUND`, `FILE_EXISTS`,
  `CATIA_NOT_RUNNING`, `CATIA_BUSY_OR_BLOCKED`, `COM_ERROR` (with the CATIA
  description, source and HRESULT), `UNSUPPORTED_CAPABILITY`, `INTERNAL_ERROR`,
  `OPERATION_FAILED`, `READ_ONLY_MODE`.
- **Time limit**: a call that does not finish within `CATIA_MCP_CALL_TIMEOUT`
  seconds (default 100, `0` = none) returns `CATIA_BUSY_OR_BLOCKED`; a call
  still waiting in the queue at that point is dropped and never reaches
  CATIA. `catia_status` reports the running call without touching COM.
- **Files**: save, export and screenshot refuse to replace an existing file
  unless `overwrite=true`; CATIA file dialogs are suppressed during the write
  and the old file is restored if writing fails. `.png` screenshots are real
  PNG files.
- **Log**: `%LOCALAPPDATA%\catia-mcp\catia_mcp.log` (rotating, 5 MB × 3), or
  `CATIA_MCP_LOG`.
- **Resources** (attach with `@` in Claude Code): `catia://guide/workflows`
  (tool recipes for parts, surfaces, assemblies, drawings, parameters),
  `catia://guide/v5r20-limits` (limits found in live tests),
  `catia://active/tree` (the active document's tree now, like
  `catia_get_tree`).
- **Prompts** (slash commands in Claude Code): `catia_model_part`
  (description → a verified part), `catia_inspect_part` (read-only summary,
  the only prompt in `--read-only` mode), `catia_make_drawing`.
- **Structured output**: read-only tools declare an `outputSchema` and send
  `structuredContent` (`ok`, `code`, `message`, `data`; a list answer is in
  `data.items`) next to their unchanged text answer. Feature tools answer
  with the same envelope as JSON text. `catia_capture_view` returns an image.
- **Script escape hatch** (off by default): `--enable-script-tool` adds
  `catia_run_vbscript`, which runs a VBScript function inside CATIA through
  `SystemService.Evaluate` (`CATIA` is the global object) and returns its
  value. It is arbitrary code execution on this machine; it never exists in
  `--read-only` mode, and with `--http` it also needs
  `CATIA_MCP_ALLOW_SCRIPT_HTTP=1`. MsgBox/InputBox are refused (a dialog
  would block CATIA).

### 4. Start CATIA V5

Make sure CATIA V5 is running before asking your agent to interact with it. The server will automatically connect to the running instance.

If CATIA V5 is not running, tools return `CATIA_NOT_RUNNING`. Only `catia_connect` with `launch=true` starts CATIA (not in read-only mode; requires CATIA to be registered as COM server: `cnext.exe /regserver`).

### Live regression suite

`python scripts/live_suite.py --out C:/temp/live` drives a running CATIA through
the MCP protocol: it builds new, unsaved test parts, checks volumes, topology
counts, parameters, exports and the read-only server against hand-computed
values, closes only the documents it created (without saving) and verifies the
open-document list is unchanged. Scenarios: `agent_interface`, `box`,
`export`, `features` (naming, symmetric pad, feature types, circular
pattern, a fillet CATIA cannot compute), `assembly` (new part components,
moves read back), `kinematics` (revolute joint, idempotent per pair,
driven) and `inspection` (tree, health check, closed sketch, face/edge
filters, angle, view capture as an image, document switching) and
`workflow` (result block, tied rectangle, face and GSD-plane sketches, rib,
slot, session undo) and `surface` (resources, prompts, structured output,
the script tool, drawing PDF); pick some with `--only`.

### Protecting the user's open documents

`--protect-open-documents` (or `CATIA_MCP_PROTECT_OPEN_DOCUMENTS=1`) lets the
server change only documents it created itself (`catia_new_part`,
`catia_new_product`, `catia_new_drawing`, `catia_add_new_part`). Every other
document, open before or opened later from disk, is protected: tools that
change a document refuse while it is active (`PROTECTED_DOCUMENT`), it cannot
be inserted into an assembly with `catia_add_component(document_name)`, and
`overwrite=true` is refused. When the active document cannot be identified the
change is refused too. Reading, exporting to a new file and view changes stay
allowed. It cannot be combined with `--enable-script-tool` (a script reaches
every document). `catia_status` lists the server's own documents.

### Agent evaluation

`python evals/run_eval.py --out C:/temp/eval` gives the eighteen tasks of
`evals/tasks.jsonl` to Claude Code (`claude -p`, only this MCP server, no
built-in tools, Sonnet by default) and checks the result on the model the
agent left in CATIA (volume, bounding box, feature count, components and
constraints, drawing views) and the numbers in its answer. Write tasks run
the agent's server with `--protect-open-documents`; read tasks prepare a part
and run the agent in `--read-only` mode. The runner closes, without saving,
only documents that appeared during a task and were never saved to disk, and
stops (after cleaning up) if the document list does not come back or anything
fails. Do not work in CATIA while it runs. A CATIA dialog or topmost balloon
on screen stops the run (before it starts, or after the task that left it):
close it by hand, the runner clicks nothing. `--repeat N` runs every task N
times, `--model haiku` picks the agent model, `--only W5_hole_pattern,...`
picks tasks and `--max-cost` stops (after cleaning up) when the total cost
passes the limit. A write task also fails when the result document is not the
active document the agent left (an agent that ends on a part of its
assembly has not finished).

Results on CATIA V5R20 (Sonnet, 2026-12-11):

| Run | Tasks passed | Mean tool calls | Tool errors | Cost | Time |
|---|---|---|---|---|---|
| first run of this version | 9/12 | 8.6 | 2 | $0.89 | 3.5 min |
| after the fixes it found | 12/12 | 10.8 | 1 | $1.00 | 3.8 min |
| read tasks, this version | 3/3 | 1.7 | 0 | $0.13 | 0.5 min |
| read tasks, before Faz 0 (940d35a) | 3/3 | 9.3 | 0 | $0.08 | 0.8 min |

Faz 6 (2026-12-12) added six harder tasks: a GSD surface (W10), a revolute
joint with a 30 degree command (W11), a sketch on a face (W12), a fillet on
one named edge (W13), correcting a mistake with `catia_undo_last` (W14) and
a section view (W15); W9 also checks the view kinds.

| Run | Tasks passed | Mean tool calls | Tool errors | Cost | Time |
|---|---|---|---|---|---|
| Sonnet, the six new tasks and W9, first run | 7/7 | — | — | $0.81 | — |
| Sonnet, the same seven tasks, 3 times each | 21/21 | 12.9 | 0 | $1.98 | — |
| Haiku, all 18 tasks, 3 times each | 52/54 | 13.6 | 14 | $0.40 | 21.9 min |
| Haiku, W5 W8 W10 W11 after the fixes, 3 times each | 10/12 | 22.8 | 8 | $0.14 | 7.0 min |
| Haiku, W11 after the active document fix, 3 times | 3/3 | 26.0 | 0 | $0.04 | 2.2 min |
| Sonnet, all 18 tasks, final version | 18/18 | 11.6 | 2 | $1.66 | 5.7 min |

What the Haiku transcripts showed and Faz 6 fixed: `SystemService.Evaluate`
(used by `catia_capture_view` and other read tools) could make another open
document active, so an assembly turned into its last part (W11); the server
now activates the previous document again. A rectangular pattern on edges
CATIA cannot use answered a bare `0x8000FFFF` (now a message naming straight
adjacent edges or no edges); assembly constraints on `Face.N` names failed
deep in CATIA (now refused with the origin-plane alternative); the W10 check
looked at element names instead of the measured surface area. The one W8
failure left was an agent that moved a constrained component instead of
fixing the constraint.

The first run's failures (Faz 5): one task expectation was wrong (W6), a part added
with `catia_add_new_part` could not be given geometry (W8, now
`catia_add_component(document_name)`), and there was no isometric view (W9,
now `plane="isometric"`). The version before Faz 0 cannot run the write
tasks safely (no document protection), so only the read tasks are compared. Results: `results_<label>.csv` (success, tool calls, tool
errors, turns, time, cost) and a transcript per task. `--server-path` runs
another checkout of the server for comparison (read tasks only if it has no
document protection).

## Usage Examples

Once configured, just talk to your AI agent:

### Create a simple part
> "Create a new CATIA part. Draw a 100x60mm rectangle centered at the origin on the XY plane, then extrude it 40mm."

### Design a bracket
> "Design a mounting bracket: start with a 120x80mm base plate, 5mm thick. Add 4 M6 mounting holes at the corners with 10mm edge distance. Then add two vertical ribs 30mm tall."

### Parametric modification
> "Show me all parameters of the active part. Then change the pad height to 60mm."

### Export for manufacturing
> "Export the current part to STEP format at C:/export/bracket.stp and take a screenshot of the isometric view."

### Assembly
> "Create a new assembly. Add the bracket from C:/parts/bracket.CATPart and the base from C:/parts/base.CATPart. Fix the base, then create a coincidence constraint between the two."

## Architecture

```
catia-v5-mcp-server/
├── catia_mcp/
│   ├── __init__.py
│   ├── __main__.py          # python -m catia_mcp entry point
│   ├── server.py            # MCP Server — tool registration & routing, catia_status
│   ├── agent_meta.py        # Server instructions, annotations, output schema, error codes
│   ├── guides.py            # MCP resources (workflows, V5R20 limits, active tree) and prompts
│   ├── connection.py        # COM connection manager (win32com)
│   ├── http_transport.py    # Optional remote access (Streamable HTTP + token)
│   └── tools/
│       ├── __init__.py
│       ├── document.py      # Document management (9 tools)
│       ├── sketcher.py      # 2D Sketch tools (11 tools)
│       ├── part_design.py   # 3D Part Design features, bodies & Booleans, rib/slot, undo (30 tools)
│       ├── gsd.py           # Generative Shape Design — wireframe & surfaces (24 tools)
│       ├── assembly.py      # Assembly/Product tools (9 tools)
│       ├── measurement.py   # Measurement, parameters & update (8 tools)
│       ├── drawing.py       # Drafting: drawings, views, dimensions, text & tables (11 tools)
│       ├── knowledge.py     # Knowledgeware: parameters, formulas, design tables (5 tools)
│       ├── kinematics.py    # DMU Kinematics: revolute & prismatic joints, mechanisms (4 tools)
│       ├── diagnostics.py   # Installation diagnostics (1 tool)
│       ├── inspection.py    # Tree, health check, view capture, document switch (4 tools)
│       ├── script.py        # Optional VBScript escape hatch, --enable-script-tool (1 tool)
│       └── export.py        # Export & view control (4 tools)
├── pyproject.toml
├── requirements.txt
└── README.md
```

### How it works

```
AI agent (Claude, Cursor, Windsurf, Cline, ...)
    │
    │ stdio (MCP JSON-RPC)
    ▼
catia_mcp/server.py (MCP Server)
    │
    │ Tool routing
    ▼
catia_mcp/tools/*.py (Tool modules)
    │
    │ win32com.client (COM Automation)
    ▼
CATIA V5 Application
```

1. The MCP client sends tool calls over stdio
2. The server routes each call to the appropriate tool module
3. Each tool module uses `win32com.client` to drive CATIA V5 via COM
4. Results (JSON, text) are returned to the agent

## Tool Reference

### Document Tools (9)
| Tool | Description |
|------|-------------|
| `catia_connect` | Connect to CATIA V5 |
| `catia_disconnect` | Disconnect from CATIA V5 |
| `catia_new_part` | Create a new Part document |
| `catia_new_product` | Create a new Product (assembly) |
| `catia_open_document` | Open an existing document |
| `catia_save_document` | Save / Save As |
| `catia_close_document` | Close active document |
| `catia_list_documents` | List all open documents |
| `catia_get_active_document_info` | Get detailed info about active document |

### Sketcher Tools (11)
| Tool | Description |
|------|-------------|
| `catia_create_sketch` | Create sketch on XY/YZ/ZX plane |
| `catia_close_sketch` | Close sketch, return to Part Design |
| `catia_sketch_line` | Draw a line |
| `catia_sketch_rectangle` | Draw a rectangle (2 corners) |
| `catia_sketch_centered_rectangle` | Draw a centered rectangle |
| `catia_sketch_circle` | Draw a circle |
| `catia_sketch_arc` | Draw an arc |
| `catia_sketch_spline` | Draw a spline through points |
| `catia_sketch_point` | Create a point |
| `catia_sketch_constraint` | Add dimensional/geometric constraint |
| `catia_sketch_get_geometry` | List sketch geometry elements |

### Part Design Tools (30)
| Tool | Description |
|------|-------------|
| `catia_pad` | Pad (extrusion) |
| `catia_pocket` | Pocket (cut extrusion) |
| `catia_shaft` | Shaft (revolution) |
| `catia_groove` | Groove (revolution cut) |
| `catia_fillet` | Fillet (edge rounding) |
| `catia_chamfer` | Chamfer (edge bevel) |
| `catia_hole` | Hole (simple, counterbored, countersunk) |
| `catia_rect_pattern` | Rectangular pattern |
| `catia_circ_pattern` | Circular pattern around a chosen axis and center |
| `catia_user_pattern` | User pattern: copies placed on the points of a sketch |
| `catia_mirror` | Mirror about a plane |
| `catia_shell` | Shell (hollow out) |
| `catia_draft` | Draft angle |
| `catia_thickness` | Thickness offset |
| `catia_split_solid` | Split the active solid body with a plane or surface |
| `catia_list_features` | List features in body |
| `catia_delete_feature` | Delete a feature by name |
| `catia_rib` | Sweep a closed profile along a center curve (adds material) |
| `catia_slot` | Sweep a closed profile along a center curve (removes material) |
| `catia_undo_last` | Remove this session's own newest creations (features, sketches, bodies, GSD elements); never the user's: refuses when that would also take a user input or follows a user feature |
| `catia_list_edges` | List edges of the final solid as indexed Edge.N names |
| `catia_list_faces` | List faces of the final solid as indexed Face.N names |
| `catia_create_body` | Create a new Part Design Body and make it active |
| `catia_set_active_body` | Set the active InWorkObject to an existing Body |
| `catia_list_bodies` | List Part Design Bodies, feature counts, and active status |
| `catia_boolean_add` | Boolean Add (union) a reference body into a target body |
| `catia_boolean_remove` | Boolean Remove (cut) a reference body from a target body |
| `catia_boolean_intersect` | Boolean Intersect two bodies |
| `catia_boolean_assemble` | Boolean Assemble a reference body into a target body |
| `catia_boolean_union_trim` | Boolean Union Trim between two bodies |

### Generative Shape Design Tools (24)
| Tool | Description |
|------|-------------|
| `catia_gsd_create_geoset` | Create a Geometrical Set and make it active |
| `catia_gsd_set_active_geoset` | Select the target Geometrical Set |
| `catia_gsd_list_elements` | List geosets, wireframe/surface elements, sketches |
| `catia_gsd_point` | 3D point at (x, y, z) |
| `catia_gsd_line` | 3D line between two points |
| `catia_gsd_plane_offset` | Plane offset from a reference plane |
| `catia_gsd_plane_3points` | Plane through three points |
| `catia_gsd_spline` | 3D spline through points |
| `catia_gsd_circle` | 3D circle on a support plane |
| `catia_gsd_project` | Project a curve/point onto a support |
| `catia_gsd_intersection` | Intersection of two elements |
| `catia_gsd_multi_section_surface` | Multi-sections Surface (loft) through sections + guides |
| `catia_gsd_sweep` | Swept surface (profile along guide) |
| `catia_gsd_extrude` | Extruded surface along a direction |
| `catia_gsd_revolve` | Surface of revolution around an axis |
| `catia_gsd_fill` | Fill surface from boundary curves |
| `catia_gsd_blend` | Blend surface between two curves |
| `catia_gsd_offset_surface` | Offset surface |
| `catia_gsd_join` | Join curves/surfaces into one element |
| `catia_gsd_split` | Split an element by a cutter |
| `catia_gsd_trim` | Mutual trim of two elements |
| `catia_gsd_symmetry` | Mirror an element about a plane |
| `catia_gsd_thick_surface` | Surface → solid by thickness (Part Design) |
| `catia_gsd_close_surface` | Closed surface → solid (Part Design) |

### Assembly Tools (9)
| Tool | Description |
|------|-------------|
| `catia_add_component` | Add a saved part/product file, or an open document (`document_name`, the way to assemble parts modelled now) |
| `catia_add_new_part` | Create a new empty part in the assembly (on V5R20 it cannot get geometry through the tools) |
| `catia_fix_constraint` | Fix a component in place |
| `catia_coincidence_constraint` | Coincidence constraint |
| `catia_offset_constraint` | Offset constraint |
| `catia_angle_constraint` | Angle constraint |
| `catia_move_component` | Move/rotate a component |
| `catia_list_components` | List assembly components |
| `catia_list_constraints` | List assembly constraints |

### Inspection Tools (4)
| Tool | Description |
|------|-------------|
| `catia_get_tree` | Bodies, features with types, sketches, geometrical sets, components or sheets of the active document in one call; `detailed` adds per-feature status |
| `catia_check_part` | Features in error or deactivated, pending update, solid volume per body |
| `catia_capture_view` | Picture of the 3D view returned as an MCP image (PNG, `max_px`); optional standard view/fit, camera restored |
| `catia_activate_document` | Make another open document (with its own window) the active one |

### Measurement Tools (7)
| Tool | Description |
|------|-------------|
| `catia_measure_distance` | Measure distance between elements |
| `catia_measure_angle` | Angle between planar faces, straight edges, planes or lines |
| `catia_get_inertia` | Volume, area, mass, center of gravity |
| `catia_get_bounding_box` | Bounding box from a vertex sweep of the final shape |
| `catia_get_parameters` | Parameters with type, value, display text; `filter`, `limit` |
| `catia_set_parameter` | Modify a parameter value |
| `catia_update_part` | Force rebuild |

### Export Tools (4)
| Tool | Description |
|------|-------------|
| `catia_export` | Export to STEP/IGES/STL/3DXML/VRML |
| `catia_screenshot` | Capture 3D view to image |
| `catia_set_view` | Set view orientation |
| `catia_fit_all` | Fit all in view |

### Drafting Tools (11) — experimental
| Tool | Description |
|------|-------------|
| `catia_new_drawing` | Create a Drawing document (CATDrawing) |
| `catia_drawing_add_view` | Add a generative view of a part or a single body: xy/yz/zx projection, isometric, or face-driven (projected on a chosen planar face), with in-plane rotation |
| `catia_drawing_projection_view` | Right/left/top/bottom/rear projection of an existing view |
| `catia_drawing_section_view` | Section view or section cut along a polyline profile |
| `catia_drawing_detail_view` | Circular detail view of a region |
| `catia_drawing_add_text` | Text annotation in a view (Background View for title blocks) |
| `catia_drawing_add_table` | Table with optional cell contents (title blocks, revision tables, BOM) |
| `catia_drawing_generate_dimensions` | Generate associative dimensions from the part's 3D sketch constraints (the only route to dimension generated geometry in V5) |
| `catia_drawing_list_dimensions` | List a view's dimensions with values and status |
| `catia_drawing_list_view_geometry` | List a view's manually drawn 2D geometry (generated curves are not exposed by CATIA) |
| `catia_drawing_add_dimension` | Add a dimension between manually drawn 2D elements |

### Knowledgeware Tools (5)
| Tool | Description |
|------|-------------|
| `catia_create_parameter` | Create or set a user parameter (length, angle, real, integer, string, boolean) |
| `catia_set_formula` | Create or update a formula driving a parameter |
| `catia_list_relations` | List formulas, design tables, rules and checks |
| `catia_delete_relation` | Delete a relation by name |
| `catia_create_design_table` | Create a design table from a sheet and associate parameters |

### Kinematics Tools (4)

Requires the **DMU Kinematics license**. Live-verified on V5-6R2020 (B30).

| Tool | Purpose | Preconditions |
|---|---|---|
| `catia_kin_create_revolute_joint` | Create a revolute joint between two components, with an optional angle command | Both parts contain the same standalone wireframe axis line in a geometrical set (for example `KinGeo/Line.1`), normal to the chosen origin plane. Sketch-embedded elements are rejected by CATIA |
| `catia_kin_create_prismatic_joint` | Create a prismatic joint between two components, with an optional length command (`CATKinLengthCmd`) | Both parts contain the same standalone wireframe axis line in a geometrical set (for example `KinGeo/Line.1`), lying in (or parallel to) the chosen origin plane. Sketch-embedded elements are rejected by CATIA |
| `catia_kin_get_mechanism_info` | List mechanisms, joints, commands, degrees of freedom and the fixed part | An assembly with DMU mechanisms. Read-only |
| `catia_kin_drive_mechanism` | Drive the mechanism to a target angle (deg) or length (mm) and return the read-back value | Exactly one command in the mechanism |

![Mechanism driven to 90 degrees](docs/images/kinematics_assembly_90deg.png)

### Diagnostics (1)
| Tool | Description |
|------|-------------|
| `catia_diagnose` | Report CATIA version/release/SP and probe which automation APIs this installation exposes. Run it first when tools fail with UNSUPPORTED_CAPABILITY, and paste its output in compatibility reports |

## Troubleshooting

### Structured tool errors and cancellation

Errors returned by the server boundary for all tools now set MCP
`isError=true` and include `structuredContent` with `ok=false`, `code`,
`message`, `operation_id`, `tool`, `data`, `effects`, `diagnostics`, `warnings`
and `recovery`. The text content contains the same JSON. Clients should inspect
`isError` and the error code rather than matching a plain-text error phrase.
Successful text responses and input schemas remain unchanged.

An ordinary exception, including `ValueError`, does not block the next call.
Cancelling a request does not cancel its COM operation: the STA worker finishes
that operation before running queued calls. Cancellation does not prove rollback.
A modal dialog can still block the worker; resolve it in CATIA before continuing.
See [runtime behavior and recovery](docs/server-runtime.md).

### "AttributeError" on methods that should exist (AddNewPad, etc.)
A stale pywin32 COM cache is the most common cause, confirmed in the field:
methods that genuinely exist stop resolving. Delete the generated bindings
cache and restart the server:
```
%LOCALAPPDATA%\Temp\gen_py\        (or %TEMP%\gen_py\)
```
Close CATIA and the MCP server first, delete the whole `gen_py` folder, then
restart. Run `catia_diagnose` to verify which APIs resolve afterwards.

### "pywin32 is not installed"
```bash
pip install pywin32
```
This server requires Windows. It will not work on macOS or Linux.

### "Failed to connect to CATIA V5"
1. Make sure CATIA V5 is running
2. Register CATIA as COM server: navigate to `C:\Program Files\Dassault Systemes\B<version>\<os>\code\bin\` and run `cnext.exe /regserver`
3. Check that no modal dialog is blocking CATIA

### "No active document"
Create or open a document first using `catia_new_part` or `catia_open_document`.

### COM ByRef array limitations
Some measurement methods may not work with late binding. If you encounter issues, try using `pycatia` as an alternative backend (contribution welcome).

## Contributing

This project is open-source. See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines. Contributions welcome:

- **Drafting** extras: frames and title-block generators, BOM automation
- **pycatia backend** as alternative to raw win32com
- **Tests** with COM mocking
- **3DEXPERIENCE** CATIA support

## Services and support

The server is free and MIT licensed. If your company runs CATIA V5 and
wants to go further, the maintainer is available for paid work:

- **Custom tools**: new MCP tools for your workflows (drawing frames and
  title blocks, BOM automation, Knowledgeware templates, batch exports).
- **Macro modernization**: turning legacy VBA/CATScript macros into
  agent-callable tools, or auditing them before migration.
- **Pilot and training**: a one-day workshop on agent-driven CATIA
  automation, followed by a pilot on one of your real parts.
- **Priority support**: a dedicated channel and response times for teams
  running the server in production.

Contact: open a discussion on GitHub, join the
[Discord](https://discord.gg/S6Yq6kFaa), or reach the maintainer on
[LinkedIn](https://www.linkedin.com/in/adam-m-hamdi/). Sponsorship
through GitHub Sponsors keeps the free version maintained.

## License

MIT

## Credits

Inspired by:
- [SolidWorks-MCP](https://github.com/Sam-Of-The-Arth/SolidWorks-MCP)
- [freecad-mcp](https://github.com/contextform/freecad-mcp)
- [abaqus-mcp-server](https://github.com/jianzhichun/abaqus-mcp-server)
- [pycatia](https://github.com/evereux/pycatia)
