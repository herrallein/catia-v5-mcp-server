"""Assembly tools for CATIA V5.

Product/Assembly management: add components, constraints (Fix, Coincidence,
Contact, Offset, Angle), move components, and manage the product tree.
"""

from __future__ import annotations

import json
import math
import os
import re
from typing import Any

from catia_mcp.connection import CATIAConnection, evaluate

# Product.Position.GetComponents fills a caller array, which late-bound
# Python cannot pass by reference; VBScript through Evaluate can.
_VBS_POSITION = (
    "Function catia_mcp_position(oProduct)\n"
    "    Dim c(11)\n"
    "    oProduct.Position.GetComponents c\n"
    "    catia_mcp_position = c\n"
    "End Function\n"
)


def rotation_matrix(rx_deg: float, ry_deg: float, rz_deg: float) -> list[list[float]]:
    """R = Rz * Ry * Rx (rotate about X first, then Y, then Z; fixed axes)."""
    rx, ry, rz = (math.radians(a) for a in (rx_deg, ry_deg, rz_deg))
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    return [
        [cy * cz, cz * sx * sy - cx * sz, sx * sz + cx * cz * sy],
        [cy * sz, cx * cz + sx * sy * sz, cx * sy * sz - cz * sx],
        [-sy, cy * sx, cx * cy],
    ]


def move_components(
    tx: float, ty: float, tz: float, rx: float, ry: float, rz: float
) -> list[float]:
    """The 12 values Move.Apply takes: rotation column by column, then translation.

    CATIA stores the 3x3 block column-major: the first three values are the
    image of the X axis. Field-checked on V5R20: [0,1,0,-1,0,0,0,0,1,0,0,0]
    turned a component at (10,20,30) into (-20,10,30), +90 deg about Z.
    """
    r = rotation_matrix(rx, ry, rz)
    values = [r[row][col] for col in range(3) for row in range(3)]
    values = [0.0 if abs(v) < 1e-12 else v for v in values]
    return values + [float(tx), float(ty), float(tz)]


