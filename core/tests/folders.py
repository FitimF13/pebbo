"""Move a folder that was written a moment ago."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any


def move_folder(source: Any, target: Any, replace: Callable[[Any, Any], None] = os.replace) -> None:
    """Rename a folder. Windows refuses for a moment while another program, such as a virus
    scanner, still looks at the files written to it. A folder that stays in use fails the test."""
    for _ in range(50):
        try:
            return replace(source, target)
        except PermissionError:
            time.sleep(0.1)
    replace(source, target)
