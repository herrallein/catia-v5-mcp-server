# Changelog

All notable changes to this project are documented here.

## [Unreleased]

### Added
- **Faz 6**: `catia_get_tree(detailed=true)` on a drawing lists each view's
  kind (CatViewType: front, isometric, section, detail ...) and the part axis
  it looks along; `catia_get_element_info` measures tree-named elements such
  as GSD surfaces, curves and points (area, perimeter, length, centre);
  six harder evaluation tasks (surface, kinematics, sketch on a face, single
  edge fillet, undo, section view), `--repeat`, `--max-cost` and checks on
  the document the agent left active.

### Fixed (Faz 7)
- `catia_undo_last` leaves the edition of a sketch before deleting it: deleting a
  sketch still in edition made CATIA V5R20 show a modal "Error Cutting Data"
  dialog that locked the CATIA window until clicked (found after the Faz 6
  evaluation, reproduced live).
- The evaluation runner and the live suite leave sketch edition before closing
  their test parts, and scan CATIA's windows (new `catia_mcp/ui_check.py`): a
  dialog or a topmost balloon already on screen stops them before they start,
  one left after a task or scenario fails the run. Nothing is clicked.

### Fixed (Faz 6)
- `catia_drawing_add_view` removes its view again when defining it fails
  (no empty view is left on the sheet).
- `catia_drawing_list_view_geometry` answers `UNSUPPORTED_CAPABILITY` for a
  view with nothing drawn in it: V5R20 automation does not expose generated
  projection geometry (checked with GeometricElements and Selection.Search).
- `SystemService.Evaluate` could make another open document the active one
  (seen with `catia_capture_view` on an assembly whose parts are open in
  their own windows): every read tool now activates the previous document
  again and fails if it cannot (the opt-in `catia_run_vbscript` is left raw).
- `catia_rect_pattern` explains the bare `0x8000FFFF` CATIA answers for
  edges it cannot use as directions; other errors are passed on unchanged.
- Assembly constraints refuse `Face.N` / `Edge.N` / `Vertex.N` names with the
  origin-plane alternative instead of failing inside CATIA.
- `catia_get_element_info` refuses empty and wildcard names, labels a solid
  feature `solid` with its `volume_mm3`, and points to
  `catia_sketch_get_geometry` for sketches.
- The evaluation runner and the live suite ignore CATIA's own feature
  catalogs (`.CATfct`), which a fresh CATIA session loads with its first
  part or drawing.

- **Agent interface**: server instructions sent at initialization; a title
  and MCP annotations on every tool; closed input schemas
  (`additionalProperties: false`), so misspelt arguments are rejected.
- **`catia_status`** (read-only): running call, queue and limits, answered
  without touching COM.
- **Call time limit** `CATIA_MCP_CALL_TIMEOUT` (default 100 s):
  `CATIA_BUSY_OR_BLOCKED` instead of an endless wait; queued calls past the
  limit are dropped before they reach CATIA.
- **Error codes** `FILE_NOT_FOUND`, `FILE_EXISTS`, `CATIA_NOT_RUNNING`,
  `INTERNAL_ERROR`, `OPERATION_FAILED`; COM errors carry the CATIA
  description, source and HRESULT instead of a raw tuple.
- **`overwrite`** on save, export and screenshot; `launch` on
  `catia_connect`.
- **`scripts/live_suite.py`**: live regression run against CATIA through MCP
  on new unsaved documents.
- **`catia_get_element_info`** (read-only): area, centre and plane normal of
  a face, length and line direction or circle centre/radius/normal of an
  edge, point of a vertex, by `Face.N` / `Edge.N` / `Vertex.N`. Edge
  lengths are unit-checked against the curve's own points. Field-checked
  on V5R20 against hand values (planar 1699.04 mm2, hole wall 251.327 mm2,
  240-degree R10 arc 41.8879 mm).
- **Inspection tools** (read-only, also in `--read-only` mode):
  `catia_get_tree`, `catia_check_part`, `catia_capture_view` (returns the
  3D view to the agent as an MCP image; tools may now return a full
  `CallToolResult`), `catia_activate_document`, `catia_measure_angle`.