class AssemblyTools:
    """Tools for assembly (Product) operations in CATIA V5."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_add_component",
                "description": (
                    "Add a component to the active assembly, at the origin: a .CATPart or "
                    ".CATProduct file (file_path), or a Part/Product document already open "
                    "in CATIA (document_name, e.g. 'Bracket.CATPart', saved or not). The "
                    "second is the way to assemble parts you model now: on V5R20 a part "
                    "made with catia_add_new_part cannot become the active document, so "
                    "it cannot be sketched; model each part with catia_new_part first, "
                    "then add it with document_name. Give exactly one of the two."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Full path to the .CATPart or .CATProduct file to add",
                        },
                        "document_name": {
                            "type": "string",
                            "description": (
                                "Name of an open Part or Product document to add "
                                "(from catia_list_documents)"
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_add_new_part",
                "description": (
                    "Create a new empty Part directly inside the active assembly. "
                    "Returns the name of the created component. On V5R20 such a part "
                    "cannot become the active document, so no geometry can be added to it "
                    "through these tools: to assemble parts with geometry, model them with "
                    "catia_new_part and insert them with catia_add_component(document_name)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Name for the new part component",
                        },
                    },
                },
            },
            {
                "name": "catia_fix_constraint",
                "description": (
                    "Fix a component in place (remove all degrees of freedom). "
                    "Typically applied to the base/reference component."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component_name": {
                            "type": "string",
                            "description": "Name of the component to fix",
                        },
                    },
                    "required": ["component_name"],
                },
            },
            {
                "name": "catia_coincidence_constraint",
                "description": (
                    "Create a Coincidence constraint between one geometry element of each "
                    "of two components (plane to plane, line to line, point to point). "
                    "Two coincident axis lines leave the rotation about that axis free, "
                    "which is how a hinge is assembled."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component1": {
                            "type": "string",
                            "description": "Name of first component",
                        },
                        "component2": {
                            "type": "string",
                            "description": "Name of second component",
                        },
                        "element1": {
                            "type": "string",
                            "description": "Geometry element on component1, as named in its tree: an origin plane ('xy plane') or wireframe in a geometrical set ('KinGeo/Line.1')",
                        },
                        "element2": {
                            "type": "string",
                            "description": "Geometry element on component2, same naming",
                        },
                    },
                    "required": ["component1", "component2", "element1", "element2"],
                },
            },
            {
                "name": "catia_offset_constraint",
                "description": (
                    "Create an Offset constraint between one planar or linear element of each "
                    "of two components. Maintains a constant distance between them."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component1": {
                            "type": "string",
                            "description": "Name of first component",
                        },
                        "component2": {
                            "type": "string",
                            "description": "Name of second component",
                        },
                        "element1": {
                            "type": "string",
                            "description": "Geometry element on component1, as named in its tree: an origin plane ('xy plane') or wireframe in a geometrical set ('KinGeo/Line.1')",
                        },
                        "element2": {
                            "type": "string",
                            "description": "Geometry element on component2, same naming",
                        },
                        "offset": {
                            "type": "number",
                            "description": "Offset distance in mm",
                        },
                    },
                    "required": ["component1", "component2", "element1", "element2", "offset"],
                },
            },
            {
                "name": "catia_angle_constraint",
                "description": "Create an Angle constraint between one geometry element (plane or line) of each of two components.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component1": {
                            "type": "string",
                            "description": "Name of first component",
                        },
                        "component2": {
                            "type": "string",
                            "description": "Name of second component",
                        },
                        "element1": {
                            "type": "string",
                            "description": "Geometry element on component1, as named in its tree: an origin plane ('xy plane') or wireframe in a geometrical set ('KinGeo/Line.1')",
                        },
                        "element2": {
                            "type": "string",
                            "description": "Geometry element on component2, same naming",
                        },
                        "angle": {
                            "type": "number",
                            "description": "Angle in degrees",
                        },
                    },
                    "required": ["component1", "component2", "element1", "element2", "angle"],
                },
            },
            {
                "name": "catia_move_component",
                "description": (
                    "Move a component relative to where it is now: first rotate it about the "
                    "assembly's origin axes (X, then Y, then Z; degrees), then translate it "
                    "(mm, assembly axes). Constraints may pull it back on the next update; "
                    "read the result with catia_list_components."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component_name": {
                            "type": "string",
                            "description": "Name of the component to move",
                        },
                        "tx": {"type": "number", "description": "Translation X (mm)", "default": 0},
                        "ty": {"type": "number", "description": "Translation Y (mm)", "default": 0},
                        "tz": {"type": "number", "description": "Translation Z (mm)", "default": 0},
                        "rx": {"type": "number", "description": "Rotation around X (degrees)", "default": 0},
                        "ry": {"type": "number", "description": "Rotation around Y (degrees)", "default": 0},
                        "rz": {"type": "number", "description": "Rotation around Z (degrees)", "default": 0},
                    },
                    "required": ["component_name"],
                },
            },
            {
                "name": "catia_list_components",
                "description": "List all components in the active assembly/product with their names and positions.",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "catia_list_constraints",
                "description": "List all assembly constraints in the active product.",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
        ]

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_add_component":
                if bool(arguments.get("file_path")) == bool(arguments.get("document_name")):
                    raise ValueError("Give exactly one of file_path and document_name.")
                if arguments.get("document_name"):
                    return self._add_open_document(arguments["document_name"])
                return self._add_component(arguments["file_path"])
            case "catia_add_new_part":
                return self._add_new_part(arguments.get("name"))
            case "catia_fix_constraint":
                return self._fix_constraint(arguments["component_name"])
            case "catia_coincidence_constraint":
                return self._coincidence_constraint(arguments)
            case "catia_offset_constraint":
                return self._offset_constraint(arguments)
            case "catia_angle_constraint":
                return self._angle_constraint(arguments)
            case "catia_move_component":
                return self._move_component(arguments)
            case "catia_list_components":
                return self._list_components()
            case "catia_list_constraints":
                return self._list_constraints()
            case _:
                raise ValueError(f"Unknown assembly tool: {tool_name}")

    def _add_component(self, file_path: str) -> str:
        path = os.path.abspath(file_path)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"No such file: {path}")
        product = self.conn.get_active_product()
        products = product.Products
        before = products.Count
        products.AddComponentsFromFiles([path], "All")
        added = products.Count - before
        if added <= 0:
            raise RuntimeError(
                f"CATIA did not add a component from {path} (it may not be a "
                "CATPart/CATProduct, or it could not be loaded)."
            )
        names = [str(products.Item(i).Name) for i in range(before + 1, products.Count + 1)]
        self.conn.refresh_display()
        return f"Added {added} component(s) from {path}: {', '.join(names)} (at the origin)."

    def _add_open_document(self, name: str) -> str:
        """Insert an open Part/Product document as a component (Products.AddComponent,
        field-checked on V5R20: the part keeps its own window and stays editable)."""
        product = self.conn.get_active_product()
        docs = self.conn.documents
        source = None
        names = []
        for i in range(1, docs.Count + 1):
            doc = docs.Item(i)
            doc_name = str(doc.Name)
            if doc_name.lower().endswith((".catpart", ".catproduct")):
                names.append(doc_name)
                if doc_name == name:
                    source = doc
        if source is None:
            raise LookupError(
                f"No open Part or Product document named '{name}'. Open ones: "
                f"{', '.join(names) or 'none'}."
            )
        if str(source.Name) == str(self.conn.active_document.Name):
            raise ValueError("A product cannot be added to itself.")
        products = product.Products
        before = products.Count
        component = products.AddComponent(source.Product)
        if products.Count != before + 1:
            raise RuntimeError(f"CATIA did not add '{name}' to the assembly.")
        self.conn.refresh_display()
        return (
            f"Added '{name}' as component '{component.Name}' (at the origin). The part "
            "keeps its own window: edit it after catia_activate_document, then come back "
            "to the assembly."
        )

    def _unique_part_number(self, base: str) -> str:
        taken = set()
        docs = self.conn.documents
        for i in range(1, docs.Count + 1):
            name = str(docs.Item(i).Name)
            taken.add(name.rsplit(".", 1)[0] if "." in name else name)
        if base not in taken:
            return base
        n = 2
        while f"{base}{n}" in taken:
            n += 1
        return f"{base}{n}"

    def _add_new_part(self, name: str | None = None) -> str:
        product = self.conn.get_active_product()
        products = product.Products
        part_number = name or self._unique_part_number("Part")
        before = products.Count
        # AddNewProduct("Part") makes a sub-product, not a part. AddNewComponent
        # creates a CATPart document under the assembly (field-checked V5R20).
        component = products.AddNewComponent("Part", part_number)
        if products.Count != before + 1:
            raise RuntimeError("CATIA did not add the new part to the assembly.")
        self.conn.refresh_display()
        return (
            f"New Part component '{component.Name}' (part number "
            f"'{component.PartNumber}') created in the assembly; it is an unsaved "
            "CATPart document (see catia_list_documents)."
        )

    # CatConstraintType (same enum as the sketcher): Reference (fix) = 0,
    # Distance (offset) = 1, On (coincidence) = 2, Angle = 6.
    _CST_FIX = 0
    _CST_OFFSET = 1
    _CST_COINCIDENCE = 2
    _CST_ANGLE = 6
    _CST_NAMES = {0: "fix", 1: "offset", 2: "coincidence", 6: "angle"}

    @staticmethod
    def _element_reference(product: Any, component_name: str, element: str) -> Any:
        """Reference to a geometry element of a component instance.

        References are resolved from the root ReferenceProduct by name:
        "<Root part number>/<Instance>/!<element path>", e.g. "!xy plane" or
        "!KinGeo/Line.1", the route field-verified for DMU joints on B30.
        Resolving from the root product instance instead created references
        that AddBiEltCst rejected on B30 (#22).
        """
        component = product.Products.Item(component_name)
        element = element.strip().lstrip("/!")
        try:
            root = product.ReferenceProduct
        except Exception:
            root = product
        if re.match(r"^(face|edge|vertex)\.\d+$", element.strip(), re.IGNORECASE):
            raise ValueError(
                f"'{element}' is a topology name from catia_list_faces / catia_list_edges; "
                "assembly constraints cannot reference those through automation. Use an "
                "origin plane of the component ('xy plane', 'yz plane', 'zx plane') or a "
                "plane or line in one of its geometrical sets ('GeoSet/Plane.1'), and "
                "the offset value to place it (e.g. a top face 20 mm up = 'xy plane' "
                "with offset 20)."
            )
        path = f"{root.Name}/{component.Name}/!{element}"
        try:
            return root.CreateReferenceFromName(path)
        except Exception as error:
            raise RuntimeError(
                f"Cannot resolve element '{element}' on component '{component_name}' "
                f"(reference path '{path}'): {error}. Use an origin plane ('xy plane', "
                "'yz plane', 'zx plane') or wireframe in a geometrical set "
                "('GeoSet/Line.1'), spelled exactly as in the specification tree."
            ) from error

    def _element_pair(self, product: Any, args: dict[str, Any], kind: str) -> tuple[Any, Any]:
        missing = [key for key in ("element1", "element2") if not args.get(key)]
        if missing:
            raise ValueError(
                f"{kind} constraint requires 'element1' and 'element2': the geometry "
                "elements to relate on each component (e.g. 'xy plane', 'KinGeo/Line.1'). "
                "To lock a whole component in place use catia_fix_constraint."
            )
        return (
            self._element_reference(product, args["component1"], args["element1"]),
            self._element_reference(product, args["component2"], args["element2"]),
        )

    def _fix_constraint(self, component_name: str) -> str:
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")

        component = product.Products.Item(component_name)
        try:
            # Documented form: a Reference to the instance itself.
            path = f"{product.Name}/{component.Name}/!{product.Name}/{component.Name}/"
            target = product.CreateReferenceFromName(path)
            cst = constraints.AddMonoEltCst(self._CST_FIX, target)
        except Exception:
            cst = constraints.AddMonoEltCst(self._CST_FIX, component)
        try:
            cst.Name = f"Fix.{component_name}"
        except Exception:
            pass

        self.conn.refresh_display()
        return f"Fix constraint applied to '{component_name}'"

    def _update_product(self, product: Any, cst: Any) -> str:
        """Solve the assembly; report honestly when CATIA cannot."""
        try:
            product.Update()
            return ""
        except Exception as error:
            return (
                f" WARNING: constraint '{cst.Name}' was created but the assembly update "
                f"failed ({error}); it may be over-constrained or unsolvable as defined."
            )

    def _coincidence_constraint(self, args: dict[str, Any]) -> str:
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")
        ref1, ref2 = self._element_pair(product, args, "Coincidence")

        cst = constraints.AddBiEltCst(self._CST_COINCIDENCE, ref1, ref2)
        note = self._update_product(product, cst)
        self.conn.refresh_display()
        return (
            f"Coincidence constraint '{cst.Name}' created between "
            f"'{args['component1']}' ({args['element1']}) and "
            f"'{args['component2']}' ({args['element2']}).{note}"
        )

    def _offset_constraint(self, args: dict[str, Any]) -> str:
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")
        ref1, ref2 = self._element_pair(product, args, "Offset")

        cst = constraints.AddBiEltCst(self._CST_OFFSET, ref1, ref2)
        cst.Dimension.Value = args["offset"]
        note = self._update_product(product, cst)
        self.conn.refresh_display()
        return (
            f"Offset constraint '{cst.Name}': {args['offset']} mm between "
            f"'{args['component1']}' ({args['element1']}) and "
            f"'{args['component2']}' ({args['element2']}).{note}"
        )

    def _angle_constraint(self, args: dict[str, Any]) -> str:
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")
        ref1, ref2 = self._element_pair(product, args, "Angle")

        cst = constraints.AddBiEltCst(self._CST_ANGLE, ref1, ref2)
        cst.Dimension.Value = args["angle"]
        note = self._update_product(product, cst)
        self.conn.refresh_display()
        return (
            f"Angle constraint '{cst.Name}': {args['angle']} deg between "
            f"'{args['component1']}' ({args['element1']}) and "
            f"'{args['component2']}' ({args['element2']}).{note}"
        )

    def _position(self, component: Any) -> list[float]:
        raw = evaluate(
            self.conn.app, _VBS_POSITION, 0, "catia_mcp_position", [component]
        )
        values = [float(v) for v in raw]
        if len(values) != 12:
            raise RuntimeError(f"Position returned {len(values)} values, expected 12")
        return values

    @staticmethod
    def _position_dict(m: list[float]) -> dict[str, Any]:
        def r(v: float) -> float:
            return round(v, 4) + 0.0

        return {
            "origin": {"x": r(m[9]), "y": r(m[10]), "z": r(m[11])},
            "x_axis": [r(v) for v in m[0:3]],
            "y_axis": [r(v) for v in m[3:6]],
            "z_axis": [r(v) for v in m[6:9]],
        }

    def _move_component(self, args: dict[str, Any]) -> str:
        product = self.conn.get_active_product()
        name = args["component_name"]
        try:
            component = product.Products.Item(name)
        except Exception as error:
            raise ValueError(
                f"No component named '{name}' in the active assembly; "
                "see catia_list_components."
            ) from error
        values = move_components(
            args.get("tx", 0), args.get("ty", 0), args.get("tz", 0),
            args.get("rx", 0), args.get("ry", 0), args.get("rz", 0),
        )
        component.Move.Apply(values)
        self.conn.refresh_display()
        # The move is done and is relative: never fail after this point, or a
        # retry would move the component twice.
        try:
            after = json.dumps(self._position_dict(self._position(component)))
        except Exception as error:
            after = f"unavailable ({error}); read it with catia_list_components"
        return (
            f"Component '{name}' moved by T=({args.get('tx', 0)}, {args.get('ty', 0)}, "
            f"{args.get('tz', 0)}) mm, R=({args.get('rx', 0)}, {args.get('ry', 0)}, "
            f"{args.get('rz', 0)}) deg. New position: {after}"
        )

    def _list_components(self) -> str:
        product = self.conn.get_active_product()
        products = product.Products

        components = []
        for i in range(1, products.Count + 1):
            comp = products.Item(i)
            try:
                position: Any = self._position_dict(self._position(comp))
            except Exception as error:
                position = f"unavailable: {error}"
            components.append({
                "index": i,
                "name": comp.Name,
                "part_number": comp.PartNumber,
                "position": position,
            })

        if not components:
            return "No components in the active assembly"
        return json.dumps(components, indent=2, ensure_ascii=False)

    def _list_constraints(self) -> str:
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")

        cst_list = []
        for i in range(1, constraints.Count + 1):
            cst = constraints.Item(i)
            try:
                kind = int(cst.Type)
                kind_name = self._CST_NAMES.get(kind, f"type {kind}")
            except Exception:
                kind_name = "unknown"
            info = {"index": i, "name": cst.Name, "type": kind_name}
            try:
                info["status"] = "resolved" if cst.Status == 0 else "broken"
            except Exception:
                pass
            cst_list.append(info)

        if not cst_list:
            return "No constraints in the active assembly"
        return json.dumps(cst_list, indent=2, ensure_ascii=False)
