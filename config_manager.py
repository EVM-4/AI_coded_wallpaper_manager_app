"""
Configuration and logging helper for Windows Wallpaper Manager.

This module saves and loads the user's preferences (folders, transition times,
slideshow interval, and active mode) in a JSON file inside the user's Windows
AppData folder (%APPDATA%\\WallpaperManager\\config.json). Storing settings
there ensures the app still works even if the .exe is placed in a read-only
folder such as Program Files.
"""

from __future__ import annotations

import json
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

# Default settings used when the app runs for the first time or if config.json
# is missing or corrupted.
DEFAULT_CONFIG: dict[str, Any] = {
    "morning_folder": "",
    "afternoon_folder": "",
    "night_folder": "",
    "morning_start": "06:00",
    "afternoon_start": "12:00",
    "night_start": "19:00",
    "morning_interval_option": "Once per period",
    "morning_custom_minutes": 10,
    "afternoon_interval_option": "Once per period",
    "afternoon_custom_minutes": 10,
    "night_interval_option": "Once per period",
    "night_custom_minutes": 10,
    "slideshow_folder": "",
    "slideshow_interval_option": "5 minutes",
    "slideshow_custom_minutes": 10,
    "active_mode": "time_of_day",
    "is_running": False,
}

VALID_MODES = {"time_of_day", "slideshow"}
VALID_INTERVAL_OPTIONS = {
    "1 minute",
    "5 minutes",
    "15 minutes",
    "30 minutes",
    "1 hour",
    "Custom",
}
VALID_TOD_INTERVAL_OPTIONS = {"Once per period"} | VALID_INTERVAL_OPTIONS


def get_app_data_dir() -> Path:
    """
    Return the writable folder where this app stores its config, cache, and logs.

    On Windows this resolves to %APPDATA%\\WallpaperManager. If APPDATA is not
    defined in the environment, we fall back to the user's home Roaming folder.
    """
    appdata = os.environ.get("APPDATA")
    if appdata:
        base_dir = Path(appdata)
    else:
        base_dir = Path.home() / "AppData" / "Roaming"
    return base_dir / "WallpaperManager"


def get_config_path(app_data_dir: Path | None = None) -> Path:
    """Return the full path to config.json inside the app-data folder."""
    base = app_data_dir if app_data_dir is not None else get_app_data_dir()
    return base / "config.json"


def get_cache_dir(app_data_dir: Path | None = None) -> Path:
    """Return the folder used to store temporary converted wallpaper images."""
    base = app_data_dir if app_data_dir is not None else get_app_data_dir()
    return base / "cache"


def configure_logging(app_data_dir: Path | None = None) -> Path:
    """
    Set up lightweight rotating file logging so errors can be inspected without
    needing a console window.
    """
    base = app_data_dir if app_data_dir is not None else get_app_data_dir()
    base.mkdir(parents=True, exist_ok=True)
    log_path = base / "wallpaper_manager.log"

    root_logger = logging.getLogger("wallpaper_manager")
    root_logger.setLevel(logging.INFO)

    # Avoid adding duplicate handlers if configure_logging is called more than once.
    if not root_logger.handlers:
        handler = RotatingFileHandler(
            log_path,
            maxBytes=256 * 1024,  # Keep log file under ~256 KB
            backupCount=2,
            encoding="utf-8",
        )
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
        )
        handler.setFormatter(formatter)
        root_logger.addHandler(handler)

    return log_path


def sanitize_config(raw_data: Any) -> dict[str, Any]:
    """
    Clean up loaded JSON data and fill in safe defaults for any missing or
    invalid fields so a corrupted config file never crashes the app.
    """
    cleaned = dict(DEFAULT_CONFIG)
    if not isinstance(raw_data, dict):
        return cleaned

    # String folder paths and HH:MM strings
    for key in (
        "morning_folder",
        "afternoon_folder",
        "night_folder",
        "morning_start",
        "afternoon_start",
        "night_start",
        "slideshow_folder",
    ):
        value = raw_data.get(key)
        if isinstance(value, str):
            cleaned[key] = value.strip()

    # Time of Day per-period cycling options
    for period in ("morning", "afternoon", "night"):
        opt_key = f"{period}_interval_option"
        min_key = f"{period}_custom_minutes"
        opt_val = raw_data.get(opt_key)
        if isinstance(opt_val, str) and opt_val in VALID_TOD_INTERVAL_OPTIONS:
            cleaned[opt_key] = opt_val

        min_val = raw_data.get(min_key)
        if isinstance(min_val, int) and not isinstance(min_val, bool):
            if 1 <= min_val <= 1440:
                cleaned[min_key] = min_val

    # Slideshow preset dropdown option
    interval_option = raw_data.get("slideshow_interval_option")
    if isinstance(interval_option, str) and interval_option in VALID_INTERVAL_OPTIONS:
        cleaned["slideshow_interval_option"] = interval_option

    # Custom interval in minutes (must be a positive integer)
    custom_minutes = raw_data.get("slideshow_custom_minutes")
    if isinstance(custom_minutes, int) and not isinstance(custom_minutes, bool):
        if 1 <= custom_minutes <= 1440:
            cleaned["slideshow_custom_minutes"] = custom_minutes

    # Selected mode
    active_mode = raw_data.get("active_mode")
    if isinstance(active_mode, str) and active_mode in VALID_MODES:
        cleaned["active_mode"] = active_mode

    # Whether automatic switching was active before closing
    is_running = raw_data.get("is_running")
    if isinstance(is_running, bool):
        cleaned["is_running"] = is_running

    return cleaned


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """
    Load settings from config.json.

    If the file does not exist, cannot be read, or contains broken JSON, this
    logs a warning and safely returns DEFAULT_CONFIG.
    """
    path = config_path if config_path is not None else get_config_path()
    logger = logging.getLogger("wallpaper_manager.config")

    if not path.exists():
        return dict(DEFAULT_CONFIG)

    try:
        raw_text = path.read_text(encoding="utf-8")
        raw_data = json.loads(raw_text)
        return sanitize_config(raw_data)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("Could not read config at %s (%s). Using defaults.", path, exc)
        return dict(DEFAULT_CONFIG)


def save_config(config: dict[str, Any], config_path: Path | None = None) -> bool:
    """
    Save settings to config.json safely.

    Writes to a temporary file first and replaces config.json so a crash or
    power cut mid-write will not leave a half-written JSON file behind.
    """
    path = config_path if config_path is not None else get_config_path()
    logger = logging.getLogger("wallpaper_manager.config")
    cleaned = sanitize_config(config)

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(cleaned, indent=2), encoding="utf-8")
        temp_path.replace(path)
        return True
    except OSError as exc:
        logger.error("Failed to save config to %s: %s", path, exc)
        return False
