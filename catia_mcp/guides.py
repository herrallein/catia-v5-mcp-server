"""MCP resources and prompts: guides an agent can pull in on demand.

The server instructions stay short; the longer recipes and the release
limits live here as resources (attach with @ in Claude Code) and as prompts
(slash commands that start a complete, verified workflow).
"""

from __future__ import annotations

from typing import Any

from mcp.types import (
    GetPromptResult,
    Prompt,
    PromptArgument,
    PromptMessage,
    TextContent,
)

WORKFLOWS_URI = "catia://guide/workflows"
LIMITS_URI = "catia://guide/v5r20-limits"
TREE_URI = "catia://active/tree"

WORKFLOWS = """\
# CATIA workflows for agents

All tools work on the ACTIVE document. Lengths mm, angles degrees, mass kg.
Learn names with catia_get_tree before acting; verify after every change.

## Part (solid)
1. catia_new_part(name) - a new part, its PartBody is in work.
2. catia_create_sketch(plane) - plane "xy" / "yz" / "zx", a plane name from
   catia_gsd_plane_offset, or a planar face "Face.N" (to build on the solid).
   On "yz" the sketch H axis is Y and V is Z; on "zx" H is Z and V is X.
3. catia_sketch_rectangle / catia_sketch_circle / catia_sketch_line ... -
   each answers with geometry_index; catia_sketch_constraint fixes sizes.
4. catia_close_sketch - names the sketch; an unsolvable sketch is refused
   with the constraints that are not satisfied.
5. catia_pad / catia_pocket / catia_shaft / catia_groove / catia_hole, or
   catia_rib / catia_slot (profile sketch + centre-curve sketch). Feature
   tools answer with JSON: data.created, data.volume_mm3 before/after,
   data.no_effect, warnings.
6. Dress-up: catia_list_edges(curve="line", direction="z") or
   catia_list_faces(normal="+z") to pick Edge.N / Face.N, then catia_fillet,
   catia_chamfer, catia_shell, catia_draft. Names are renumbered after each
   geometry change: list again before reusing one.
7. Verify: catia_check_part (healthy, features in error), catia_get_inertia
   (volume_mm3), catia_get_bounding_box, catia_capture_view (look at it).
8. A wrong step: catia_undo_last removes this session's own newest
   creations; catia_delete_feature removes a named feature.

## Surfaces (GSD)
catia_gsd_create_geoset, then points, lines, planes, splines, circles; then
catia_gsd_extrude / catia_gsd_revolve / catia_gsd_sweep /
catia_gsd_multi_section_surface / catia_gsd_fill; join, split, trim.
catia_gsd_thick_surface or catia_gsd_close_surface turns surfaces into a
solid in the active body. catia_gsd_list_elements gives the names.

## Assembly (product)
Model each part first as its own document (catia_new_part, sketch, pad ...),
then catia_new_product(name) and catia_add_component(document_name=
"Part.CATPart") for each; on V5R20 a part made with catia_add_new_part cannot
be activated, so it cannot get geometry. catia_add_component(file_path) adds a
saved file. catia_list_components (positions in mm),
catia_fix_constraint on the base, then catia_coincidence_constraint /
catia_offset_constraint / catia_angle_constraint between planar or linear
elements, catia_move_component for a relative move, catia_list_constraints
to check (status names). Kinematics: catia_kin_create_revolute_joint /
catia_kin_create_prismatic_joint (axis lines in a geometrical set of each
part), catia_kin_drive_mechanism, catia_kin_get_mechanism_info.

## Drawing
Keep the part open. catia_new_drawing, catia_drawing_add_view(part, plane
or Face.N) for the front view, catia_drawing_add_view(plane="isometric") for
an isometric view, catia_drawing_projection_view for the others,
catia_drawing_section_view, catia_drawing_detail_view. Dimensions of
generated geometry come only from 3D sketch constraints:
catia_drawing_generate_dimensions. Text and tables:
catia_drawing_add_text, catia_drawing_add_table. Check the result with
catia_get_tree(detailed=true): view_details gives each view's kind and axis.

## Parameters and formulas
catia_get_parameters (filter, limit), catia_create_parameter (new or set),
catia_set_parameter (an existing one; restored if the update fails),
catia_set_formula, catia_create_design_table, catia_list_relations.

## Files
Nothing is saved unless the user asks. catia_save_document and catia_export
refuse to overwrite an existing file unless overwrite=true. catia_screenshot
writes an image file; catia_capture_view only shows you the view.
"""

LIMITS = """\
# CATIA V5R20 limits found in the field

These were checked live on V5R20 SP0 through this server.

- Never measure an empty body: the measurement fails and every later
  measurement of that body fails too. Tools skip or refuse empty bodies.
- No material access through automation (GetMaterialOnPart and
  ApplyMaterialOnPart unreachable). catia_get_inertia reports the density
  CATIA used (material_density_kg_m3, 1000 without a material); pass a
  density to get a mass.
- A part loaded only as an assembly component cannot become the active
  document (NewWindow reopens the root product): catia_activate_document
  refuses it.
- Sketches.Add puts a sketch after the in-work object; the tools make the
  body in-work first so a sketch never lands in a geometrical set.
- CreateLine adds no corner constraints; catia_sketch_rectangle adds four
  coincidences itself. Sketch constraint status: 0 satisfied, 1 conflict.
  There is no whole-sketch "under/over constrained" state in the API.
- Generated projection curves in drawing views are not addressable:
  dimension them with catia_drawing_generate_dimensions.
- Arrays (points, planes, centres of gravity) are read through
  SystemService.Evaluate; this is transparent to the tools.
- There is no undo through COM: catia_undo_last deletes this session's own
  objects, and refuses when that would also delete a user's input.
- Kinematics needs the DMU Kinematics licence; joints made by hand are
  listed but not matched to component pairs.
- CATIA dialogs block automation: a call then ends with
  CATIA_BUSY_OR_BLOCKED; ask the user to close the dialog.
"""

