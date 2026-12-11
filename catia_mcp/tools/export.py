"""Export tools for CATIA V5.

Export to STEP, IGES, STL, 3DXML, and other formats.
Also includes screenshot capture.
"""

from __future__ import annotations

import os
from typing import Any

from catia_mcp.agent_meta import UnsupportedOperationError
from catia_mcp.connection import CATIAConnection
from catia_mcp.files import OVERWRITE_PROPERTY, output_target, size_text
from catia_mcp.imaging import bmp_size, bmp_to_png

# CATIA's own convention: Z is up. Front looks along +Y, top looks down -Z.
# Every up vector is perpendicular to its sight (the isometric one is Z made
# perpendicular to (-1,-1,-1); V5R20 keeps these exactly, field-checked).
STANDARD_VIEWS: dict[str, dict[str, tuple[int, int, int]]] = {
    "front":     {"sight": (0, 1, 0),    "up": (0, 0, 1)},
    "back":      {"sight": (0, -1, 0),   "up": (0, 0, 1)},
    "top":       {"sight": (0, 0, -1),   "up": (0, 1, 0)},
    "bottom":    {"sight": (0, 0, 1),    "up": (0, -1, 0)},
    "left":      {"sight": (1, 0, 0),    "up": (0, 0, 1)},
    "right":     {"sight": (-1, 0, 0),   "up": (0, 0, 1)},
    "isometric": {"sight": (-1, -1, -1), "up": (-1, -1, 2)},
}

# CATIA export format identifiers
FORMAT_MAP = {
    "step": "stp",
    "stp": "stp",
    "iges": "igs",
    "igs": "igs",
    "stl": "stl",
    "3dxml": "3dxml",
    "wrl": "wrl",
    "vrml": "wrl",
    "pdf": "pdf",
    "cgr": "cgr",
}


