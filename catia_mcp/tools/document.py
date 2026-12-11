"""Document management tools for CATIA V5.

Create, open, save, close, and list documents (Part, Product, Drawing).
"""

from __future__ import annotations

import json
import os
from typing import Any

from catia_mcp.connection import CATIAConnection
from catia_mcp.files import OVERWRITE_PROPERTY, output_target, size_text


class DocumentTools:
    """Tools for managing CATIA V5 documents."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_connect",
                "description": (
                    "Attach to the running CATIA V5 and report its version. Other tools attach "
                    "automatically, so this is only needed to check the connection. CATIA is "
                    "never started unless launch=true."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "launch": {
                            "type": "boolean",
                            "description": (
                                "Start CATIA when none is running (slow, can take minutes; "
                                "not allowed in read-only mode). Default false."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_disconnect",
                "description": "Disconnect from CATIA V5 (does not close CATIA).",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "catia_new_part",
                "description": (
                    "Create a new empty Part document in CATIA V5. "
                    "A Part is used for single-body 3D modeling (sketches + features)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Optional name for the part",
                        },
                    },
                },
            },
            {
                "name": "catia_new_product",
                "description": (
                    "Create a new empty Product (assembly) document in CATIA V5. "
                    "A Product is used to assemble multiple Parts together."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Optional name for the product/assembly",
                        },
                    },
                },
            },
            {
                "name": "catia_open_document",
                "description": "Open an existing CATIA document from a file path (.CATPart, .CATProduct, .CATDrawing).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Full path to the CATIA document to open",
                        },
                    },
                    "required": ["file_path"],
                },
            },
            {
                "name": "catia_save_document",
                "description": (
                    "Save the active CATIA document. Only on the user's request. With file_path "
                    "it is Save As; a never-saved document needs file_path."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Optional new file path for Save As",
                        },
                        "overwrite": OVERWRITE_PROPERTY,
                    },
                },
            },
            {
                "name": "catia_close_document",
                "description": (
                    "Close the active CATIA document. With save=false (default) unsaved "
                    "changes are discarded without a prompt."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "save": {
                            "type": "boolean",
                            "description": "Whether to save before closing (default: false)",
                            "default": False,
                        },
                    },
                },
            },
            {
                "name": "catia_list_documents",
                "description": (
                    "List all open documents in CATIA V5 with their types and paths. Switch "
                    "the active one with catia_activate_document."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "catia_get_active_document_info",
                "description": (
                    "Get basic info about the active CATIA document: name, type, path, part "
                    "bodies, features. catia_get_tree gives the full tree (sketches, "
                    "geometrical sets, feature types, up-to-date state)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
        ]

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_connect":
                return self.conn.connect(launch=bool(arguments.get("launch", False)))
            case "catia_disconnect":
                return self.conn.disconnect()
            case "catia_new_part":
                return self._new_part(arguments.get("name"))
            case "catia_new_product":
                return self._new_product(arguments.get("name"))
            case "catia_open_document":
                return self._open_document(arguments["file_path"])
            case "catia_save_document":
                return self._save_document(
                    arguments.get("file_path"), bool(arguments.get("overwrite", False))
                )
            case "catia_close_document":
                return self._close_document(arguments.get("save", False))
            case "catia_list_documents":
                return self._list_documents()
            case "catia_get_active_document_info":
                return self._get_active_document_info()
            case _:
                raise ValueError(f"Unknown document tool: {tool_name}")

    def _name_new_document(self, doc: Any, name: str | None) -> str:
        """Give a new document its part number; return a note when not applied.

        The part number is what CATIA shows in the tree and what names the
        document (Part1 -> NAME.CATPart); the Part/Product Name property does
        not stick (field-checked on V5R20). Read back to report the truth.
        """
        if not name:
            return ""
        try:
            doc.Product.PartNumber = name
        except Exception as e:
            return f" Requested name '{name}' was rejected by CATIA ({e})."
        try:
            applied = str(doc.Product.PartNumber)
        except Exception:
            applied = None
        if applied != name:
            return f" Requested name '{name}' was not applied; CATIA kept '{applied}'."
        return ""

    def _new_part(self, name: str | None = None) -> str:
        self.conn.ensure_connected()
        doc = self.conn.documents.Add("Part")
        note = self._name_new_document(doc, name)
        self.conn.refresh_display()
        return (
            f"Created new Part document '{doc.Name}' (part number "
            f"'{doc.Product.PartNumber}'). It is the active document.{note}"
        )

    def _new_product(self, name: str | None = None) -> str:
        self.conn.ensure_connected()
        doc = self.conn.documents.Add("Product")
        note = self._name_new_document(doc, name)
        self.conn.refresh_display()
        return (
            f"Created new Product (assembly) document '{doc.Name}' (part number "
            f"'{doc.Product.PartNumber}'). It is the active document.{note}"
        )

    def _open_document(self, file_path: str) -> str:
        if not os.path.isfile(file_path):
            # Checked here: Documents.Open on a missing file stalled the STA
            # worker past the 120 s client timeout on V5R20.
            raise FileNotFoundError(f"No such file: '{file_path}'")
        self.conn.ensure_connected()
        docs = self.conn.documents
        doc = docs.Open(file_path)
        return f"Opened document: '{doc.Name}' from {file_path}"

    @staticmethod
    def _never_saved(doc: Any) -> bool:
        try:
            return not str(doc.Path or "").strip()
        except Exception:
            return False

    def _save_document(self, file_path: str | None = None, overwrite: bool = False) -> str:
        doc = self.conn.active_document
        if file_path:
            if not os.path.splitext(file_path)[1]:
                raise ValueError(
                    f"'{file_path}' has no extension; CATIA would pick its own file name. "
                    "Give the full name, e.g. part.CATPart, assembly.CATProduct or "
                    "drawing.CATDrawing."
                )
            with output_target(file_path, overwrite) as path, self.conn.file_alerts_off():
                doc.SaveAs(path)
            return f"Document saved as: {path} ({size_text(path)})"
        if self._never_saved(doc):
            raise ValueError(
                f"'{doc.Name}' has never been saved, so it has no file yet. Pass file_path "
                "(for example C:\\work\\part.CATPart) to save it."
            )
        with self.conn.file_alerts_off():
            doc.Save()
        return f"Document '{doc.Name}' saved"

    def _close_document(self, save: bool = False) -> str:
        doc = self.conn.active_document
        name = doc.Name
        if save and self._never_saved(doc):
            raise ValueError(
                f"'{name}' has never been saved; save it first with catia_save_document "
                "and file_path, or close with save=false to discard it."
            )
        try:
            key = str(doc.FullName)
        except Exception:
            key = None
        with self.conn.file_alerts_off():
            if save:
                doc.Save()
            doc.Close()
        forget = getattr(self.conn, "forget_document", None)
        if key and forget is not None:
            forget(key)  # an unsaved name like Part1.CATPart comes back later
        return f"Document '{name}' closed" + (" (saved)" if save else " (changes discarded)")

    def _list_documents(self) -> str:
        self.conn.ensure_connected()
        docs = self.conn.documents
        result = []
        for i in range(1, docs.Count + 1):
            doc = docs.Item(i)
            doc_info = {
                "name": doc.Name,
                "path": doc.FullName if hasattr(doc, "FullName") else "unsaved",
            }
            # Detect document type
            try:
                _ = doc.Part
                doc_info["type"] = "CATPart"
            except Exception:
                try:
                    _ = doc.Product
                    doc_info["type"] = "CATProduct"
                except Exception:
                    doc_info["type"] = "Other"
            result.append(doc_info)

        if not result:
            return "No documents open in CATIA"
        return json.dumps(result, indent=2, ensure_ascii=False)

    def _get_active_document_info(self) -> str:
        doc = self.conn.active_document
        name = str(doc.Name)
        info: dict[str, Any] = {"name": name, "path": self._path_or_unsaved(doc)}
        kind = name.rsplit(".", 1)[-1].lower() if "." in name else ""

        if kind == "catpart":
            part = doc.Part
            info["type"] = "CATPart"
            info["part_name"] = part.Name
            info["part_number"] = doc.Product.PartNumber
            bodies = part.Bodies
            info["bodies"] = [
                {
                    "name": body.Name,
                    "features": [
                        body.Shapes.Item(j).Name for j in range(1, body.Shapes.Count + 1)
                    ],
                }
                for body in (bodies.Item(i) for i in range(1, bodies.Count + 1))
            ]
            try:
                info["in_work_object"] = str(part.InWorkObject.Name)
            except Exception:
                pass
            hbs = part.HybridBodies
            info["geometrical_sets"] = [hbs.Item(i).Name for i in range(1, hbs.Count + 1)]
            info["parameters_count"] = part.Parameters.Count
        elif kind == "catproduct":
            product = doc.Product
            info["type"] = "CATProduct"
            info["product_name"] = product.Name
            info["part_number"] = product.PartNumber
            prods = product.Products
            info["components"] = [
                {"name": child.Name, "part_number": child.PartNumber}
                for child in (prods.Item(i) for i in range(1, prods.Count + 1))
            ]
        elif kind == "catdrawing":
            info["type"] = "CATDrawing"
            sheets = doc.Sheets
            info["sheets"] = [sheets.Item(i).Name for i in range(1, sheets.Count + 1)]
        else:
            info["type"] = kind.upper() or "Unknown"
        return json.dumps(info, indent=2, ensure_ascii=False)

    @staticmethod
    def _path_or_unsaved(doc: Any) -> str:
        try:
            path = str(doc.Path)
        except Exception:
            path = ""
        return str(doc.FullName) if path else "unsaved"
