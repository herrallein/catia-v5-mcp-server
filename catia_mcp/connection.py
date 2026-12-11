"""CATIA V5 COM Connection Manager.

Manages the connection to CATIA V5 via Windows COM Automation API (win32com).
Supports connecting to a running instance or launching a new one.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from catia_mcp.agent_meta import CATIANotRunningError

logger = logging.getLogger("catia_mcp")

# COM imports are deferred to runtime (Windows only)
try:
    import pythoncom
    import win32com.client

    HAS_COM = True
except ImportError:
    HAS_COM = False


def _is_part_body(obj: Any) -> bool:
    """Return True if *obj* looks like a CATIA Part Design Body."""
    try:
        return hasattr(obj, "Shapes")
    except Exception:
        return False


def _collection_contains_name(collection: Any, name: str) -> bool:
    """Return True if a 1-based CATIA COM collection contains an item named *name*."""
    if collection is None:
        return False
    try:
        count = collection.Count
    except Exception:
        return False
    for idx in range(1, count + 1):
        try:
            if collection.Item(idx).Name == name:
                return True
        except Exception:
            continue
    return False


def resolve_in_work_body(part: Any) -> Any | None:
    """Return the Part Design Body owning ``part.InWorkObject``, or None."""
    try:
        in_work = part.InWorkObject
    except Exception:
        return None
    if in_work is None:
        return None

    cur = in_work
    for _ in range(5):
        if cur is None or cur is part:
            break
        if _is_part_body(cur):
            return cur
        try:
            cur = cur.Parent
        except Exception:
            break

    try:
        name = in_work.Name
        bodies = part.Bodies
        for i in range(1, bodies.Count + 1):
            body = bodies.Item(i)
            for attr in ("Shapes", "Sketches"):
                if _collection_contains_name(getattr(body, attr, None), name):
                    return body
    except Exception:
        pass
    return None


class CATIAConnection:
    """Manages connection to CATIA V5 via COM Automation."""

    # CATIA V5 COM ProgID
    CATIA_PROGID = "CATIA.Application"

    def __init__(self) -> None:
        self.app: Any | None = None
        self._initialized_com = False
        # Launching CATIA takes minutes and must be asked for explicitly;
        # the read-only server turns it off completely.
        self.allow_launch = True
        self._reset_listeners: list[Callable[[], None]] = []

    def add_reset_listener(self, listener: Callable[[], None]) -> None:
        """Call *listener* whenever cached COM handles become invalid."""
        self._reset_listeners.append(listener)

    def _notify_reset(self) -> None:
        for listener in self._reset_listeners:
            try:
                listener()
            except Exception:
                logger.exception("Reset listener failed")

    @property
    def is_connected(self) -> bool:
        """Check if we have an active CATIA connection."""
        if self.app is None:
            return False
        try:
            # Try accessing a property to verify the connection is alive
            _ = self.app.Caption
            return True
        except Exception:
            # Can be transient (CATIA busy): drop only the application handle.
            # Sketch and geoset handles stay; they are cleared on disconnect
            # or when a new CATIA is launched.
            self.app = None
            return False

    @contextmanager
    def file_alerts_off(self) -> Iterator[None]:
        """Suppress CATIA file dialogs (overwrite, read-only) that would block COM."""
        app = self.app
        previous = None
        try:
            previous = app.DisplayFileAlerts
            app.DisplayFileAlerts = False
        except Exception:
            previous = None
        try:
            yield
        finally:
            if previous is not None:
                try:
                    app.DisplayFileAlerts = previous
                except Exception:
                    pass

    def connect(self, launch: bool = False) -> str:
        """Attach to a running CATIA V5; start one only when *launch* is True.

        Returns a status message string.
        """
        if not HAS_COM:
            raise RuntimeError(
                "pywin32 is not installed. Install it with: pip install pywin32\n"
                "Note: This MCP server requires Windows with CATIA V5 installed."
            )

        if self.is_connected:
            version = self._get_version()
            return f"Already connected to CATIA V5 ({version})"

        # Initialize COM for this thread
        if not self._initialized_com:
            pythoncom.CoInitialize()
            self._initialized_com = True

        # Phase 1: Try to attach to a running CATIA instance
        try:
            self.app = win32com.client.GetActiveObject(self.CATIA_PROGID)
            version = self._get_version()
            logger.info("Connected to running CATIA V5 instance (%s)", version)
            return f"Connected to running CATIA V5 instance ({version})"
        except Exception:
            self.app = None
            logger.info("No running CATIA instance found")

        if not launch:
            raise CATIANotRunningError(
                "CATIA V5 is not running. Ask the user to start CATIA and open or create the "
                "document to work on, then retry. (catia_connect with launch=true starts CATIA "
                "itself, which can take minutes.)"
            )
        if not self.allow_launch:
            raise ValueError(
                "Starting CATIA is disabled in read-only mode. Ask the user to start CATIA."
            )

        # Phase 2: Launch a new CATIA instance
        try:
            self.app = win32com.client.Dispatch(self.CATIA_PROGID)
            self.app.Visible = True
            self._notify_reset()
            version = self._get_version()
            logger.info("Launched new CATIA V5 instance (%s)", version)
            return f"Launched new CATIA V5 instance ({version})"
        except Exception as e:
            self.app = None
            raise RuntimeError(
                f"Failed to connect to CATIA V5: {e}\n"
                "Make sure CATIA V5 is installed and licensed on this machine."
            ) from e

    def disconnect(self) -> str:
        """Disconnect from CATIA V5 (does not close CATIA)."""
        if self.app is not None:
            self.app = None
        self._notify_reset()
        if self._initialized_com:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
            self._initialized_com = False
        return "Disconnected from CATIA V5"

    def ensure_connected(self) -> None:
        """Attach to the running CATIA if needed; never starts CATIA."""
        if not self.is_connected:
            self.connect()

    def _get_version(self) -> str:
        """Get CATIA version string."""
        try:
            # CATIA V5 exposes SystemService.Environ or Caption
            caption = self.app.Caption
            return caption if caption else "unknown version"
        except Exception:
            return "unknown version"

    # ── Helper properties for quick access to CATIA objects ──

    @property
    def documents(self) -> Any:
        """Get the CATIA Documents collection."""
        self.ensure_connected()
        return self.app.Documents

    @property
    def active_document(self) -> Any:
        """Get the active CATIA document."""
        self.ensure_connected()
        try:
            return self.app.ActiveDocument
        except Exception:
            raise RuntimeError("No active document in CATIA. Create or open a document first.")

    @property
    def active_window(self) -> Any:
        """Get the active window (CATIA V5 has no ActiveEditor)."""
        self.ensure_connected()
        return self.app.ActiveWindow

    @property
    def hso(self) -> Any:
        """Get the Highlighted Set of Objects (selection)."""
        self.ensure_connected()
        return self.active_document.Selection

    def refresh_display(self) -> None:
        """Refresh the CATIA 3D view."""
        try:
            self.active_window.ActiveViewer.Reframe()
        except Exception:
            pass

    # ── Document type detection ──

    def get_active_part(self) -> Any:
        """Get the Part object from the active PartDocument."""
        doc = self.active_document
        try:
            return doc.Part
        except Exception:
            raise RuntimeError(
                "Active document is not a Part document. "
                "Open or create a Part document first."
            )

    def get_active_product(self) -> Any:
        """Get the Product object from the active ProductDocument."""
        doc = self.active_document
        try:
            return doc.Product
        except Exception:
            raise RuntimeError(
                "Active document is not a Product document. "
                "Open or create an Assembly (Product) document first."
            )

    def get_active_part_body(self) -> Any:
        """Get the active Part Design Body from the active Part document.

        Returns the body that is currently 'in work': the InWorkObject itself
        when it is a Body, or the owning Body when the InWorkObject is a solid
        feature or Sketch inside a Body. Falls back to ``part.MainBody`` when
        the InWorkObject is a Geometrical Set (GSD) element or unset.
        """
        part = self.get_active_part()
        body = resolve_in_work_body(part)
        return body if body is not None else part.MainBody

    def get_origin_elements(self) -> dict[str, Any]:
        """Get the origin planes (XY, YZ, ZX) from the active Part."""
        part = self.get_active_part()
        origin = part.OriginElements
        return {
            "xy": origin.PlaneXY,
            "yz": origin.PlaneYZ,
            "zx": origin.PlaneZX,
        }
