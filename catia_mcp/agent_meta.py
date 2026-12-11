"""Agent-facing metadata: server instructions, tool annotations, error codes.

Everything an MCP client shows the model about the server lives here, so the
tool modules only describe their own inputs.
"""

from __future__ import annotations

import re
from typing import Any

from mcp.types import ToolAnnotations

STATUS_TOOL = "catia_status"

# Tools exposed in read-only mode: they inspect and measure, and never create,
# modify, save or export anything. catia_open_document is included because
# reading a model requires opening it; closing and saving are not.
READ_ONLY_TOOLS = frozenset(
    {
        STATUS_TOOL,
        "catia_connect",
        "catia_disconnect",
        "catia_diagnose",
        "catia_open_document",
        "catia_list_documents",
        "catia_get_active_document_info",
        "catia_get_parameters",
        "catia_get_inertia",
        "catia_get_bounding_box",
        "catia_get_element_info",
        "catia_measure_distance",
        "catia_list_features",
        "catia_list_bodies",
        "catia_list_faces",
        "catia_list_edges",
        "catia_list_relations",
        "catia_list_components",
        "catia_list_constraints",
        "catia_gsd_list_elements",
        "catia_sketch_get_geometry",
        "catia_drawing_list_view_geometry",
        "catia_kin_get_mechanism_info",
        "catia_get_tree",
        "catia_check_part",
        "catia_capture_view",
        "catia_activate_document",
        "catia_measure_angle",
    }
)

# Write tools that can remove or overwrite existing work (files on disk or
# model content the agent did not create in the same call).
DESTRUCTIVE_TOOLS = frozenset(
    {
        "catia_close_document",
        "catia_save_document",
        "catia_export",
        "catia_screenshot",
        "catia_delete_feature",
        "catia_undo_last",
        "catia_delete_relation",
        "catia_boolean_add",
        "catia_boolean_remove",
        "catia_boolean_intersect",
        "catia_boolean_assemble",
        "catia_boolean_union_trim",
        "catia_split_solid",
        "catia_gsd_split",
        "catia_gsd_trim",
        "catia_run_vbscript",
    }
)

# Read-only tools answer with structuredContent following OUTPUT_SCHEMA (the
# text content stays as it was). catia_capture_view answers with an image.
STRUCTURED_TOOLS = READ_ONLY_TOOLS - {"catia_capture_view"}

OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Result envelope: ok, code, message; the tool's answer is in data "
    "(a list answer is in data.items).",
    "properties": {
        "ok": {"type": "boolean"},
        "code": {"type": "string"},
        "operation_id": {"type": "string"},
        "tool": {"type": "string"},
        "message": {"type": "string"},
        "data": {"type": "object"},
        "effects": {"type": "object"},
        "diagnostics": {"type": "array"},
        "warnings": {"type": "array", "items": {"type": "string"}},
        "recovery": {"type": "object"},
    },
    "required": ["ok", "code", "tool", "message", "data"],
}

# Write tools whose repeated call with the same arguments leaves the same state.
IDEMPOTENT_TOOLS = frozenset(
    {
        "catia_set_parameter",
        "catia_update_part",
        "catia_set_view",
        "catia_fit_all",
        "catia_set_active_body",
        "catia_gsd_set_active_geoset",
        "catia_kin_drive_mechanism",
    }
)

INSTRUCTIONS = """\
CATIA V5 CAD automation over COM (field-tested on V5R20). Use these tools for CATIA parts, \
sketches, pads, pockets, fillets, holes, patterns, surfaces (GSD), assemblies (products), \
drawings, measurements (volume, mass, inertia, bounding box, distance), parameters, formulas \
and STEP/IGES/STL export.

Rules:
- Every tool works on the ACTIVE CATIA document (the window in front). Start with \
catia_get_tree (names, types, active body) and catia_list_documents; switch with \
catia_activate_document. The user must not switch CATIA windows while a tool runs.
- Part workflow: catia_new_part -> catia_create_sketch(plane: xy/yz/zx, a plane name or a \
planar Face.N) -> catia_sketch_* (they return geometry_index) -> catia_close_sketch -> \
catia_pad / catia_pocket / catia_shaft / catia_rib / catia_slot -> catia_fillet / \
catia_chamfer (edge_name=Edge.N) -> verify. Feature tools answer with JSON: data.created, \
data.volume_mm3 before/after, warnings.
- Verify every change instead of trusting the success text: catia_check_part (features in \
error), catia_capture_view (returns a picture you can look at), catia_get_inertia (volume, \
mass), catia_get_bounding_box, catia_get_element_info. A closed sketch is read with \
catia_sketch_get_geometry(sketch_name).
- Face.N, Edge.N and Vertex.N names come from catia_list_faces / catia_list_edges; with \
detail or a filter (e.g. normal="+z", curve="circle") they also give area, normal, length, \
radius. They are renumbered after every geometry change: list again before reusing a name.
- Units: lengths in mm, angles in degrees, mass in kg, density in kg/m3. Output keys name \
their unit (volume_mm3, mass_kg).
- catia_undo_last removes this session's own last creations (never the user's); \
catia_delete_feature removes a feature by name. Never save, close or \
overwrite the user's files unless asked; save/export refuse to overwrite an existing file \
unless overwrite=true.
- Recipes for parts, surfaces, assemblies and drawings: resource catia://guide/workflows; \
release limits: catia://guide/v5r20-limits.
- Failures return JSON with ok=false, code and message; read the message, it says what to \
do. CATIA_NOT_RUNNING: ask the user to start CATIA. CATIA_BUSY_OR_BLOCKED: a dialog may be \
open in CATIA; call catia_status and ask the user to close it; do not repeat the call \
blindly. READ_ONLY_MODE: the server was started with --read-only and only inspection tools \
exist. PROTECTED_DOCUMENT: the server only changes documents it created (the user's are \
protected); create a new document.
"""

