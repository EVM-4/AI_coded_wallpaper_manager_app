"""
Windows startup registration and clean uninstall helpers.

This module uses Python's built-in `winreg` library (no extra packages or
administrator privileges required) to toggle starting Wallpaper Manager quietly
with Windows, and safely removes all app data and startup entries when the
user wants to delete the app completely.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows fallback
    winreg = None  # type: ignore[assignment]

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_VALUE_NAME = "WallpaperManager"

logger = logging.getLogger("wallpaper_manager.windows")


def build_startup_command(app_script_path: Path | None = None) -> str:
    """
    Build the exact command Windows should run at login.

    Adds `--tray` so the app opens quietly in the system tray instead of
    popping a window up every time the user turns on their computer.
    """
    if getattr(sys, "frozen", False):
        # Running as the packaged WallpaperManager.exe
        return f'"{Path(sys.executable).resolve()}" --tray'

    # Running from Python source: prefer pythonw.exe so no terminal window shows.
    script = (
        app_script_path.resolve()
        if app_script_path is not None
        else (Path(__file__).resolve().parent / "app.py")
    )
    python_exe = Path(sys.executable).resolve()
    pythonw_exe = python_exe.with_name("pythonw.exe")
    runner = pythonw_exe if pythonw_exe.exists() else python_exe
    return f'"{runner}" "{script}" --tray'


def is_startup_enabled() -> bool:
    """
    Check whether Wallpaper Manager is currently set to start with Windows.
    Returns False by default or if the registry entry does not exist.
    """
    if winreg is None:
        return False

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ
        ) as key:
            value, _ = winreg.QueryValueEx(key, STARTUP_VALUE_NAME)
            return bool(isinstance(value, str) and value.strip())
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.warning("Could not read Windows startup registry entry: %s", exc)
        return False


def set_startup_enabled(
    enabled: bool, app_script_path: Path | None = None
) -> None:
    """
    Enable or disable automatic startup in the current user's Windows Registry
    (HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run).
    """
    if winreg is None:
        raise OSError("Windows startup settings are only supported on Windows.")

    if enabled:
        command = build_startup_command(app_script_path=app_script_path)
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, STARTUP_VALUE_NAME, 0, winreg.REG_SZ, command)
        logger.info("Enabled Windows startup: %s", command)
    else:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, STARTUP_VALUE_NAME)
            logger.info("Removed Windows startup registry entry.")
        except FileNotFoundError:
            # Already absent — nothing to remove.
            pass


def release_log_file_handles() -> None:
    """
    Close all open log file handlers so Windows allows deleting the
    %APPDATA%\\WallpaperManager folder without 'file in use' errors.
    """
    root_logger = logging.getLogger("wallpaper_manager")
    for handler in list(root_logger.handlers):
        try:
            handler.flush()
            handler.close()
        except Exception:
            pass
        root_logger.removeHandler(handler)


def cleanup_app_data_and_startup(
    app_data_dir: Path,
    disable_startup_fn: Callable[[], None] | None = None,
) -> list[str]:
    """
    Remove everything Wallpaper Manager stored outside the .exe itself:
    1. Remove the Windows startup registry entry (if enabled).
    2. Close open log file handles.
    3. Delete the %APPDATA%\\WallpaperManager folder (config, cache, logs).

    Returns a list of plain-English warnings if anything could not be removed.
    """
    warnings: list[str] = []

    try:
        if disable_startup_fn is not None:
            disable_startup_fn()
        else:
            set_startup_enabled(False)
    except OSError as exc:
        warnings.append(f"Could not remove Windows startup entry: {exc}")

    # Close log files before deleting the directory they live inside.
    release_log_file_handles()

    if app_data_dir.exists():
        try:
            shutil.rmtree(app_data_dir)
        except OSError as exc:
            warnings.append(
                f"Could not delete app data folder '{app_data_dir}': {exc}"
            )

    return warnings


def get_install_target_path() -> Path:
    """
    Return the path to the file/folder the user should delete to finish
    removing the app (`WallpaperManager.exe` when packaged, or the source folder).
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return Path(__file__).resolve().parent


def open_location_for_deletion(target_path: Path) -> None:
    """
    Open Windows Explorer with the executable highlighted (or open the app
    folder when running from Python source) so the user can delete it easily.
    """
    try:
        if target_path.is_file():
            subprocess.Popen(["explorer", "/select,", str(target_path)])
        elif target_path.is_dir():
            os.startfile(str(target_path))  # type: ignore[attr-defined]
    except Exception:
        pass