RESOURCES = [
    {
        "uri": WORKFLOWS_URI,
        "name": "catia-workflows",
        "title": "CATIA workflows",
        "description": "Step-by-step tool recipes: part, surfaces, assembly, drawing, "
        "parameters, files.",
        "mimeType": "text/markdown",
    },
    {
        "uri": LIMITS_URI,
        "name": "catia-v5r20-limits",
        "title": "CATIA V5R20 limits",
        "description": "Automation limits of CATIA V5R20 found in live tests, and what the "
        "tools do about them.",
        "mimeType": "text/markdown",
    },
    {
        "uri": TREE_URI,
        "name": "catia-active-tree",
        "title": "Active CATIA document tree",
        "description": "The tree of the active CATIA document now (the catia_get_tree answer): "
        "bodies, features, sketches, geometrical sets, up-to-date state.",
        "mimeType": "application/json",
    },
]

STATIC_RESOURCES = {WORKFLOWS_URI: WORKFLOWS, LIMITS_URI: LIMITS}

# name -> (description, arguments, needs write tools, template)
_PROMPTS: dict[str, tuple[str, list[PromptArgument], bool, str]] = {
    "catia_model_part": (
        "Model a part in CATIA from a description and verify it (volume, health, picture).",
        [
            PromptArgument(
                name="description",
                description="What to model, with sizes in mm (e.g. '50x30x10 block, "
                "R2 fillets on the top edges, 8 mm through hole in the middle')",
                required=True,
            )
        ],
        True,
        """\
Model this part in CATIA V5: {description}

Work like this:
1. catia_list_documents and catia_get_tree to see what is open. Do not modify
   the user's documents: start a new part with catia_new_part.
2. Plan the features (sketch plane, profile, pad/pocket/shaft/hole, dress-ups)
   and the expected volume before calling tools.
3. Build step by step following the resource catia://guide/workflows. After
   each feature read data.volume_mm3 and warnings in the answer; if
   data.no_effect is true or a warning appears, fix it before going on
   (catia_undo_last removes your own last creation).
4. Pick Face.N / Edge.N names with catia_list_faces / catia_list_edges
   filters right before using them.
5. Finish with catia_check_part (must be healthy), catia_get_inertia,
   catia_get_bounding_box and catia_capture_view(view="isometric").
6. Report: the features made, final volume and bounding box, and anything that
   differs from the description. Do not save unless asked.
""",
    ),
    "catia_inspect_part": (
        "Inspect the active CATIA part without changing it: tree, health, mass "
        "properties, key faces, a picture.",
        [
            PromptArgument(
                name="focus",
                description="Optional question to answer (e.g. 'largest flat face area', "
                "'hole diameters')",
                required=False,
            )
        ],
        False,
        """\
Inspect the active CATIA part. Change nothing in the model.
Question to answer, if any: {focus}

1. catia_get_tree: bodies, features, sketches, whether it is up to date.
2. catia_check_part: features in error or deactivated, volume per body.
3. catia_get_inertia (volume, area, centre of gravity) and
   catia_get_bounding_box.
4. catia_list_faces / catia_list_edges with detail or filters for the faces and
   edges that matter (planar faces by normal, circular edges for holes);
   catia_get_element_info or catia_measure_distance / catia_measure_angle
   for exact values.
5. catia_capture_view(view="isometric") and look at the picture.
Report a short summary with numbers and units, then the answer to the question.
""",
    ),
    "catia_make_drawing": (
        "Make a drawing of the active CATIA part with standard views and dimensions.",
        [
            PromptArgument(
                name="views",
                description="Views to place (default: front, top, right, isometric)",
                required=False,
            )
        ],
        True,
        """\
Make a drawing of the part that is active now. Views: {views}

1. catia_get_tree to learn the part name; keep the part open.
2. catia_new_drawing, then catia_drawing_add_view for the front view and
   catia_drawing_projection_view for the other views.
3. Dimensions: generated geometry is dimensioned only from 3D sketch
   constraints (catia_drawing_generate_dimensions); add missing constraints
   on the part's sketches with catia_sketch_constraint only if the user agrees,
   since that changes the part.
4. catia_drawing_list_dimensions to check the values.
5. Report the views and dimensions made. Do not save unless asked.
""",
    ),
}

_DEFAULTS = {"focus": "(none: give the general summary)", "views": "front, top, right, isometric"}


def list_prompts(read_only: bool) -> list[Prompt]:
    return [
        Prompt(name=name, description=description, arguments=arguments)
        for name, (description, arguments, writes, _) in _PROMPTS.items()
        if not (read_only and writes)
    ]


def get_prompt(name: str, arguments: dict[str, str] | None, read_only: bool) -> GetPromptResult:
    if name not in _PROMPTS or (read_only and _PROMPTS[name][2]):
        raise ValueError(f"Unknown prompt: {name}")
    description, declared, _, template = _PROMPTS[name]
    values: dict[str, Any] = dict(_DEFAULTS)
    for argument in declared:
        value = ((arguments or {}).get(argument.name) or "").strip()
        if value:
            values[argument.name] = value
        elif argument.required:
            raise ValueError(f"Prompt {name} needs the argument '{argument.name}'")
    return GetPromptResult(
        description=description,
        messages=[
            PromptMessage(role="user", content=TextContent(type="text", text=template.format(**values)))
        ],
    )


def prompt_texts() -> list[str]:
    """Every prompt template, for checks of the tool names they mention."""
    return [template for (_, _, _, template) in _PROMPTS.values()]
