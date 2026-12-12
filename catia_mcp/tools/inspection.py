"""Read-only inspection tools an agent uses to see and verify its work.

Model tree, part health, a picture of the 3D view returned to the agent,
and switching the active document. None of them changes the model; the
view capture may move the camera and puts it back unless asked not to.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import struct
import tempfile
from typing import Any

from mcp.types import CallToolResult, ImageContent, TextContent

from catia_mcp.agent_meta import UnsupportedOperationError
from catia_mcp.connection import (
    CATIAConnection,
    body_has_no_solid,
    com_type_name,
    evaluate,
    resolve_in_work_body,
)
from catia_mcp.imaging import bmp_to_png
from catia_mcp.tools.export import STANDARD_VIEWS

logger = logging.getLogger("catia_mcp")

_VBS_VIEWPOINT = (
    "Function catia_mcp_viewpoint(v)\n"
    "    Dim o(2), s(2), u(2)\n"
    "    v.GetOrigin o\n"
    "    v.GetSightDirection s\n"
    "    v.GetUpDirection u\n"
    "    catia_mcp_viewpoint = Array(o(0), o(1), o(2), s(0), s(1), s(2),"
    " u(0), u(1), u(2), v.FieldOfView)\n"
    "End Function\n"
)


_VBS_PROJECTION = (
    "Function catia_mcp_projection(gb)\n"
    "    Dim a, b, c, d, e, f\n"
    "    gb.GetProjectionPlane a, b, c, d, e, f\n"
    "    catia_mcp_projection = Array(a, b, c, d, e, f)\n"
    "End Function\n"
)


def _sight_axis(plane: list[float]) -> str | None:
    """'+z', '-x' ... for a view whose normal (V1 x V2) is a part axis, else None."""
    a, b = plane[:3], plane[3:]
    normal = (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
    for i, axis in enumerate("xyz"):
        if abs(abs(normal[i]) - 1.0) < 1e-6:
            return ("+" if normal[i] > 0 else "-") + axis
    return None


def _flag(call: Any) -> bool | None:
    """Run a CATIA yes/no query; None when CATIA cannot answer."""
    try:
        return bool(call())
    except Exception:
        return None


def _extension(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


class _Budget:
    """Caps how many tree items one answer lists."""

    def __init__(self, limit: int) -> None:
        self.left = limit
        self.skipped = 0

    def take(self) -> bool:
        if self.left > 0:
            self.left -= 1
            return True
        self.skipped += 1
        return False


class InspectionTools:
    """Read-only views of the active document for an agent."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_get_tree",
                "description": (
                    "Overview of the ACTIVE document in one call. Part: bodies (the active one "
                    "marked) with their features and types, sketches, geometrical sets with "
                    "their elements, parameter count, whether the part is up to date. "
                    "Product: components (recursive). Drawing: sheets and views. Use it first "
                    "to learn names before calling other tools. detailed=true adds per-feature "
                    "status (up to date, deactivated) and the sketch each feature uses; on a "
                    "drawing, each view's kind (front, isometric, section, detail ...) and the "
                    "part axis it looks along (view_details), to check the views you made."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "detailed": {
                            "type": "boolean",
                            "description": "Add per-feature status and profile sketch (slower). Default false.",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 2000,
                            "description": "Most tree items listed (default 300); the answer says what was left out.",
                        },
                    },
                },
            },
            {
                "name": "catia_check_part",
                "description": (
                    "Health check of the active part: is it up to date, which features are in "
                    "error (CATIA could not compute them) or deactivated, and the solid volume "
                    "of each body. Call it after every change: a tool's success text does not "
                    "prove the model is healthy."
                ),
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "catia_capture_view",
                "description": (
                    "Take a picture of the active 3D window and return it to you as an image, "
                    "so you can look at the model. Optional standard view and fit; the "
                    "camera is put back afterwards unless keep_view=true. Nothing in the model "
                    "changes and no file is left behind (use catia_screenshot to save one)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "view": {
                            "type": "string",
                            "enum": sorted(STANDARD_VIEWS),
                            "description": "Standard view for the picture (CATIA Z-up); fits the model.",
                        },
                        "fit": {
                            "type": "boolean",
                            "description": "Fit everything in the window before the picture. Default false.",
                        },
                        "max_px": {
                            "type": "integer",
                            "minimum": 200,
                            "maximum": 2000,
                            "description": "Longest side of the returned image in pixels (default 1024).",
                        },
                        "keep_view": {
                            "type": "boolean",
                            "description": "Leave the camera where 'view'/'fit' put it. Default false.",
                        },
                    },
                },
            },
            {
                "name": "catia_activate_document",
                "description": (
                    "Make an open document that has its own window the active one, so that the "
                    "other tools work on it (names from catia_list_documents, e.g. "
                    "'Part2.CATPart'). A part loaded only as a component of an assembly has no "
                    "window and cannot be activated through automation on V5R20. The model "
                    "does not change."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Document name with extension, as catia_list_documents shows it",
                        },
                    },
                    "required": ["name"],
                },
            },
        ]

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str | CallToolResult:
        match tool_name:
            case "catia_get_tree":
                return self._get_tree(
                    bool(arguments.get("detailed", False)), int(arguments.get("limit", 300))
                )
            case "catia_check_part":
                return self._check_part()
            case "catia_capture_view":
                return self._capture_view(
                    arguments.get("view"),
                    bool(arguments.get("fit", False)),
                    int(arguments.get("max_px", 1024)),
                    bool(arguments.get("keep_view", False)),
                )
            case "catia_activate_document":
                return self._activate_document(arguments["name"])
            case _:
                raise ValueError(f"Unknown inspection tool: {tool_name}")

    # ── tree ──────────────────────────────────────────────────

    def _get_tree(self, detailed: bool, limit: int) -> str:
        doc = self.conn.active_document
        name = str(doc.Name)
        kind = _extension(name)
        budget = _Budget(limit)
        tree: dict[str, Any] = {"document": name}
        if kind == "catpart":
            tree["type"] = "CATPart"
            tree.update(self._part_tree(doc.Part, detailed, budget))
        elif kind == "catproduct":
            tree["type"] = "CATProduct"
            product = doc.Product
            tree["part_number"] = str(product.PartNumber)
            tree["components"] = self._components(product, budget, depth=0)
        elif kind == "catdrawing":
            tree["type"] = "CATDrawing"
            sheets = doc.Sheets
            tree["sheets"] = []
            for i in range(1, sheets.Count + 1):
                sheet = sheets.Item(i)
                views = sheet.Views
                entry: dict[str, Any] = {
                    "name": str(sheet.Name),
                    "views": [
                        str(views.Item(j).Name)
                        for j in range(1, views.Count + 1)
                        if budget.take()
                    ],
                }
                if detailed:
                    entry["view_details"] = self._view_details(views)
                tree["sheets"].append(entry)
        else:
            tree["type"] = kind.upper() or "unknown"
        if budget.skipped:
            tree["truncated"] = (
                f"{budget.skipped} more item(s) not listed; call again with a higher limit"
            )
        return json.dumps(tree, indent=2, ensure_ascii=False)

    _MAX_VIEW_DETAILS = 40

    def _view_details(self, views: Any) -> list[dict[str, Any]]:
        """Kind (CatViewType) and projection of every view except the sheet's
        main and background views."""
        from catia_mcp.tools.drawing import VIEW_KINDS

        details: list[dict[str, Any]] = []
        for j in range(1, views.Count + 1):
            if len(details) >= self._MAX_VIEW_DETAILS:
                details.append({"note": f"only the first {self._MAX_VIEW_DETAILS} views are listed"})
                break
            view = views.Item(j)
            try:
                code = int(view.ViewType)
            except Exception:
                code = None
            if code in (0, 13):
                continue  # background and main view
            item: dict[str, Any] = {
                "name": str(view.Name),
                "kind": VIEW_KINDS.get(code, f"type {code}"),
            }
            try:
                plane = [
                    round(float(v), 6)
                    for v in evaluate(
                        self.conn.app, _VBS_PROJECTION, 0, "catia_mcp_projection", [view.GenerativeBehavior]
                    )
                ]
                item["projection_plane"] = plane
                item["axis"] = _sight_axis(plane)
            except Exception:
                item["axis"] = None
            try:
                item["scale"] = float(view.Scale)
            except Exception:
                pass
            details.append(item)
        return details

    def _part_tree(self, part: Any, detailed: bool, budget: _Budget) -> dict[str, Any]:
        app = getattr(self.conn, "app", None)
        active = resolve_in_work_body(part)
        active_name = str(active.Name) if active is not None else None
        try:
            remembered = self.conn.get_active_part_body()
            active_name = str(remembered.Name)
        except Exception:
            pass
        out: dict[str, Any] = {
            "part_number": str(part.Parent.Product.PartNumber),
            # False after the tools' per-feature updates is a pending full update,
            # not an error: catia_check_part names features in error.
            "up_to_date": _flag(lambda: part.IsUpToDate(part)),
            "active_body": active_name,
        }
        bodies = []
        for i in range(1, part.Bodies.Count + 1):
            body = part.Bodies.Item(i)
            shapes = body.Shapes
            features = []
            for j in range(1, shapes.Count + 1):
                if not budget.take():
                    continue
                shape = shapes.Item(j)
                row: dict[str, Any] = {
                    "name": str(shape.Name),
                    "type": com_type_name(app, shape),
                }
                if detailed:
                    row["up_to_date"] = _flag(lambda s=shape: part.IsUpToDate(s))
                    row["deactivated"] = _flag(lambda s=shape: part.IsInactive(s))
                    try:
                        row["sketch"] = str(shape.Sketch.Name)
                    except Exception:
                        pass
                features.append(row)
            sketches = body.Sketches
            bodies.append({
                "name": str(body.Name),
                "active": str(body.Name) == active_name,
                "features": features,
                "sketches": [
                    str(sketches.Item(j).Name)
                    for j in range(1, sketches.Count + 1)
                    if budget.take()
                ],
            })
        out["bodies"] = bodies
        out["geometrical_sets"] = self._geosets(part.HybridBodies, app, budget)
        out["parameters_count"] = int(part.Parameters.Count)
        try:
            out["in_work_object"] = str(part.InWorkObject.Name)
        except Exception:
            pass
        return out

    def _geosets(self, collection: Any, app: Any, budget: _Budget, depth: int = 0) -> list:
        result = []
        for i in range(1, collection.Count + 1):
            geoset = collection.Item(i)
            shapes = geoset.HybridShapes
            entry: dict[str, Any] = {
                "name": str(geoset.Name),
                "elements": [
                    {"name": str(shape.Name), "type": com_type_name(app, shape)}
                    for shape in (shapes.Item(j) for j in range(1, shapes.Count + 1))
                    if budget.take()
                ],
            }
            try:
                sketches = geoset.HybridSketches
                names = [
                    str(sketches.Item(j).Name)
                    for j in range(1, sketches.Count + 1)
                    if budget.take()
                ]
                if names:
                    entry["sketches"] = names
            except Exception:
                pass
            if depth < 5:
                try:
                    nested = self._geosets(geoset.HybridBodies, app, budget, depth + 1)
                    if nested:
                        entry["geometrical_sets"] = nested
                except Exception:
                    pass
            result.append(entry)
        return result

    def _components(self, product: Any, budget: _Budget, depth: int) -> list:
        result = []
        products = product.Products
        for i in range(1, products.Count + 1):
            if not budget.take():
                continue
            comp = products.Item(i)
            entry: dict[str, Any] = {
                "name": str(comp.Name),
                "part_number": str(comp.PartNumber),
            }
            try:
                entry["document"] = str(comp.ReferenceProduct.Parent.Name)
            except Exception:
                pass
            if depth < 5:
                try:
                    children = self._components(comp, budget, depth + 1)
                    if children:
                        entry["components"] = children
                except Exception:
                    pass
            result.append(entry)
        return result

    # ── part health ───────────────────────────────────────────

    def _check_part(self) -> str:
        part = self.conn.get_active_part()
        app = getattr(self.conn, "app", None)
        in_error: list[dict[str, Any]] = []
        deactivated: list[str] = []
        bodies = []
        for i in range(1, part.Bodies.Count + 1):
            body = part.Bodies.Item(i)
            shapes = body.Shapes
            for j in range(1, shapes.Count + 1):
                shape = shapes.Item(j)
                if _flag(lambda s=shape: part.IsInactive(s)):
                    deactivated.append(str(shape.Name))
                    continue
                if _flag(lambda s=shape: part.IsUpToDate(s)) is False:
                    in_error.append({
                        "name": str(shape.Name),
                        "type": com_type_name(app, shape),
                        "body": str(body.Name),
                    })
            bodies.append({
                "name": str(body.Name),
                "features": int(shapes.Count),
                "volume_mm3": self._volume(part, body),
            })
        for geoset_name, geoset_shape in self._all_hybrid_shapes(part.HybridBodies):
            if _flag(lambda s=geoset_shape: part.IsUpToDate(s)) is False:
                in_error.append({
                    "name": str(geoset_shape.Name),
                    "type": com_type_name(app, geoset_shape),
                    "geometrical_set": geoset_name,
                })
        up_to_date = _flag(lambda: part.IsUpToDate(part))
        healthy = not in_error
        if healthy and up_to_date is False:
            # Tools update each new feature on its own (UpdateObject); the part
            # then reports a pending update although every feature is computed
            # (field-checked on V5R20). It clears with the next full update.
            summary = (
                "No feature is in error. The part has a pending update (CATIA's update "
                "mark): every feature is computed, only the full-part update has not run."
            )
        elif healthy:
            summary = "The part is up to date and no feature is in error."
        else:
            names = ", ".join(row["name"] for row in in_error) or "unknown features"
            summary = (
                f"NOT healthy: {names} not up to date (CATIA could not compute them, or "
                "their inputs changed since the last update). Run catia_update_part and "
                "check again; a feature still listed then is in error and needs its inputs "
                "fixed. Do not build on it."
            )
        if deactivated:
            summary += f" Deactivated: {', '.join(deactivated)}."
        return json.dumps(
            {
                "healthy": healthy,
                "summary": summary,
                "part_up_to_date": up_to_date,
                "features_in_error": in_error,
                "deactivated_features": deactivated,
                "bodies": bodies,
            },
            indent=2,
            ensure_ascii=False,
        )

    def _all_hybrid_shapes(self, collection: Any, depth: int = 0) -> list[tuple[str, Any]]:
        """(geometrical set name, shape) for every shape, nested sets included."""
        found = []
        for i in range(1, collection.Count + 1):
            geoset = collection.Item(i)
            shapes = geoset.HybridShapes
            name = str(geoset.Name)
            found.extend((name, shapes.Item(j)) for j in range(1, shapes.Count + 1))
            if depth < 5:
                try:
                    found.extend(self._all_hybrid_shapes(geoset.HybridBodies, depth + 1))
                except Exception:
                    pass
        return found

    def _volume(self, part: Any, body: Any) -> float | None:
        """Solid volume in mm3; an empty body is never measured (V5R20 bug)."""
        if body_has_no_solid(body):
            return 0.0
        try:
            spa = part.Parent.GetWorkbench("SPAWorkbench")
            measurable = spa.GetMeasurable(part.CreateReferenceFromObject(body))
            return round(float(measurable.Volume) * 1e9, 3)
        except Exception:
            return None

    # ── view capture ──────────────────────────────────────────

    def _capture_view(
        self, view: str | None, fit: bool, max_px: int, keep_view: bool
    ) -> CallToolResult:
        doc_name = str(self.conn.active_document.Name)
        viewer = self.conn.active_window.ActiveViewer
        viewpoint = None
        saved = None
        flat = False  # a drawing sheet: 2D window, fit only
        if view or fit:
            try:
                viewpoint = viewer.Viewpoint3D
            except Exception as error:
                if view or not doc_name.lower().endswith(".catdrawing"):
                    raise ValueError(
                        f"The active window of '{doc_name}' is not a 3D view, so 'view' does "
                        "not apply; call again without it (on a drawing, fit=true fits the "
                        "sheet)."
                    ) from error
                flat = True
            if not keep_view and not flat:
                saved = [
                    float(v)
                    for v in evaluate(
                        self.conn.app, _VBS_VIEWPOINT, 0, "catia_mcp_viewpoint", [viewpoint]
                    )
                ]
        handle, path = tempfile.mkstemp(prefix="catia_mcp_view_", suffix=".bmp")
        os.close(handle)
        os.remove(path)  # CATIA writes the file itself
        try:
            if view:
                spec = STANDARD_VIEWS[view]
                viewpoint.PutSightDirection(list(spec["sight"]))
                viewpoint.PutUpDirection(list(spec["up"]))
                viewer.Reframe()
            elif fit:
                viewer.Reframe()
            viewer.CaptureToFile(4, path)
            if not os.path.isfile(path) or os.path.getsize(path) == 0:
                raise RuntimeError("CATIA reported success but wrote no capture image.")
            with open(path, "rb") as fh:
                png = bmp_to_png(fh.read(), max_side=max_px)
        finally:
            if os.path.exists(path):
                os.remove(path)
            if saved is not None:
                try:
                    viewpoint.PutOrigin(saved[0:3])
                    viewpoint.PutSightDirection(saved[3:6])
                    viewpoint.PutUpDirection(saved[6:9])
                    viewpoint.FieldOfView = saved[9]
                    viewer.Update()
                except Exception:
                    # Never hide the capture error; the camera is only a view.
                    logger.exception("Could not put the camera back after a capture")
                    saved = None
        width, height = struct.unpack(">II", png[16:24])
        if flat:
            camera = "sheet fitted in its window (a 2D view is not put back)"
        elif saved is not None:
            camera = "camera put back"
        elif view or fit:
            camera = (
                "camera left on the new view" if keep_view
                else "camera could NOT be put back (see the log)"
            )
        else:
            camera = "camera unchanged"
        text = (
            f"View of '{doc_name}'{f' ({view})' if view else ''}: {width}x{height} px PNG, "
            f"{camera}. CATIA's colours: the model as displayed, selection highlights included."
        )
        return CallToolResult(
            content=[
                TextContent(type="text", text=text),
                ImageContent(
                    type="image",
                    data=base64.b64encode(png).decode("ascii"),
                    mimeType="image/png",
                ),
            ]
        )

    # ── document activation ───────────────────────────────────

    def _activate_document(self, name: str) -> str:
        app = self.conn.app
        docs = self.conn.documents
        try:
            doc = docs.Item(name)
        except Exception as error:
            names = [str(docs.Item(i).Name) for i in range(1, docs.Count + 1)]
            raise ValueError(
                f"No open document named '{name}'. Open documents: {', '.join(names)}."
            ) from error

        name = str(doc.Name)  # CATIA matches names case-insensitively

        def active() -> str:
            try:
                return str(app.ActiveDocument.Name)
            except Exception:
                return ""

        if active().lower() == name.lower():
            return f"'{name}' is already the active document."
        doc.Activate()
        if active().lower() == name.lower():
            return f"'{name}' is now the active document."
        # A part loaded only as an assembly component has no window: Activate
        # does nothing and NewWindow opens the root product again
        # (field-checked on V5R20), so this is a real limit, not a retry case.
        raise UnsupportedOperationError(
            f"CATIA did not make '{name}' the active document (still '{active()}'): it is "
            "most likely open only as a component of an assembly, which has no window of its "
            "own. Automation cannot activate it on V5R20. To give a part of an assembly "
            "geometry, model it as its own document (catia_new_part) and insert it with "
            "catia_add_component(document_name); or ask the user to open it in its own "
            "window (right-click > Open in New Window) and call again. Nothing changed."
        )