- `catia_sketch_get_geometry` reads a closed sketch by `sketch_name`, with
  coordinates, construction flags and constraints.
- `catia_list_faces` / `catia_list_edges`: `detail`, filters (`surface`,
  `normal`, `min_area_mm2`; `curve`, `direction`, `min_length_mm`) and
  `limit`; the answer is now an object with `total` and the list.
- `catia_get_parameters`: type, display text and `limit`;
  `catia_get_inertia`: `material_density_kg_m3`.
- **Agent evaluation (Faz 5)**: `evals/tasks.jsonl` (nine modelling tasks
  and three read-only inspection tasks, each with checks on the resulting
  model and the answer) and `evals/run_eval.py`, which runs them through
  `claude -p` with only this server and reports success, tool calls, tool
  errors, time and cost per task.
- **Found by the evaluation**: `catia_add_component(document_name)` inserts
  an open (also unsaved) Part/Product document, the way to assemble parts
  modelled in the same session on V5R20, where a part made with
  `catia_add_new_part` cannot be activated; `catia_drawing_add_view` takes
  `plane="isometric"` (`DefineIsometricView`); `catia_capture_view(fit=true)`
  fits a drawing sheet instead of refusing it.
- **`--protect-open-documents`** (`CATIA_MCP_PROTECT_OPEN_DOCUMENTS=1`):
  the server changes only documents it created; the user's documents, open
  before or opened later, are refused (`PROTECTED_DOCUMENT`), also as an
  assembly component and for `overwrite=true`; fails closed when the active
  document is unknown; excludes `--enable-script-tool`.
- **MCP surface (Faz 4)**: resources `catia://guide/workflows`,
  `catia://guide/v5r20-limits`, `catia://active/tree`; prompts
  `catia_model_part`, `catia_inspect_part` (the only one in read-only mode),
  `catia_make_drawing`; `outputSchema` and `structuredContent` on the
  read-only tools (text answers unchanged); "use X instead" pointers between
  overlapping tools (list features/tree, mirror/GSD symmetry,
  create/set parameter, screenshot/capture view, update/check part); opt-in
  `catia_run_vbscript` behind `--enable-script-tool` (never read-only); a
  test keeps README tool counts and every tool name the agent reads in
  instructions, guides, prompts and descriptions in step with the code.
  `catia_export` reports a PDF CATIA did not write as
  `UNSUPPORTED_CAPABILITY` (V5R20 writes none through automation).
- **Write workflow (Faz 3)**: `catia_rib`, `catia_slot`, `catia_undo_last`
  (removes this session's own creations, newest first; never the user's:
  it deletes only the recorded COM object, and refuses when CATIA would
  also take an input the session did not create, such as the sketch a pad
  consumed or the body of a Boolean, or when a feature made outside the
  session follows it; the record is cleared on reconnect and when a
  document is closed).
  Feature tools answer with a result block (`data.created`, `type`, `body`,
  `volume_mm3` before/after, `warnings`). `catia_create_sketch` accepts a
  GSD plane name or a planar `Face.N`; sketch drawing tools return the
  `geometry_index`; rectangles get corner coincidences; closing a sketch
  CATIA cannot solve names the conflicting constraints; feature tools run a
  full update after the feature so the part is not left flagged.
- New error class for field-checked automation limits
  (`UNSUPPORTED_CAPABILITY` with a specific message).

### Fixed
- A sketch created after a GSD tool went into the geometrical set (CATIA
  inserts after the in-work object) and could be mistaken by name for the
  body's sketch of the same name; it now always goes into the body.
- **Features CATIA cannot compute no longer report success** (pad, shaft,
  groove, hole, fillet, chamfer, mirror, shell, draft, thickness, split,
  Boolean): the broken feature is removed (Booleans stay, since deleting
  one also deletes the body it consumed) and the call fails with
  `UPDATE_FAILED`. Every one now states the solid volume before and after,
  and `FEATURE_NO_EFFECT` when it did not change.
