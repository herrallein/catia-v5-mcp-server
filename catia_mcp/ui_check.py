"""Find CATIA windows left on screen after automated runs.

A modal dialog (for example "Error Cutting Data") or a topmost information
balloon of CNEXT.exe blocks the user or floats over other applications, and
COM calls do not report it (field-checked on V5R20, Faz 7). Test runners call
leftover_windows() at the end and report what is found; nothing is clicked.
"""

from __future__ import annotations

from typing import Any

try:
    import win32con
    import win32gui
    import win32process

    HAS_WIN32 = True
except ImportError:  # pragma: no cover - non-Windows
    HAS_WIN32 = False

DIALOG_CLASS = "#32770"


def catia_pids() -> set[int]:
    """Process ids of running CNEXT.exe (CATIA V5) processes."""
    if not HAS_WIN32:
        return set()
    pids: set[int] = set()

    def visit(hwnd: int, _: Any) -> bool:
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if win32gui.GetWindowText(hwnd).startswith("CATIA V5"):
                pids.add(pid)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(visit, None)
    return pids


def leftover_windows(pids: set[int] | None = None) -> list[dict[str, Any]]:
    """Visible dialogs and topmost windows of CATIA, with their text.

    The main CATIA window and its toolbars are not reported.
    """
    if not HAS_WIN32:
        return []
    pids = catia_pids() if pids is None else pids
    found: list[dict[str, Any]] = []

    def visit(hwnd: int, _: Any) -> bool:
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid not in pids or not win32gui.IsWindowVisible(hwnd):
                return True
            ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            topmost = bool(ex_style & win32con.WS_EX_TOPMOST)
            dialog = win32gui.GetClassName(hwnd) == DIALOG_CLASS
            if not (topmost or dialog):
                return True
            texts: list[str] = []

            def child(c: int, _: Any) -> bool:
                text = win32gui.GetWindowText(c)
                if text and win32gui.GetClassName(c) == "Static":
                    texts.append(text.strip())
                return True

            try:
                win32gui.EnumChildWindows(hwnd, child, None)
            except Exception:
                pass
            found.append({
                "title": win32gui.GetWindowText(hwnd).strip(),
                "kind": "dialog" if dialog else "topmost window",
                "text": " ".join(t for t in texts if t)[:300],
                "hwnd": hwnd,
            })
        except Exception:
            pass
        return True

    win32gui.EnumWindows(visit, None)
    return found


def describe(windows: list[dict[str, Any]]) -> str:
    return "; ".join(
        f"{w['kind']} '{w['title'][:120]}'" + (f": {w['text'][:160]}" if w["text"] else "")
        for w in windows
    )
