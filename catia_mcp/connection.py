"""CATIA V5 COM Connection Manager.

Manages the connection to CATIA V5 via Windows COM Automation API (win32com).
Supports connecting to a running instance or launching a new one.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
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


def evaluate(app: Any, code: str, language: int, function: str, args: list[Any]) -> Any:
    """SystemService.Evaluate that keeps the active document.

    Field-checked on V5R20 (Faz 6): Evaluate can make another open document
    the active one (an assembly turned into the part last created), so the
    next tool, or the user, would work on the wrong document. The document
    active before the call is activated again when it changed; when that
    fails the call fails too, instead of answering on the wrong document.
    """
    try:
        active = app.ActiveDocument
        active_name = str(active.Name)
    except Exception:
        return app.SystemService.Evaluate(code, language, function, args)
    try:
        result = app.SystemService.Evaluate(code, language, function, args)
    except Exception:
        _restore_active(app, active, active_name, strict=False)
        raise
    _restore_active(app, active, active_name, strict=True)
    return result


def _restore_active(app: Any, active: Any, name: str, *, strict: bool) -> None:
    try:
        if str(app.ActiveDocument.Name) == name:
            return
        active.Activate()
        now = str(app.ActiveDocument.Name)
        if now == name:
            return
        problem = f"still '{now}'"
    except Exception as error:
        problem = str(error)
    logger.error("Could not re-activate %s after Evaluate: %s", name, problem)
    if strict:
        raise RuntimeError(
            f"CATIA made another document active during the call and '{name}' could "
            f"not be made active again ({problem}). Call "
            f"catia_activate_document('{name}') before the next tool."
        )


_VBS_TYPENAME = (
    "Function catia_mcp_typename(o)\n    catia_mcp_typename = TypeName(o)\nEnd Function\n"
)


def com_type_name(app: Any, obj: Any) -> str:
    """CATIA's own type name of a COM object (Pad, Sketch, Body, Product...).

    Late-bound objects do not expose a Type property, but VBScript TypeName
    run through SystemService.Evaluate reports the automation class
    (field-checked on V5R20).
    """
    if app is None:
        return "unknown"
    try:
        return str(evaluate(app, _VBS_TYPENAME, 0, "catia_mcp_typename", [obj]))
    except Exception:
        return "unknown"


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


def body_has_no_solid(body: Any) -> bool:
    """True when a body holds no solid feature yet.

    Such a body must never be measured: on V5R20 a measurement of an empty
    body fails, and every later measurement of that body in the session
    fails too, even after features are added (field-checked: Volume failed
    before and after a pad, while the same steps without the early
    measurement read 1000 mm3).
    """
    try:
        return int(body.Shapes.Count) == 0
    except Exception:
        return False


@dataclass(frozen=True)
class Created:
    """One object this server created (see CATIAConnection.record_created)."""

    document: str
    name: str
    kind: str
    obj: Any = field(compare=False, repr=False)
    consumes: tuple[str, ...] = ()


def same_com_object(a: Any, b: Any) -> bool:
    """True when two handles are the same CATIA object (COM identity)."""
    if a is b:
        return True
    try:
        return bool(a == b)
    except Exception:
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
        # (document, sketch name, sketch count) of the sketch closed last.
        self.last_closed_sketch: tuple[str, str, int] | None = None
        # Document full name -> name of the body chosen last in it.
        self._active_bodies: dict[str, str] = {}
        # What this server created, oldest first: catia_undo_last removes
        # from the end. The COM object is kept so that undo deletes exactly
        # that object, never a user object that happens to share its name.
        self.session_created: list[Created] = []
        # Called with the names of objects catia_undo_last deleted.
        self._delete_listeners: list[Callable[[set[str]], None]] = []

    def add_reset_listener(self, listener: Callable[[], None]) -> None:
        """Call *listener* whenever cached COM handles become invalid."""
        self._reset_listeners.append(listener)

    def add_delete_listener(self, listener: Callable[[set[str]], None]) -> None:
        self._delete_listeners.append(listener)

    def notify_deleted(self, names: set[str]) -> None:
        for listener in self._delete_listeners:
            try:
                listener(names)
            except Exception:
                logger.exception("Delete listener failed")

    def _notify_reset(self) -> None:
        # Objects of an old CATIA session cannot be undone safely.
        self.session_created = []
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

    def refresh_display(self, reframe: bool = False) -> None:
        """Redraw the CATIA 3D view; fit everything only when asked.

        Reframing after every call would throw away the camera the user (or
        catia_set_view) chose, so it is kept for the first solid of a part.
        """
        try:
            viewer = self.active_window.ActiveViewer
            if reframe:
                viewer.Reframe()
            else:
                viewer.Update()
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
            name = str(doc.Name)
        except Exception:
            name = ""
        if name.lower().endswith((".catpart", ".catdrawing")):
            # A CATPart also has a Product, but it is not an assembly: adding
            # components or joints to it is never what the caller meant.
            raise RuntimeError(
                f"Active document '{name}' is not a Product (assembly) document. "
                "Activate or create a CATProduct first."
            )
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
        if body is not None:
            self.remember_active_body(part, body)
            return body
        # The in-work object moved to a geometrical set (any GSD tool does
        # that): keep working in the body chosen last for this document
        # instead of silently switching to the main body.
        remembered = self._active_bodies.get(self._document_key(part))
        if remembered:
            try:
                return part.Bodies.Item(remembered)
            except Exception:
                pass
        return part.MainBody

    @staticmethod
    def _document_key(part: Any) -> str:
        try:
            return str(part.Parent.FullName)
        except Exception:
            return ""

    def remember_active_body(self, part: Any, body: Any) -> None:
        """Record the body solid features of this document should go into."""
        try:
            self._active_bodies[self._document_key(part)] = str(body.Name)
        except Exception:
            pass

    def record_created(
        self, part: Any, obj: Any, kind: str, consumes: tuple[str, ...] | list[str] = ()
    ) -> None:
        """Remember a feature, sketch, body or GSD element this server created.

        *consumes* names inputs CATIA deletes together with it (the profile
        sketch of a pad, the body of a Boolean).
        """
        try:
            self.session_created.append(
                Created(self._document_key(part), str(obj.Name), kind, obj, tuple(consumes))
            )
        except Exception:
            pass

    def created_in(self, part: Any) -> list[Created]:
        """This server's creations in the document of *part*, oldest first."""
        key = self._document_key(part)
        return [entry for entry in self.session_created if entry.document == key]

    def forget_created(self, part: Any, name: str) -> None:
        key = self._document_key(part)
        self.session_created = [
            entry for entry in self.session_created
            if not (entry.document == key and entry.name == name)
        ]

    def forget_document(self, full_name: str) -> None:
        """A closed document: its name may come back for a different document."""
        self.session_created = [
            entry for entry in self.session_created if entry.document != full_name
        ]

    def get_origin_elements(self) -> dict[str, Any]:
        """Get the origin planes (XY, YZ, ZX) from the active Part."""
        part = self.get_active_part()
        origin = part.OriginElements
        return {
            "xy": origin.PlaneXY,
            "yz": origin.PlaneYZ,
            "zx": origin.PlaneZX,
        }
