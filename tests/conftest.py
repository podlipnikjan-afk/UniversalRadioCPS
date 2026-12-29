"""Test setup: use the actual base Python Tcl/Tk installation on Windows."""
import os
import sys
import time
from pathlib import Path


def pytest_configure(config):
    config.addinivalue_line("markers", "gui: test that creates a real Tk window")


if sys.platform == "win32":
    tcl_root = Path(sys.base_prefix) / "tcl"
    for name, pattern, required in (
        ("TCL_LIBRARY", "tcl8*", "init.tcl"),
        ("TK_LIBRARY", "tk8*", "tk.tcl"),
    ):
        found = sorted(path for path in tcl_root.glob(pattern)
                       if (path / required).is_file())
        if found:
            # Do not inherit a stale Tcl path from another installation or build.
            os.environ[name] = str(found[-1])

import tkinter as _tk  # noqa: E402

_original_init = _tk.Tk.__init__


def _tk_init_with_retry(self, *args, **kwargs):
    for attempt in range(4):
        try:
            _original_init(self, *args, **kwargs)
            return
        except _tk.TclError as error:
            message = str(error).casefold()
            transient = any(marker in message for marker in
                            ("usable init.tcl", "usable tk.tcl", 'invalid command name "tcl_findlibrary"'))
            if sys.platform != "win32" or not transient or attempt == 3:
                raise
            # This retry only covers interpreter creation, never test assertions.
            time.sleep(0.5 * (attempt + 1))


_tk.Tk.__init__ = _tk_init_with_retry
