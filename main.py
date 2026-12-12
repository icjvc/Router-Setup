"""Entry point for B525 LTE Setup (Windows, GUI, no console)."""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import tempfile
import traceback
import tkinter as tk
from logging.handlers import RotatingFileHandler
from tkinter import messagebox


def _log_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    path = os.path.join(base, "B525 Auto Setup", "logs")
    os.makedirs(path, exist_ok=True)
    return path


def _setup_logging() -> str:
    log_file = os.path.join(_log_dir(), "app.log")
    handler = RotatingFileHandler(
        log_file, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    return log_file


def _set_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _show_fatal(message: str) -> None:
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("B525 LTE Setup", message)
        root.destroy()
    except Exception:
        pass


def _run_session_janitor(argv: list[str]) -> int:
    """Detached helper: log out the cached session after the reuse window."""
    try:
        index = argv.index("--session-janitor")
        timestamp = float(argv[index + 1])
        cache_path = argv[index + 2] if len(argv) > index + 2 else None
    except (ValueError, IndexError):
        return 2
    from router_client import run_session_janitor

    try:
        run_session_janitor(timestamp, cache_path)
    except Exception:
        pass
    return 0


def main() -> None:
    if "--session-janitor" in sys.argv:
        raise SystemExit(_run_session_janitor(sys.argv))

    log_file = _setup_logging()
    _set_dpi_awareness()
    logging.info("Starting B525 LTE Setup; log=%s", log_file)

    from ui import App

    root = tk.Tk()

    def report_callback_exception(exc_type, exc_value, exc_tb) -> None:  # type: ignore[no-untyped-def]
        detail = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logging.error("Tk callback error:\n%s", detail)
        messagebox.showerror(
            "B525 LTE Setup",
            f"An unexpected interface error occurred.\n\n{exc_value}\n\nLog: {log_file}",
        )

    root.report_callback_exception = report_callback_exception  # type: ignore[assignment]
    App(root)
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        logging.exception("Fatal startup error")
        _show_fatal(
            f"B525 LTE Setup could not start.\n\n{exc}\n\n"
            f"See the log in %LOCALAPPDATA%\\B525 Auto Setup\\logs."
        )
        raise SystemExit(1) from exc