class ExportTools:
    """Tools for exporting CATIA V5 data to external formats."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_export",
                "description": (
                    "Export the active document to a file. "
                    "Supported formats: STEP (.stp), IGES (.igs), STL (.stl), "
                    "3DXML (.3dxml), VRML (.wrl), CGR (.cgr), PDF (drawings only; on "
                    "V5R20 CATIA writes no PDF through automation and the tool says so). "
                    "Fails if the file was not written."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": (
                                "Output file path. The format is determined by the extension. "
                                "Example: 'C:/export/my_part.stp'"
                            ),
                        },
                        "format": {
                            "type": "string",
                            "description": (
                                "Export format (optional if file extension is provided)."
                            ),
                            "enum": sorted(FORMAT_MAP),
                        },
                        "overwrite": OVERWRITE_PROPERTY,
                    },
                    "required": ["file_path"],
                },
            },
            {
                "name": "catia_screenshot",
                "description": (
                    "Capture the current 3D view to an image file (.png, .jpg, .bmp, .tif). "
                    "The image has the size of the CATIA viewer window; width and height "
                    "are accepted but not applied. To look at the model yourself use "
                    "catia_capture_view, which returns the picture and leaves no file."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Output image path (e.g., 'C:/screenshots/part.png')",
                        },
                        "width": {
                            "type": "integer",
                            "description": "Not applied (CATIA captures the window size).",
                        },
                        "height": {
                            "type": "integer",
                            "description": "Not applied (CATIA captures the window size).",
                        },
                        "overwrite": OVERWRITE_PROPERTY,
                    },
                    "required": ["file_path"],
                },
            },
            {
                "name": "catia_set_view",
                "description": (
                    "Set the 3D view orientation. "
                    "Standard views: front, back, top, bottom, left, right, isometric."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "view": {
                            "type": "string",
                            "description": "View orientation",
                            "enum": [
                                "front", "back", "top", "bottom",
                                "left", "right", "isometric",
                            ],
                        },
                    },
                    "required": ["view"],
                },
            },
            {
                "name": "catia_fit_all",
                "description": "Fit all geometry in the current 3D view (zoom to fit).",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
        ]

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_export":
                return self._export(
                    arguments["file_path"],
                    arguments.get("format"),
                    bool(arguments.get("overwrite", False)),
                )
            case "catia_screenshot":
                return self._screenshot(
                    arguments["file_path"], bool(arguments.get("overwrite", False))
                )
            case "catia_set_view":
                return self._set_view(arguments["view"])
            case "catia_fit_all":
                return self._fit_all()
            case _:
                raise ValueError(f"Unknown export tool: {tool_name}")

    def _export(self, file_path: str, fmt: str | None = None, overwrite: bool = False) -> str:
        self.conn.ensure_connected()
        doc = self.conn.active_document

        # Determine format from extension if not specified
        if fmt is None:
            ext = os.path.splitext(file_path)[1].lstrip(".").lower()
            fmt = ext

        fmt_key = fmt.lower()
        if fmt_key not in FORMAT_MAP:
            supported = ", ".join(sorted(set(FORMAT_MAP.keys())))
            raise ValueError(
                f"Unsupported export format: '{fmt}'. Supported: {supported}"
            )

        try:
            with output_target(file_path, overwrite) as path, self.conn.file_alerts_off():
                doc.ExportData(path, FORMAT_MAP[fmt_key])
        except RuntimeError as error:
            is_drawing = str(getattr(doc, "Name", "")).lower().endswith(".catdrawing")
            if fmt_key == "pdf" and is_drawing and "was not written" in str(error):
                # Field-checked on V5R20: ExportData(path, "pdf") on a drawing
                # returns without error and writes nothing.
                raise UnsupportedOperationError(
                    "CATIA wrote no PDF: this release does not export drawings to PDF "
                    "through automation (V5R20 behaves so). Ask the user to print the "
                    "drawing to PDF in CATIA (File > Print), or save it as CATDrawing."
                ) from error
            raise
        return f"Exported to {path} ({size_text(path)}, format: {fmt_key.upper()})"

    # CatCaptureFormat: 2 = TIFF, 4 = BMP, 5 = JPEG (CATIA V5 has no PNG).
    CAPTURE_FORMATS = {".jpg": 5, ".jpeg": 5, ".bmp": 4, ".tif": 2, ".tiff": 2}

    def _screenshot(self, file_path: str, overwrite: bool = False) -> str:
        self.conn.ensure_connected()
        ext = os.path.splitext(file_path)[1].lower()
        if ext != ".png" and ext not in self.CAPTURE_FORMATS:
            raise ValueError(
                f"Unsupported image extension '{ext or '(none)'}'. Use .png, .jpg, .bmp or .tif."
            )
        viewer = self.conn.active_window.ActiveViewer
        with output_target(file_path, overwrite) as path:
            if ext == ".png":
                bmp_path = path + ".capture.bmp"
                try:
                    viewer.CaptureToFile(4, bmp_path)
                    if not os.path.isfile(bmp_path) or os.path.getsize(bmp_path) == 0:
                        raise RuntimeError("CATIA reported success but wrote no capture image.")
                    with open(bmp_path, "rb") as handle:
                        bmp = handle.read()
                    try:
                        png = bmp_to_png(bmp)
                        width, height = bmp_size(bmp)
                    except ValueError as error:
                        raise RuntimeError(f"Could not convert CATIA's capture: {error}") from error
                    with open(path, "wb") as handle:
                        handle.write(png)
                finally:
                    if os.path.exists(bmp_path):
                        os.remove(bmp_path)
                size_note = f"{width}x{height} px, "
            else:
                viewer.CaptureToFile(self.CAPTURE_FORMATS[ext], path)
                size_note = ""
        return f"Screenshot saved to {path} ({size_note}{size_text(path)}, CATIA window size)"

    def _set_view(self, view: str) -> str:
        self.conn.ensure_connected()
        viewer = self.conn.active_window.ActiveViewer
        viewpoint = viewer.Viewpoint3D

        views = STANDARD_VIEWS

        if view not in views:
            raise ValueError(f"Unknown view: '{view}'")

        v = views[view]
        sight = v["sight"]
        up = v["up"]

        # Set viewpoint sight and up directions
        viewpoint.PutSightDirection(list(sight))
        viewpoint.PutUpDirection(list(up))

        # Fit all in view
        viewer.Reframe()

        return (
            f"View set to {view} (sight {list(sight)}, up {list(up)}; Z up) and fitted."
        )

    def _fit_all(self) -> str:
        self.conn.ensure_connected()
        viewer = self.conn.active_window.ActiveViewer
        viewer.Reframe()
        return "View fitted to all geometry"
