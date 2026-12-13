"""Direct script & module entrypoint for the `shizhi` global CLI and MCP server.

When invoked directly (as used by the installed `shizhi.cmd` and `shizhi` shims),
this wrapper executes BEFORE `app/__init__.py`, so it:
1. Captures the caller's original working directory (for relative file args).
2. Temporarily switches CWD to `backend/` and silences stdout while importing
   `app.*` so import-time backend logs/prints never create stray `logs/` folders
   in the caller's workspace or corrupt `--json` / MCP stdio output.
3. Re-binds `app.utils.logger.console_handler` to `stderr` (WARNING level).
"""
from __future__ import annotations

import io
import logging
import os
from pathlib import Path
import sys


def _run() -> int:
    caller_cwd = Path.cwd().resolve()
    backend_dir = Path(__file__).resolve().parents[2]
    backend_str = str(backend_dir)
    if backend_str not in sys.path:
        sys.path.insert(0, backend_str)

    real_stdout = sys.stdout
    real_stderr = sys.stderr

    changed_cwd = False
    try:
        sys.stdout = io.StringIO()
        sys.stderr = io.StringIO()
        if backend_dir.is_dir() and caller_cwd != backend_dir.resolve():
            os.chdir(backend_dir)
            changed_cwd = True

        from app.cli.client import ShizhiClient
        from app.cli.commands import main
        import app.utils.logger as app_logger

        app_logger.console_handler.stream = real_stderr
        app_logger.console_handler.setLevel(logging.WARNING)
    finally:
        sys.stdout = real_stdout
        sys.stderr = real_stderr
        if changed_cwd:
            try:
                os.chdir(caller_cwd)
            except OSError:
                pass

    return main(client=ShizhiClient(caller_cwd=caller_cwd))


if __name__ == "__main__":
    raise SystemExit(_run())
