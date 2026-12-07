"""
Entry point for Windows Wallpaper Manager.

Run this file directly during development (`python app.py`), or package it into
a standalone Windows executable with `build.bat` (PyInstaller --onefile --windowed).
"""

from __future__ import annotations

import ctypes
import logging
import sys
import tkinter as tk

from config_manager import configure_logging
from ui import WallpaperManagerApp


def set_windows_app_id() -> None:
    """
    Give the app its own Windows taskbar identity instead of grouping under
    generic 'python.exe' during development.
    """
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "Adhit.WallpaperManager.DesktopApp.1"
        )
    except Exception:
        pass


def main() -> None:
    """Initialize logging, create the main Tkinter window, and start the app."""
    configure_logging()
    logger = logging.getLogger("wallpaper_manager.app")

    # When launched automatically at Windows login via `--tray`, start hidden
    # in the system tray instead of popping the settings window open.
    start_in_tray = "--tray" in sys.argv[1:]
    logger.info("Starting Wallpaper Manager (start_in_tray=%s).", start_in_tray)

    set_windows_app_id()

    root = tk.Tk()
    WallpaperManagerApp(root, start_in_tray=start_in_tray)
    root.mainloop()

    logger.info("Wallpaper Manager exited cleanly.")


if __name__ == "__main__":
    main()