- **Features used a stale sketch**: without `sketch_name`, pad, pocket,
  shaft, groove and hole now take the sketch `catia_close_sketch` closed
  last (unless a newer one was drawn by hand), not `Sketches.Item(Count)`,
  which is not the newest after deletions. `catia_create_sketch` reports
  the sketch name and no longer leaves an empty first try behind.
- **Assembly**: `catia_move_component` wrote a zero rotation matrix and
  collapsed the component; it now applies a relative `Move.Apply` (CATIA's
  column-major layout, live-checked). `catia_list_components` read every
  position as 0; positions and axes are read through VBScript.
  `catia_add_new_part` made a sub-product instead of a CATPart.
  `catia_add_component` checks the file and that a component was added.
  Assembly and kinematics tools refuse a CATPart as the active document.
- **`catia_new_part` / `catia_new_product` could not name the document**:
  the part number is set and read back.
- **Feature and constraint types** were always "unknown"; they come from
  CATIA's type name now.
- **The active body was lost** whenever a geometrical-set tool moved the
  in-work object: the body chosen last in each document is remembered.
- **Drawing `Face.N`** meant a different face than in `catia_list_faces`.
- **`catia_circ_pattern`** refused every part with a geometrical set; an
  axis through the origin now uses the origin plane (live-checked with a
  geometrical set present). Off-origin axes keep the old route and limit.
- **Kinematics joints** were reported as "already existing" when any joint
  of that type existed; idempotence is now per component pair made in the
  session, and other joints of the type are listed.
- **`catia_set_parameter`** left the part broken when CATIA could not
  rebuild: the old value is restored and the call fails.
- **`catia_get_active_document_info`** hid errors and called a Part a
  Product; **`catia_delete_feature`**, `catia_list_faces` and
  `catia_list_edges` reported failures as successes.
- **Views**: `catia_set_view` used a Y-up convention and a skewed isometric
  up vector; CATIA's Z-up views are used. The view is no longer refitted
  after every call, only for a part's first solid.
- **Descriptions**: symmetric pads and pockets extend the length on each
  side (2 x total, live-checked); a "closed" spline is closed with a line
  (V5R20 has no closed-spline call).
- **`catia_open_document` on a missing file** is refused before CATIA is
  called: on V5R20 `Documents.Open` on one stalled the COM worker past the
  client timeout. Existing files open exactly as before.
- **A pocket that removes no material no longer stays in the tree**: the
  `FEATURE_NO_EFFECT` pocket the call has just created is deleted. CATIA
  deletes the absorbed profile sketch with it (live-checked on V5R20); the
  result now says so instead of claiming the sketch was kept.
- **CATIA is no longer started by ordinary tool calls**: they attach to a
  running CATIA or return `CATIA_NOT_RUNNING`; read-only mode never starts it.
- **Save/export/screenshot could hang on CATIA's overwrite dialog**: file
  alerts are off during the write, existing targets need `overwrite=true`
  and are restored if the write fails. Saving a never-saved document asks
  for `file_path` instead of opening a dialog.
- **`catia_export` reported success for files that were never written**, and
  its schema refused `stp`, `igs`, `cgr` and `pdf` although they are handled.
- **`catia_screenshot`** wrote `.jpg` for a `.png` request and reported a
  size it never applied; `.png` is now converted from a BMP capture, and the
  result states the real pixel size.
- **`catia_kin_drive_mechanism` schema** had `anyOf` at the top level, which
  the Claude API rejects for a whole tool list.
- **Inertia measurement left a measure object behind** when reading the
  matrix failed.
- Cached sketch and geometrical-set handles are dropped on disconnect or
  reconnect; the log moved out of the package folder and rotates.
- **Topology was enumerated on the last feature, not on the solid** (V5R20
  field test): after a fillet or pocket, `catia_list_faces` /
  `catia_list_edges`, `Face.N` / `Edge.N` resolution and the bounding box
  only saw the cells that feature owns (a filleted, pocketed box: 1 face,
  0 vertices). Cells are now enumerated on the active body, with the
  sketch wire cells the body search also returns filtered out
  (selection Type `...MonoDim...`). Field-checked on V5R20: box 6/12/8,
  box with four R2 vertical fillets 10 faces / 24 edges / 16 vertices.
