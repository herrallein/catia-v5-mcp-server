"""Safe output paths for tools that write files through CATIA."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager

logger = logging.getLogger("catia_mcp")

OVERWRITE_PROPERTY = {
    "type": "boolean",
    "description": (
        "Replace the file if it already exists (default false: an existing file is an error). "
        "The old file is restored if writing fails."
    ),
}


@contextmanager
def output_target(file_path: str, overwrite: bool = False) -> Iterator[str]:
    """Yield an absolute path that is safe to write; keep the old file until success.

    CATIA shows a blocking overwrite dialog for an existing target, so an
    existing file is moved aside to a unique backup name first. If the write
    fails or produces nothing, whatever was written is removed and the old
    file is put back.
    """
    path = os.path.abspath(os.path.expanduser(file_path))
    if os.path.isdir(path):
        raise ValueError(f"'{path}' is a folder; give a file path with an extension.")
    backup = None
    if os.path.exists(path):
        if not overwrite:
            raise FileExistsError(
                f"'{path}' already exists. Pass overwrite=true to replace it, or choose "
                "another file name."
            )
        # Unique name: an older backup may be the only copy of a user's file.
        backup = f"{path}.catia-mcp-old-{os.getpid()}-{time.time_ns()}"
        os.replace(path, backup)
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    try:
        yield path
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            raise RuntimeError(
                f"CATIA reported success but '{path}' was not written (missing or empty). "
                "The format may not apply to this document type."
            )
    except BaseException:
        # Partial output never replaces the user's file.
        if os.path.isfile(path):
            os.remove(path)
        if backup is not None:
            os.replace(backup, path)
        raise
    if backup is not None:
        try:
            os.remove(backup)
        except OSError:
            logger.warning("Could not remove backup %s after a successful write", backup)


def size_text(path: str) -> str:
    size = os.path.getsize(path)
    if size > 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size > 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} bytes"
