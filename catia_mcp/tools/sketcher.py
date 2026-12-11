"""Sketcher tools for CATIA V5.

2D sketch creation and editing: lines, circles, rectangles, arcs, splines, constraints.
All dimensions are in millimeters. CATIA COM API uses millimeters natively.
"""

from __future__ import annotations

import json
from typing import Any

from catia_mcp.connection import CATIAConnection

# Plane name mapping
PLANE_MAP = {
    "xy": "PlaneXY",
    "yz": "PlaneYZ",
    "zx": "PlaneZX",
    "xz": "PlaneZX",  # alias
}


class SketcherTools:
    """Tools for 2D sketch operations in CATIA V5."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection
        self._active_sketch: Any | None = None
        self._active_factory: Any | None = None
        register = getattr(connection, "add_reset_listener", None)
        if register is not None:
            register(self._forget_handles)
        on_delete = getattr(connection, "add_delete_listener", None)
        if on_delete is not None:
            on_delete(self._forget_deleted)

    def _forget_deleted(self, names: set[str]) -> None:
        """catia_undo_last deleted objects: drop handles to a deleted sketch."""
        try:
            if self._active_sketch is not None and str(self._active_sketch.Name) in names:
                self._forget_handles()
        except Exception:
            self._forget_handles()
        last = getattr(self.conn, "last_closed_sketch", None)
        if last and last[1] in names:
            self.conn.last_closed_sketch = None

    def _forget_handles(self) -> None:
        """COM handles from an old CATIA session are dead after a reconnect."""
        self._active_sketch = None
        self._active_factory = None

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_create_sketch",
                "description": (
                    "Create a new 2D sketch and open it for editing: on an origin plane "
                    "(xy, yz, zx), a GSD plane by name ('Plane.1') or a planar face of the "
                    "solid ('Face.3' from catia_list_faces, e.g. normal='z' for the top) to "
                    "sketch on the part itself. Close it with catia_close_sketch before "
                    "creating 3D features. Sketch coordinates: on yz, H = Y and V = Z."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "plane": {
                            "type": "string",
                            "description": (
                                "'xy', 'yz', 'zx', a plane name ('Plane.1') or a planar "
                                "face 'Face.N' (default 'xy')"
                            ),
                            "default": "xy",
                        },
                    },
                },
            },
            {
                "name": "catia_close_sketch",
                "description": (
                    "Close the active sketch and return to Part Design. "
                    "Must be called after finishing sketch geometry before applying 3D features."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "catia_sketch_line",
                "description": (
                    "Draw a line in the active sketch from (x1, y1) to (x2, y2). "
                    "Coordinates in mm."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "x1": {"type": "number", "description": "Start X coordinate (mm)"},
                        "y1": {"type": "number", "description": "Start Y coordinate (mm)"},
                        "x2": {"type": "number", "description": "End X coordinate (mm)"},
                        "y2": {"type": "number", "description": "End Y coordinate (mm)"},
                    },
                    "required": ["x1", "y1", "x2", "y2"],
                },
            },
            {
                "name": "catia_sketch_rectangle",
                "description": (
                    "Draw a rectangle in the active sketch defined by two opposite corners. "
                    "Creates 4 lines forming a closed profile. Coordinates in mm."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "x1": {"type": "number", "description": "First corner X (mm)"},
                        "y1": {"type": "number", "description": "First corner Y (mm)"},
                        "x2": {"type": "number", "description": "Opposite corner X (mm)"},
                        "y2": {"type": "number", "description": "Opposite corner Y (mm)"},
                    },
                    "required": ["x1", "y1", "x2", "y2"],
                },
            },
            {
                "name": "catia_sketch_centered_rectangle",
                "description": (
                    "Draw a rectangle centered at (cx, cy) with given width and height. "
                    "Coordinates and dimensions in mm."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "cx": {"type": "number", "description": "Center X (mm)", "default": 0},
                        "cy": {"type": "number", "description": "Center Y (mm)", "default": 0},
                        "width": {"type": "number", "description": "Width in mm"},
                        "height": {"type": "number", "description": "Height in mm"},
                    },
                    "required": ["width", "height"],
                },
            },
            {
                "name": "catia_sketch_circle",
                "description": "Draw a circle in the active sketch. Coordinates and radius in mm.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "cx": {"type": "number", "description": "Center X (mm)", "default": 0},
                        "cy": {"type": "number", "description": "Center Y (mm)", "default": 0},
                        "radius": {"type": "number", "description": "Radius in mm"},
                    },
                    "required": ["radius"],
                },
            },
            {
                "name": "catia_sketch_arc",
                "description": (
                    "Draw a circular arc defined by center, radius, and start/end angles (degrees). "
                    "Angles are measured counter-clockwise from the positive X axis."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "cx": {"type": "number", "description": "Center X (mm)"},
                        "cy": {"type": "number", "description": "Center Y (mm)"},
                        "radius": {"type": "number", "description": "Radius (mm)"},
                        "start_angle": {"type": "number", "description": "Start angle (degrees)"},
                        "end_angle": {"type": "number", "description": "End angle (degrees)"},
                    },
                    "required": ["cx", "cy", "radius", "start_angle", "end_angle"],
                },
            },
            {
                "name": "catia_sketch_spline",
                "description": (
                    "Draw a spline through a list of control points. "
                    "Each point is [x, y] in mm."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "points": {
                            "type": "array",
                            "items": {
                                "type": "array",
                                "items": {"type": "number"},
                                "minItems": 2,
                                "maxItems": 2,
                            },
                            "description": "List of [x, y] control points in mm",
                            "minItems": 2,
                        },
                        "closed": {
                            "type": "boolean",
                            "description": (
                                "Close the profile with a straight line from the last point "
                                "back to the first (CATIA V5R20 has no closed-spline call). "
                                "Default false."
                            ),
                            "default": False,
                        },
                    },
                    "required": ["points"],
                },
            },
            {
                "name": "catia_sketch_point",
                "description": "Create a point in the active sketch. Coordinates in mm.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "x": {"type": "number", "description": "X coordinate (mm)"},
                        "y": {"type": "number", "description": "Y coordinate (mm)"},
                    },
                    "required": ["x", "y"],
                },
            },
            {
                "name": "catia_sketch_constraint",
                "description": (
                    "Add a dimensional constraint to the active sketch. "
                    "Supported types: distance, radius, angle, coincidence, tangent, "
                    "perpendicular, parallel, horizontal, vertical, fix."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "type": {
                            "type": "string",
                            "description": "Constraint type",
                            "enum": [
                                "distance", "radius", "angle",
                                "coincidence", "tangent", "perpendicular",
                                "parallel", "horizontal", "vertical", "fix",
                            ],
                        },
                        "value": {
                            "type": "number",
                            "description": "Constraint value (mm or degrees). Required for distance, radius, angle.",
                        },
                        "geometry_index_1": {
                            "type": "integer",
                            "description": "Index of first geometry element (1-based, from sketch geometry list)",
                        },
                        "geometry_index_2": {
                            "type": "integer",
                            "description": "Index of second geometry element (for relational constraints)",
                        },
                        "endpoint_1": {
                            "type": "string",
                            "enum": ["start", "end"],
                            "description": "Use the start or end point of element 1 (a line or arc) instead of the element itself. Needed to join two line ends with a coincidence, e.g. to close a linkage loop.",
                        },
                        "endpoint_2": {
                            "type": "string",
                            "enum": ["start", "end"],
                            "description": "Use the start or end point of element 2 instead of the element itself",
                        },
                    },
                    "required": ["type"],
                },
            },
            {
                "name": "catia_sketch_get_geometry",
                "description": (
                    "Read a sketch without opening it: every geometry element with its index "
                    "(the geometry_index of catia_sketch_constraint), type, coordinates in mm "
                    "(line ends, circle centre and radius, points) and construction flag, plus "
                    "its constraints. Without sketch_name it reads the sketch open for editing."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "sketch_name": {
                            "type": "string",
                            "description": "Sketch name from catia_get_tree, e.g. 'Sketch.2' (any body or geometrical set)",
                        },
                    },
                },
            },
        ]

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_create_sketch":
                return self._create_sketch(arguments.get("plane", "xy"))
            case "catia_close_sketch":
                return self._close_sketch()
            case "catia_sketch_line":
                return self._draw_line(
                    arguments["x1"], arguments["y1"],
                    arguments["x2"], arguments["y2"],
                )
            case "catia_sketch_rectangle":
                return self._draw_rectangle(
                    arguments["x1"], arguments["y1"],
                    arguments["x2"], arguments["y2"],
                )
            case "catia_sketch_centered_rectangle":
                return self._draw_centered_rectangle(
                    arguments.get("cx", 0), arguments.get("cy", 0),
                    arguments["width"], arguments["height"],
                )
            case "catia_sketch_circle":
                return self._draw_circle(
                    arguments.get("cx", 0), arguments.get("cy", 0),
                    arguments["radius"],
                )
            case "catia_sketch_arc":
                return self._draw_arc(
                    arguments["cx"], arguments["cy"], arguments["radius"],
                    arguments["start_angle"], arguments["end_angle"],
                )
            case "catia_sketch_spline":
                return self._draw_spline(
                    arguments["points"], arguments.get("closed", False),
                )
            case "catia_sketch_point":
                return self._draw_point(arguments["x"], arguments["y"])
            case "catia_sketch_constraint":
                return self._add_constraint(arguments)
            case "catia_sketch_get_geometry":
                return self._get_geometry(arguments.get("sketch_name"))
            case _:
                raise ValueError(f"Unknown sketcher tool: {tool_name}")

    def _ensure_sketch_open(self) -> None:
        if self._active_sketch is None:
            raise RuntimeError(
                "No active sketch. Use catia_create_sketch first to open a sketch."
            )

    def _create_sketch(self, plane: str = "xy") -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()

        # Get the reference plane: origin plane, GSD plane or planar face
        # (both field-checked on V5R20: a boss padded from a top-face sketch
        # added exactly pi*r^2*h).
        origin = part.OriginElements
        plane_key = plane.lower()
        if plane_key in PLANE_MAP:
            ref = part.CreateReferenceFromObject(getattr(origin, PLANE_MAP[plane_key]))
        else:
            from catia_mcp.tools.measurement import MeasurementTools

            try:
                ref = MeasurementTools(self.conn)._resolve_reference(part, plane)
            except Exception as error:
                raise ValueError(
                    f"Unknown plane '{plane}': use 'xy', 'yz', 'zx', a plane name from "
                    f"catia_get_tree or a planar face 'Face.N' ({error})."
                ) from error

        # Sketches.Add inserts the sketch where the in-work object is: after
        # any GSD tool that is a geometrical set, where the sketch got its
        # own 'Sketch.1' and was mistaken for the body's Sketch.1 by name
        # (field-checked on V5R20). Put it in the body.
        try:
            part.InWorkObject = body
        except Exception:
            pass
        sketches = body.Sketches
        sketch = sketches.Add(ref)

        # Open the sketch for editing. V5-6R2020: the first OpenEdition can
        # return None; close/recreate the sketch and retry once before
        # giving up.
        self._active_sketch = sketch
        self._sketch_part = part
        try:
            factory = sketch.OpenEdition()
        except Exception:
            factory = None
        if factory is None:
            try:
                sketch.CloseEdition()
            except Exception:
                pass
            self._delete_quietly(sketch)  # do not leave the empty first try in the tree
            self._active_sketch = None  # that handle is dead now
            sketch = sketches.Add(ref)
            factory = sketch.OpenEdition()
            if factory is None:
                raise RuntimeError(
                    f"Failed to open sketch edition: OpenEdition returned None twice "
                    f"('{sketch.Name}' stays empty in the tree; delete it with "
                    "catia_delete_feature)."
                )
            self._active_sketch = sketch
        self._active_factory = factory
        self.conn.record_created(part, sketch, "sketch")

        plane_names = {"xy": "XY plane", "yz": "YZ plane", "zx": "ZX plane", "xz": "ZX plane"}
        return (
            f"Sketch '{sketch.Name}' created on {plane_names.get(plane_key, repr(plane))} "
            "and open for geometry."
        )

    def _remember_closed(self, part: Any, sketch: Any, name: str) -> None:
        """Let pad/pocket/... without sketch_name use this sketch.

        Stored as (document name, sketch name, sketch count of its body):
        names survive a reconnect, and a later sketch made in CATIA by hand
        raises the count, so the feature tools fall back to the newest one.
        """
        try:
            count = int(sketch.Parent.Count)
            self.conn.last_closed_sketch = (str(part.Parent.Name), name, count)
        except Exception:
            self.conn.last_closed_sketch = None

    def _delete_quietly(self, obj: Any) -> None:
        try:
            selection = self.conn.hso
            selection.Clear()
            selection.Add(obj)
            selection.Delete()
            selection.Clear()
        except Exception:
            pass

    def _close_sketch(self) -> str:
        if self._active_sketch is None:
            # The cached handle does not survive a server restart while CATIA
            # keeps the sketch open in edition. Re-adopt the document's
            # in-work object when it looks like a sketch instead of failing.
            try:
                part = self.conn.get_active_part()
                candidate = part.InWorkObject
                getattr(candidate, "CloseEdition")
                self._active_sketch = candidate
            except Exception:
                pass
        self._ensure_sketch_open()
        sketch = self._active_sketch
        try:
            name = str(sketch.Name)
        except Exception:
            name = "sketch"
        try:
            sketch.CloseEdition()
            owner = getattr(self, "_sketch_part", None) or self.conn.get_active_part()
            try:
                owner.UpdateObject(sketch)
            except Exception as error:
                raise RuntimeError(
                    f"Sketch '{name}' is closed but CATIA cannot solve it ({error})."
                    + self._conflicts(sketch)
                    + " Remove the sketch with catia_undo_last (if this session made it) or "
                    "catia_delete_feature and draw it again with consistent constraints."
                ) from error
            self._remember_closed(owner, sketch, name)
        finally:
            # Clear cached state even when the close fails, so a broken
            # handle cannot poison subsequent calls.
            self._active_sketch = None
            self._active_factory = None
        self.conn.refresh_display()
        return (
            f"Sketch '{name}' closed. You can now apply Part Design features "
            "(pad, pocket, user pattern on its points, etc.)."
        )

    def _conflicts(self, sketch: Any) -> str:
        """Sentence naming constraints CATIA reports as not satisfied."""
        names = []
        try:
            csts = sketch.Constraints
            for i in range(1, csts.Count + 1):
                cst = csts.Item(i)
                try:
                    if int(cst.Status) != 0:
                        names.append(str(cst.Name))
                except Exception:
                    pass
        except Exception:
            return ""
        return f" Constraints not satisfied: {', '.join(names)}." if names else ""

    def _index_of(self, element: Any) -> int | None:
        """geometry_index of an element just created (its GeometricElements position)."""
        try:
            name = str(element.Name)
            geom = self._active_sketch.GeometricElements
            for i in range(geom.Count, 0, -1):
                if str(geom.Item(i).Name) == name:
                    return i
        except Exception:
            pass
        return None

    def _label(self, element: Any) -> str:
        index = self._index_of(element)
        try:
            name = str(element.Name)
        except Exception:
            name = "element"
        return f"'{name}'" + (f" (geometry_index {index})" if index is not None else "")

    def _draw_line(self, x1: float, y1: float, x2: float, y2: float) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory
        line = factory.CreateLine(x1, y1, x2, y2)
        return f"Line {self._label(line)} created from ({x1}, {y1}) to ({x2}, {y2}) mm"

    def _draw_rectangle(self, x1: float, y1: float, x2: float, y2: float) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory

        # Four lines; CreateLine gives each its own end points and no
        # constraints (field-checked on V5R20), so the corners are tied with
        # coincidence constraints: the profile stays closed when edited.
        lines = [
            factory.CreateLine(x1, y1, x2, y1),  # bottom
            factory.CreateLine(x2, y1, x2, y2),  # right
            factory.CreateLine(x2, y2, x1, y2),  # top
            factory.CreateLine(x1, y2, x1, y1),  # left
        ]
        tied = 0
        tie_error = ""
        try:
            part = getattr(self, "_sketch_part", None) or self.conn.get_active_part()
            constraints = self._active_sketch.Constraints
            for i, line in enumerate(lines):
                following = lines[(i + 1) % 4]
                constraints.AddBiEltCst(
                    self._CST_ON,
                    part.CreateReferenceFromObject(line.EndPoint),
                    part.CreateReferenceFromObject(following.StartPoint),
                )
                tied += 1
        except Exception as error:
            tie_error = str(error)
        labels = ", ".join(self._label(line) for line in lines)
        if tied == 4:
            corners = " Corners tied by 4 coincidence constraints."
        else:
            corners = (
                f" Only {tied} of 4 corners got a coincidence constraint ({tie_error}); the "
                "profile is closed but its corners can come apart when edited."
            )
        return (
            f"Rectangle created from ({x1}, {y1}) to ({x2}, {y2}) mm "
            f"[{abs(x2-x1):.1f} x {abs(y2-y1):.1f} mm]: bottom, right, top, left = "
            f"{labels}.{corners}"
        )

    def _draw_centered_rectangle(
        self, cx: float, cy: float, width: float, height: float
    ) -> str:
        hw, hh = width / 2, height / 2
        return self._draw_rectangle(cx - hw, cy - hh, cx + hw, cy + hh)

    def _draw_circle(self, cx: float, cy: float, radius: float) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory
        circle = factory.CreateClosedCircle(cx, cy, radius)
        return f"Circle {self._label(circle)} created at ({cx}, {cy}) with radius {radius} mm"

    def _draw_arc(
        self, cx: float, cy: float, radius: float,
        start_angle: float, end_angle: float,
    ) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory
        import math
        # Factory2D has no CreateArc in CATIA V5 (field-verified against the
        # R20 API reference). An arc is an open circle: CreateCircle takes
        # optional start/end parameters in radians that leave it open.
        start_rad = math.radians(start_angle)
        end_rad = math.radians(end_angle)
        # CreateCircle requires endParam strictly greater than startParam;
        # normalize sweeps that wrap past 0 degrees.
        while end_rad <= start_rad:
            end_rad += 2 * math.pi
        arc = factory.CreateCircle(cx, cy, radius, start_rad, end_rad)
        return (
            f"Arc {self._label(arc)} created at ({cx}, {cy}), radius={radius} mm, "
            f"from {start_angle}° to {end_angle}°"
        )

    def _draw_spline(self, points: list[list[float]], closed: bool = False) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory

        # Create a spline using control points
        # CATIA V5 Sketch.OpenEdition() returns a Factory2D
        # Factory2D.CreateSpline expects an array of 2D points
        spline_pts = []
        for pt in points:
            ctrl_pt = factory.CreatePoint(pt[0], pt[1])
            spline_pts.append(ctrl_pt)

        spline = factory.CreateSpline(spline_pts)

        closing = ""
        if closed:
            if len(points) < 3:
                raise ValueError("A closed spline profile needs at least 3 points.")
            # Factory2D has no CreateClosedSpline on V5R20 (field-checked):
            # close the profile with a straight segment.
            factory.CreateLine(points[-1][0], points[-1][1], points[0][0], points[0][1])
            closing = " (closed with a straight line from the last point to the first)"

        pts_str = ", ".join(f"({p[0]}, {p[1]})" for p in points)
        return f"Spline {self._label(spline)} created through {len(points)} points: {pts_str}{closing}"

    def _draw_point(self, x: float, y: float) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory
        point = factory.CreatePoint(x, y)
        # CreatePoint defaults to construction geometry, which user patterns
        # (AddFeatureToLocatePositions) ignore. Field-validated on V5R20.
        try:
            point.Construction = False
        except Exception:
            pass
        return f"Point {self._label(point)} created at ({x}, {y}) mm"

    # CatConstraintType values from the R20 automation reference
    # (MecModInterfaces, enum CatConstraintType): Reference=0, Distance=1,
    # On=2, Concentricity=3, Tangency=4, Length=5, Angle=6, PlanarAngle=7,
    # Parallelism=8, AxisParallelism=9, Horizontality=10, Perpendicularity=11,
    # AxisPerpendicularity=12, Verticality=13, Radius=14, Symmetry=15.
    _CST_REFERENCE = 0
    _CST_DISTANCE = 1
    _CST_ON = 2
    _CST_TANGENCY = 4
    _CST_LENGTH = 5
    _CST_ANGLE = 6
    _CST_PARALLELISM = 8
    _CST_HORIZONTALITY = 10
    _CST_PERPENDICULARITY = 11
    _CST_VERTICALITY = 13
    _CST_RADIUS = 14

    def _add_constraint(self, args: dict[str, Any]) -> str:
        self._ensure_sketch_open()
        sketch = self._active_sketch
        constraint_type = args["type"]
        value = args.get("value")
        idx1 = args.get("geometry_index_1")
        idx2 = args.get("geometry_index_2")

        constraints = sketch.Constraints
        geom = sketch.GeometricElements
        part = self.conn.get_active_part()

        # AddMonoEltCst/AddBiEltCst take Reference arguments; passing raw
        # geometry elements raises DISP_E_TYPEMISMATCH (field-verified).
        # Line and arc end points are not listed in GeometricElements, so
        # they are reached through the owning element (field report, V5R21).
        ep1, ep2 = args.get("endpoint_1"), args.get("endpoint_2")

        def _ref(index: int, endpoint: str | None = None) -> Any:
            element = geom.Item(index)
            if endpoint:
                attribute = "StartPoint" if endpoint == "start" else "EndPoint"
                try:
                    element = getattr(element, attribute)
                except Exception as error:
                    raise ValueError(
                        f"Element {index} ('{geom.Item(index).Name}') has no {endpoint} "
                        "point; 'endpoint' applies to lines and arcs."
                    ) from error
            return part.CreateReferenceFromObject(element)

        # Dimensional constraints (need a geometry reference + value)
        if constraint_type in ("distance", "radius", "angle"):
            if value is None:
                raise ValueError(f"Constraint type '{constraint_type}' requires a 'value' parameter.")
            if idx1 is None:
                raise ValueError(f"Constraint type '{constraint_type}' requires 'geometry_index_1'.")

            if constraint_type == "distance" and idx2 is not None:
                cst = constraints.AddBiEltCst(self._CST_DISTANCE, _ref(idx1, ep1), _ref(idx2, ep2))
            elif constraint_type == "distance":
                # A single-element distance is a length dimension in CATIA.
                cst = constraints.AddMonoEltCst(self._CST_LENGTH, _ref(idx1, ep1))
            elif constraint_type == "radius":
                cst = constraints.AddMonoEltCst(self._CST_RADIUS, _ref(idx1, ep1))
            else:  # angle
                if idx2 is None:
                    raise ValueError("Angle constraint requires 'geometry_index_2'.")
                cst = constraints.AddBiEltCst(self._CST_ANGLE, _ref(idx1, ep1), _ref(idx2, ep2))
            try:
                # V5-6R2020: dimensional constraints must be driving to take
                # the value (CatConstraintMode: driving = 0).
                cst.Mode = 0
            except Exception:
                pass
            cst.Dimension.Value = value

            unit = "deg" if constraint_type == "angle" else "mm"
            return f"{constraint_type.capitalize()} constraint '{cst.Name}' added: {value} {unit}"

        # Geometric constraints (no value needed)
        cst_type_map = {
            "coincidence": self._CST_ON,
            "tangent": self._CST_TANGENCY,
            "perpendicular": self._CST_PERPENDICULARITY,
            "parallel": self._CST_PARALLELISM,
            "horizontal": self._CST_HORIZONTALITY,
            "vertical": self._CST_VERTICALITY,
            "fix": self._CST_REFERENCE,
        }

        cst_code = cst_type_map.get(constraint_type)
        if cst_code is None:
            raise ValueError(f"Unknown constraint type: {constraint_type}")

        if constraint_type in ("horizontal", "vertical", "fix"):
            if idx1 is None:
                raise ValueError(f"Constraint '{constraint_type}' requires 'geometry_index_1'.")
            cst = constraints.AddMonoEltCst(cst_code, _ref(idx1, ep1))
            if constraint_type == "fix":
                try:
                    # Fix-in-space needs the reference type set explicitly
                    # (CatConstraintReferenceType: fix in space = 1).
                    cst.ReferenceType = 1
                except Exception:
                    pass
        else:
            if idx1 is None or idx2 is None:
                raise ValueError(
                    f"Constraint '{constraint_type}' requires both 'geometry_index_1' and 'geometry_index_2'."
                )
            cst = constraints.AddBiEltCst(cst_code, _ref(idx1, ep1), _ref(idx2, ep2))

        return f"{constraint_type.capitalize()} constraint '{cst.Name}' added"

    # Late binding cannot fill caller arrays (GetCoordinates, GetCenter);
    # VBScript through Evaluate can. Field-checked on V5R20 on a closed sketch.
    _VBS_GEOMETRY = (
        "Function catia_mcp_geo(e)\n"
        "    Dim t, c(1), a(1), b(1)\n"
        "    t = TypeName(e)\n"
        "    On Error Resume Next\n"
        "    Select Case t\n"
        "        Case \"Point2D\", \"ControlPoint2D\"\n"
        "            e.GetCoordinates c\n"
        "            catia_mcp_geo = Array(t, c(0), c(1))\n"
        "        Case \"Line2D\"\n"
        "            e.StartPoint.GetCoordinates a\n"
        "            e.EndPoint.GetCoordinates b\n"
        "            catia_mcp_geo = Array(t, a(0), a(1), b(0), b(1))\n"
        "        Case \"Circle2D\"\n"
        "            e.GetCenter c\n"
        "            catia_mcp_geo = Array(t, c(0), c(1), e.Radius)\n"
        "        Case Else\n"
        "            catia_mcp_geo = Array(t)\n"
        "    End Select\n"
        "    If Err.Number <> 0 Then catia_mcp_geo = Array(t)\n"
        "End Function\n"
    )
    _CST_NAMES = {
        0: "fix", 1: "distance", 2: "coincidence", 3: "concentricity", 4: "tangency",
        5: "length", 6: "angle", 7: "planar_angle", 8: "parallelism",
        9: "axis_parallelism", 10: "horizontality", 11: "perpendicularity",
        12: "axis_perpendicularity", 13: "verticality", 14: "radius", 15: "symmetry",
        16: "midpoint", 17: "equidistance", 18: "major_radius", 19: "minor_radius",
    }

    def _find_sketch(self, name: str) -> Any:
        part = self.conn.get_active_part()
        seen = []
        for i in range(1, part.Bodies.Count + 1):
            sketches = part.Bodies.Item(i).Sketches
            for j in range(1, sketches.Count + 1):
                sketch = sketches.Item(j)
                seen.append(str(sketch.Name))
                if str(sketch.Name) == name:
                    return sketch

        def in_geosets(collection: Any, depth: int = 0) -> Any:
            for i in range(1, collection.Count + 1):
                geoset = collection.Item(i)
                try:
                    sketches = geoset.HybridSketches
                    for j in range(1, sketches.Count + 1):
                        sketch = sketches.Item(j)
                        seen.append(str(sketch.Name))
                        if str(sketch.Name) == name:
                            return sketch
                except Exception:
                    pass
                if depth < 5:
                    found = in_geosets(geoset.HybridBodies, depth + 1)
                    if found is not None:
                        return found
            return None

        found = in_geosets(part.HybridBodies)
        if found is None:
            raise ValueError(
                f"No sketch named '{name}' in the active part. Sketches: "
                f"{', '.join(seen) or 'none'}."
            )
        return found

    def _is_open(self, sketch: Any) -> bool:
        if self._active_sketch is None:
            return False
        if sketch is self._active_sketch:
            return True
        try:
            return str(sketch.Name) == str(self._active_sketch.Name)
        except Exception:
            return False

    def _get_geometry(self, sketch_name: str | None = None) -> str:
        if sketch_name:
            sketch = self._find_sketch(sketch_name)
        elif self._active_sketch is not None:
            sketch = self._active_sketch
        else:
            raise ValueError(
                "No sketch is open for editing: pass sketch_name (names from catia_get_tree)."
            )
        app = self.conn.app
        geom = sketch.GeometricElements
        elements = []
        for i in range(1, geom.Count + 1):
            elem = geom.Item(i)
            info: dict[str, Any] = {"index": i, "name": str(elem.Name)}
            try:
                values = list(app.SystemService.Evaluate(
                    self._VBS_GEOMETRY, 0, "catia_mcp_geo", [elem]
                ))
            except Exception:
                values = ["unknown"]
            kind = str(values[0])
            info["type"] = {
                "Line2D": "line", "Circle2D": "circle", "Point2D": "point",
                "ControlPoint2D": "control_point", "Axis2D": "axis", "Spline2D": "spline",
                "Ellipse2D": "ellipse",
            }.get(kind, kind)
            nums = [round(float(v), 6) + 0.0 for v in values[1:]]
            if kind == "Line2D" and len(nums) == 4:
                info["start_mm"], info["end_mm"] = nums[0:2], nums[2:4]
            elif kind == "Circle2D" and len(nums) == 3:
                info["center_mm"], info["radius_mm"] = nums[0:2], nums[2]
            elif kind in ("Point2D", "ControlPoint2D") and len(nums) == 2:
                info["point_mm"] = nums
            try:
                info["construction"] = bool(elem.Construction)
            except Exception:
                pass
            elements.append(info)

        constraints = []
        csts = sketch.Constraints
        for i in range(1, csts.Count + 1):
            cst = csts.Item(i)
            row: dict[str, Any] = {"name": str(cst.Name)}
            try:
                kind = int(cst.Type)
                row["type"] = self._CST_NAMES.get(kind, f"type {kind}")
            except Exception:
                pass
            try:
                # Field-checked on V5R20: 0 when satisfied, 1 for each of two
                # conflicting lengths on one line.
                status = int(cst.Status)
                row["status"] = "ok" if status == 0 else "not satisfied"
                row["status_code"] = status
            except Exception:
                pass
            try:
                row["value"] = round(float(cst.Dimension.Value), 6)
            except Exception:
                pass
            constraints.append(row)

        return json.dumps(
            {
                "sketch": str(sketch.Name),
                "open_for_editing": self._is_open(sketch),
                "note": (
                    "Points marked construction are the end points CATIA adds to lines; "
                    "index is the geometry_index of catia_sketch_constraint."
                ),
                "elements": elements,
                "constraints": constraints,
            },
            indent=2,
            ensure_ascii=False,
        )