STATUS_DEFINITION: dict[str, Any] = {
    "name": STATUS_TOOL,
    "description": (
        "Report the server state without touching CATIA: read-only mode, whether a CATIA "
        "call is running (which tool, for how long), queued calls and the call time limit. "
        "Use it after CATIA_BUSY_OR_BLOCKED or when a tool seems stuck."
    ),
    "inputSchema": {"type": "object", "properties": {}},
}

_WORDS = {"gsd": "GSD", "kin": "kinematics", "catia": "CATIA"}


def tool_title(name: str) -> str:
    words = name.removeprefix("catia_").split("_")
    words = [_WORDS.get(word, word) for word in words]
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def finalize_definition(definition: dict[str, Any]) -> dict[str, Any]:
    """Return a copy with a closed input schema, a title and annotations."""
    result = dict(definition)
    schema = dict(result["inputSchema"])
    schema.setdefault("additionalProperties", False)
    result["inputSchema"] = schema
    name = result["name"]
    result.setdefault("title", tool_title(name))
    read_only = name in READ_ONLY_TOOLS
    if name in STRUCTURED_TOOLS:
        result.setdefault("outputSchema", OUTPUT_SCHEMA)
    result["annotations"] = ToolAnnotations(
        readOnlyHint=read_only,
        destructiveHint=False if read_only else name in DESTRUCTIVE_TOOLS,
        idempotentHint=read_only or name in IDEMPOTENT_TOOLS,
        openWorldHint=False,
    )
    return result


class CATIANotRunningError(RuntimeError):
    """No CATIA instance is running and launching was not requested."""


class FeatureUpdateError(RuntimeError):
    """CATIA could not compute a feature the tool has just created."""


class UnsupportedOperationError(RuntimeError):
    """A field-checked limit of CATIA automation; the message says what to do instead."""


_BUILTIN_ATTRIBUTE_ERROR = re.compile(
    r"^'(NoneType|str|int|float|bool|dict|list|tuple|set|bytes)' object has no attribute"
)

_UNSUPPORTED = (
    "UNSUPPORTED_CAPABILITY in {tool}: the required CATIA automation API did not resolve "
    "({error}). The API may be absent from this CATIA release, or a stale pywin32 gen_py "
    "cache may be blocking resolution. Clearing caches cannot add an absent API. For a stale "
    "cache, close CATIA and the server, delete the %TEMP%\\gen_py folder, restart and retry "
    "once. A missing workbench licence can also lock methods. Run catia_diagnose for details."
)


def describe_com_error(error: BaseException) -> str:
    """Turn a pywintypes.com_error tuple into one readable sentence."""
    args = getattr(error, "args", ())
    hresult = args[0] if len(args) > 0 else None
    text = args[1] if len(args) > 1 else None
    excepinfo = args[2] if len(args) > 2 else None
    source = description = None
    if isinstance(excepinfo, tuple) and len(excepinfo) >= 3:
        source, description = excepinfo[1], excepinfo[2]
    main = (description or text or "COM call failed").strip()
    extra = []
    if source:
        extra.append(f"source {source}")
    if isinstance(hresult, int):
        extra.append(f"HRESULT 0x{hresult & 0xFFFFFFFF:08X}")
    return f"{main} [{', '.join(extra)}]" if extra else main


def is_com_error(error: BaseException) -> bool:
    return type(error).__name__ == "com_error"


def classify_error(error: BaseException, tool: str) -> tuple[str, str]:
    """Map an exception raised by a tool to (code, agent-facing message)."""
    if isinstance(error, CATIANotRunningError):
        return "CATIA_NOT_RUNNING", str(error)
    if isinstance(error, FeatureUpdateError):
        return "UPDATE_FAILED", str(error)
    if isinstance(error, UnsupportedOperationError):
        return "UNSUPPORTED_CAPABILITY", str(error)
    if isinstance(error, FileNotFoundError):
        return "FILE_NOT_FOUND", str(error)
    if isinstance(error, FileExistsError):
        return "FILE_EXISTS", str(error)
    if is_com_error(error):
        return "COM_ERROR", describe_com_error(error)
    if isinstance(error, AttributeError):
        if _BUILTIN_ATTRIBUTE_ERROR.match(str(error)):
            return "INTERNAL_ERROR", (
                f"Internal error in {tool}: {error}. This is a server bug, not a CATIA "
                "problem; the model may be partly changed. Check it with the list/measure "
                "tools before continuing."
            )
        return "UNSUPPORTED_CAPABILITY", _UNSUPPORTED.format(tool=tool, error=error)
    if isinstance(error, ValueError):
        return "INVALID_ARGUMENT", str(error)
    return "OPERATION_FAILED", str(error)