- **`catia_get_bounding_box` missed curved extents**: the vertex sweep is
  completed with the exact axis extremes of circular edges (centre,
  normal and points read through Measurable, nothing created in the
  model). A boss crossing a box face now reports x = 65 instead of a
  0 x 17.3 x 10 box. Other curves are sampled and the result carries an
  `exact` flag.
- **`catia_get_inertia` reported the inertia matrix as all zeros**: terms of
  a hand-sized part (~1e-6 kg.m2) were rounded to 4 decimals. Values now
  keep 6 significant digits, are also given in kg.mm2 (50 x 30 x 10 mm box
  at 1000 kg/m3: 1.25 / 3.25 / 4.25 kg.mm2, matching m(b2+c2)/12), and are
  rescaled when a density is passed. The SPAWorkbench Inertia measure
  object the call appends is removed again.
- **`catia_measure_distance` failed on sketches and bodies** (`The method
  GetMinimumDistance failed` on V5R20): when SPA rejects a whole object,
  the distance is the minimum over its topology cells (faces, else
  edges, else vertices), and the result says so. `Vertex.N` is accepted.
- **`catia_measure_distance` was 1000 times too large** (field report on
  V5-6R2020, #22): `GetMinimumDistance` returns the document length unit,
  like `GetCOG`, not metres. Faces 35 mm apart are now reported as 35 mm.
- **Assembly element constraints failed in `AddBiEltCst`** on V5-6R2020
  (#22): references are now resolved from the root `ReferenceProduct`, the
  route already verified for DMU joints. Awaiting live confirmation.
- `catia_diagnose` no longer warns that the bounding box and inertia tools
  will fail when `Measurable.GetBoundingBox`/`GetInertia` are absent: those
  tools never call them.
- **Features were always created in PartBody**: `get_active_part_body`
  now returns the body that is in work, whether the in-work object is a
  body, a feature or a sketch inside it; a geometrical set still falls back
  to PartBody. Live-verified on V5-6R2020 (B30): a pad lands in `Body.2`
  when it is in work. Contributed by @vigneshwarvignesh0-commits in #17.
- **Assembly constraints ignored their geometry elements** (field report on
  V5R21, #18): `catia_coincidence_constraint` accepted `element1`/`element2`
  but passed the whole components, locking them together, and used wrong
  CatConstraintType codes for coincidence and angle. Coincidence, offset and
  angle now resolve one named element on each component through
  `CreateReferenceFromName("<Root>/<Instance>/!<element>")`, use the On (2),
  Distance (1) and Angle (6) codes, require both elements, and report a
  failed assembly update. A hinge can now be assembled as two coincident
  axis lines. Awaiting live confirmation.
- **Sketch constraints could not target line end points** (#18):
  `catia_sketch_constraint` gains `endpoint_1`/`endpoint_2` (`start`/`end`),
  resolved through `StartPoint`/`EndPoint`, so two line ends can be joined
  and closed linkage loops become expressible. Awaiting live confirmation.
- Part Design, field evidence on V5-6R2020 (B30), signatures checked against
  the B30 type libraries:
  - Shaft/Groove set `RevoluteAxis` from the sketch's `AbsoluteAxis.VDirection`
    (a drawn-line axis raises E_FAIL; wrapping the sketch raises
    DISP_E_BADTYPE) and assign `FirstAngle` through the parameter object,
    because direct property PUTs fail on factory-returned objects under
    dynamic dispatch.
  - Hole threading is applied AFTER the hole materializes, with
    `ThreadingMode = 0` (B30 type libraries: 0 = threaded, 1 = smooth;
    threading before the first update breaks the rebuild).
  - Pad/Pocket/Hole/Shaft/Groove force the sketch's owning body in-work when
    the in-work object is a Geometrical Set (fresh documents fail with
    E_FAIL otherwise).
  - Pocket gains a `symmetric` option (`IsSymmetric`, mirrored extent).
  - SPA `Measurable` scalars are re-dispatched through
    `win32com.client.Dispatch`: on B30, late-bound dynamic dispatch reads
    `Volume`/`Area` as 0 (verified against exact primitive volumes, e.g. a
    sphere at 4/3*pi*R^3); the re-wrap is a no-op where the dispatch already
    carries type info.
- Sketcher: dimensional constraints set driving mode (`Mode = 0`) before
  `Dimension.Value`; `fix` sets `ReferenceType = 1` (fix in space);
  `OpenEdition()` returning `None` is retried once.

### Changed
- CATIA calls and connection cleanup run serially on one STA worker. Ordinary
  errors and client cancellations do not lock the server; queued calls run after
  the current operation completes. Cancellation does not cancel a COM call.
- Server-boundary errors for all 98 existing tools now return a structured envelope
  and MCP `isError=true`; successful text outputs and tool schemas are unchanged.
  `UNSUPPORTED_CAPABILITY` retains cache, release and workbench guidance.
- Require `mcp>=1.27.0,<2` for structured handler results and transport-close
  cancellation support; declare the directly imported `jsonschema>=4.20,<5`.
- Windows CI installs development dependencies and runs pytest regression tests.

### Runtime limits
- A CATIA modal dialog can block the worker and shutdown. Client cancellation
  does not prove model rollback or stop an in-flight COM call. Close the blocking
  dialog; if CATIA cannot recover, terminate CNEXT and restart the MCP process.

### Added
- **Solid split tool (111 tools total)**: added `catia_split_solid`
  (`ShapeFactory.AddNewSplit`, supporting origin planes and GSD planes/surfaces
  with `keep_side` mapped to `catPositiveSide` 0 / `catNegativeSide` 1 while
  restoring `InWorkObject` to the active body).
- **Part Design Body management and Boolean tools (110 tools total)**:
  added `catia_create_body`, `catia_set_active_body`, `catia_list_bodies`
  (also exposed in read-only mode), and `catia_boolean_add`,
  `catia_boolean_remove`, `catia_boolean_intersect`, `catia_boolean_assemble`,
  `catia_boolean_union_trim` targeting the specified or active body.
- **Prismatic joint support in DMU Kinematics (102 tools total)**:
  re-enabled `catia_kin_create_prismatic_joint` with the live-verified
  `[Line1, Line2, Plane1, Plane2]` reference order (axis line lying in the
  paired origin plane), optional `command_length_mm` (`CATKinLengthCmd`), and
  length/value support (`value` / `length_mm`) in `catia_kin_drive_mechanism`.
- **DMU Kinematics module (101 tools total)**: `catia_kin_create_revolute_joint`
  (with an optional angle command), `catia_kin_get_mechanism_info` and
  `catia_kin_drive_mechanism`, through `GetTechnologicalObject("Mechanisms")`.
  Live-verified on V5-6R2020 (B30): joint creation, inspection, driving at
  0, 45 and 90 degrees with read-back, idempotent repeat, and a clear
  rejection of sketch-embedded axis lines. Requires the DMU Kinematics
  license. Axis lines must be standalone wireframe in a geometrical set with
  the same path in both parts. A prismatic joint tool is implemented but not
  exposed: `AddJoint` rejects its references on B30. Contributed by
  @vigneshwarvignesh0-commits in #15.
- **Read-only mode** (`--read-only` or `CATIA_MCP_READ_ONLY=1`): exposes
  only the inspection and measurement tools (20); every other tool is hidden
  and refused with `READ_ONLY_MODE`. Meant for evaluations, audits and data
  extraction on models that must not change.
- `SECURITY.md` describing network behaviour, data flows, files written and
  the trust model, and `requirements-lock.txt`, the Windows dependency set
  pinned with SHA-256 hashes.
- **Remote access over Streamable HTTP**: `catia-mcp --http` serves the tools
  at `/mcp` so the agent can run on a Mac or another machine while CATIA runs
  on a Windows PC or a cloud workstation. Loopback-only by default; binding
  any other address requires a bearer token (`--token` or `CATIA_MCP_TOKEN`,
  `--new-token` generates one), compared in constant time, with DNS-rebinding
  protection on loopback. stdio stays the default and is unchanged. Setup for
  Claude Code, Cursor, VS Code and Claude Desktop in docs/remote-access.md.
- **Knowledgeware module (98 tools total)**: `catia_create_parameter`
  (lengths and angles valuated with explicit units), `catia_set_formula`
  (create or modify in place), `catia_list_relations`,
  `catia_delete_relation` and `catia_create_design_table` with column
  associations, through the documented Parameters/Relations interfaces.
  Derived from the knowledge module proposed in PR #3.
- **Drafting views and annotations (93 tools total)**:
  `catia_drawing_projection_view` (right/left/top/bottom/rear via
  DefineProjectionView with the documented CatProjViewType values),
  `catia_drawing_section_view` (section view or cut along a polyline
  profile via DefineSectionView), `catia_drawing_detail_view`
  (DefineCircularDetailView), `catia_drawing_add_text` (DrawingTexts.Add)
  and `catia_drawing_add_table` (DrawingTables.Add with cell filling and
  column widths, the building block for title blocks and BOMs). Signatures
  taken from the V5 automation reference; derived from the drafting work
  proposed in PR #3, rewritten to the project's conventions. Awaiting live
  validation.
- `catia_delete_feature`: delete a feature by name through the selection
  (from PR #2's proposal).
- **Dimensioning generative views the way CATIA actually allows it** (87
  tools total). A V5R20 live lab established that generated projection
  curves are never exposed to Automation (GeometricElements shows only
  the axis and manual 2D items), so `catia_drawing_generate_dimensions`
  implements the proven route: one associative dimension per supported 3D
  sketch constraint via DrawingSheet.GenerateDimensions, with the drawing
  activated first (otherwise CATIA silently does nothing) and a dimension
  count postcondition. `catia_drawing_list_dimensions` reports values and
  status (basic_2d vs 3d_driven). The manual tools are rescoped to
  Factory2D geometry and CatDimType codes corrected to the 0-based enum
  (radius = 5 verified live).
- `catia_drawing_add_view` gains face-driven projection (`face`: the view
  is projected on a planar face's own plane via Measurable.GetPlane and
  SetProjectionPlane with the two in-plane vectors, orientation-independent)
  and `angle` for in-plane rotation. Field-proven on a real industrial part.
- Shared `read_measurable_array` helper: array-filling Measurable methods
  (GetCOG, GetPoint, GetPlane) run inside CATIA via SystemService.Evaluate
  and return the array directly; coordinates come back in the document's
  length unit (mm), so center of gravity and bounding-box vertices are no
  longer scaled.
- **`catia_user_pattern`** (85 tools total): copies of a feature placed on
  the points of a sketch, via AddNewUserPattern + AddFeatureToLocatePositions.
  Field-validated on V5R20 (4 copies measured on their sketch points plus the seed).
- `catia_circ_pattern` takes `axis` (x/y/z) and `center`; the rotation axis
  Reference is minted from a GSD line in a throwaway donor document, the
  only route accepted on V5R20 (an in-document GSD line makes the call
  fail with 0x80020009). Validated: 4 bosses at radius 40 mm, 0/90/180/270.
- `catia_rect_pattern` defaults its directions to the origin planes
  (PlaneYZ -> X, PlaneZX -> Y), validated on a measured 2x2 grid; explicit
  edges remain available.
- `catia_drawing_add_view` takes `body_name` to draw a single body
  (validated with a control view on V5R20).
- `catia_close_sketch` reports the closed sketch's name so later tools can
  address it reliably.
- `catia_rect_pattern` accepts optional `dir1_edge`/`dir2_edge` ('Edge.N')
  to pin the pattern directions on real topology edges. Field-proven on
  V5R20: edge references from the selection are accepted as directions,
  and CATIA rejects two parallel directions, so two adjacent edges
  sharing a corner are required.
- **Drafting module (experimental, 84 tools total)**: `catia_new_drawing`
  creates a CATDrawing and `catia_drawing_add_view` projects an open Part
  as a generative front view (xy/yz/zx) on the active sheet, built from
  automation probes field-validated on CATIA V5R20 by contributor
  ESE3X. `catia_drawing_list_view_geometry` lists a view's manually drawn
  2D geometry and `catia_drawing_add_dimension` places dimensions between
  such elements via DrawingDimensions.Add (generated curves are not
  addressable, see the generate_dimensions entry above). Section views,
  text and tables followed (see the entry above).
- README repositioned as agent-agnostic: per-client MCP setup for Claude
  Desktop/Code, Cursor, Windsurf, Cline, VS Code and generic stdio hosts,
  plus release/CI/license badges.

### Fixed
- **Center of gravity and bounding-box coordinates were scaled by 1000**:
  GetCOG/GetPoint/GetPlane return coordinates in the document's length
  unit (mm, field-observed on V5R20 via GetPlane on a real part), unlike
  Area/Volume which are MKS. The 0.2.2 conversion multiplied them by
  1000; removed.

## [0.2.2] — 2026-10-04

### Added
- **`catia_diagnose` tool** (79 tools total): reports the exact CATIA
  version/release/service pack, the Python/pywin32 environment, and probes
  which automation APIs the installation resolves (ShapeFactory and
  HybridShapeFactory methods matching exactly what the real tools call,
  SPAWorkbench availability), with guidance notes. Motivated by a V5R20
  field report where Part Design feature creation was intermittently
  unavailable (root cause later identified: stale pywin32 cache).
- Compatibility notes section in the README (V5R20 and V5-6 2020 field
  reports).

- **`catia_list_faces` tool** (80 tools total) and canonical indexed names
  (`Edge.N` / `Face.N`) from `catia_list_edges`, feeding the new topology
  path of `catia_measure_distance`.

### Fixed
- **Part Design overhaul after an adversarial API audit (30 confirmed
  findings)**: fillet, chamfer, draft and thickness now target real
  Face.N/Edge.N references and honor their schema arguments (previously
  silently ignored); shell anchors on the face to remove per the
  documented 3-parameter signature; rectangular and circular patterns use
  the full 12-parameter signatures (they failed with
  DISP_E_BADPARAMCOUNT on every call, and circular counts now go in the
  angular slot); holes use AddNewHoleFromSketch, set Diameter.Value
  correctly and honor the type argument; mirror drops its dead
  feature_name argument. Center of gravity and the inertia matrix are
  now computed through SystemService.Evaluate because in/out safearrays
  do not marshal through late-bound COM (previous COG output was the
  caller's unmodified zeros), with inertia data from the SPAWorkbench
  Inertia object (Measurable.GetInertia does not exist); mass from the
  CATIA material is reported. The bounding box is computed from a vertex
  sweep (Measurable.GetBoundingBox does not exist in any V5 release) and
  states its exactness. Pocket honors an explicitly requested direction
  instead of silently flipping it. Arc sweeps crossing 0 degrees are
  normalized. HSO selection and sketch state are cleaned up on all error
  paths.
- **`catia_measure_distance` can now target faces and edges**: topology
  resolves via the final shape's HSO enumeration and the selection's
  Reference property (`CreateReferenceFromObject` rejects HSO topology
  cells, field-verified E_INVALIDARG). Awaiting live field confirmation.
- **`catia_sketch_constraint` never worked**: it passed raw geometry elements
  where the API requires Reference objects (DISP_E_TYPEMISMATCH on every
  call), and most CatConstraintType enum codes were wrong (only tangent was
  correct). Both fixed; constraint names are now returned for verification.
  Root-caused and validated on live CATIA by a V5R20 field test campaign.
- **`catia_sketch_arc` called a method that does not exist**: Factory2D has
  no CreateArc in any V5 release. Arcs are now created as open circles via
  CreateCircle with start/end parameters (field-validated fix).
- **`catia_pocket` could report success while removing no material**: the cut
  side was never established. Orientation is now set explicitly, the body
  volume is measured before/after, the direction is flipped automatically
  when nothing was removed, and the result message states the measured
  effect (or FEATURE_NO_EFFECT honestly). Field-validated: 10x10x5 pocket
  removes exactly 500 mm3.
- **`catia_close_sketch` lost track of open sketches across server
  restarts**: it now re-adopts the document's in-work sketch instead of
  failing while CATIA visibly holds a sketch open.
- Missing COM APIs now return a clear `UNSUPPORTED_CAPABILITY` message
  naming the likely causes instead of a raw AttributeError. Field testing
  on V5R20 identified a stale pywin32 `gen_py` cache as the most common
  cause (methods that exist stop resolving); the error message, the
  diagnostics notes and a new Troubleshooting entry now point to clearing
  it first. V5R20 is confirmed running the full core workflow (part,
  sketch, pad) once the cache is cleared.
- Measurement tools obtain SPAWorkbench from the active document first:
  `GetWorkbench` is a Document method in the V5 automation model, not an
  Application method.

## [0.2.1] — 2026-10-02

### Fixed
- **All measurement tools returned MKS values mislabeled as mm**: CATIA V5's
  SPAWorkbench Measurable API returns meters/m2/m3 regardless of display
  units, so `catia_get_inertia`, `catia_get_bounding_box` and
  `catia_measure_distance` were off by factors of 1 000 to 1 000 000 000
  (volume), and the derived mass was wrong by 1e9. All measurement results
  are now converted to mm-based units at the server boundary; the inertia
  matrix is explicitly labeled `inertia_matrix_kg_m2`. Feature creation
  (pads, sketches, holes) was always genuinely in mm and is unchanged.
  Reported by a user via LinkedIn after real-model testing.

## [0.2.0] — 2026-08-20

### Added
- **Generative Shape Design (GSD) module** — 24 new wireframe/surface tools
  (geometrical sets, 3D points/lines/planes/splines/circles, multi-sections
  surface, sweep, extrude, revolve, fill, blend, offset, join, split, trim,
  symmetry, ThickSurface/CloseSurface), bringing the server to **78 tools**.
  Contributed by @gaoflow in #4, runtime-tested against a live CATIA V5
  instance (30/30 smoke tests).
- GSD smoke test script (`scripts/gsd_smoke_test.py`).
- CI workflow running the offline test suite on Windows (Python 3.10/3.12).

### Fixed
- **All 14 Part Design tools raised `AttributeError`**: `Body` has no
  `ShapeFactory` in the CATIA V5 automation model — now uses
  `part.ShapeFactory`. Reported in #1 by @wuqing8577-netizen, fixed via #4
  (also proposed in #2 by @amirhossein199741).
- `Application.ActiveEditor` does not exist in CATIA V5 — view refresh,
  screenshot, set-view and fit-all now go through `ActiveWindow.ActiveViewer`
  (#4).
- Screenshots: CATIA V5 cannot capture PNG; the format is now chosen from the
  file extension (JPEG/BMP/TIFF) with a JPEG fallback for `.png` paths (#4).
- `pip install -e .` failed: invalid `build-backend` replaced with
  `setuptools.build_meta` (#4, also proposed in #2 and #5).
- Log file is written next to the package instead of the process working
  directory (which is `System32` when launched by Claude Desktop) (#4).
- `catia_new_part` / `catia_new_product` no longer crash when CATIA rejects
  the requested name (read-only `Part.Name` on some versions); the actual
  outcome is reported honestly. Contributed by @ewhenbula-svg in #5.
- **mcp SDK pinned to `<2`**: mcp 2.0.0 removed the low-level
  `Server.list_tools`/`call_tool` decorator API, breaking the server at
  startup on fresh installs.

## [0.1.0] — 2026-02-25

Initial release: 54 tools covering documents, 2D sketching, Part Design,
assembly, measurement, export and view control over CATIA V5 COM automation.
