"""
Wallpaper scanning, validation, and Windows desktop update logic.

This module replaces the hardcoded file lists in the original 2023 script with
safe folder scanning, Pillow-based image verification, non-destructive caching
for tricky image formats, and verified Windows API calls via ctypes.
"""

from __future__ import annotations

import ctypes
import logging
import random
from pathlib import Path
from typing import Callable

from PIL import Image, UnidentifiedImageError

# Supported Windows wallpaper file extensions (checked case-insensitively).
SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp"}

# Windows API constants for SystemParametersInfoW:
# 20 = SPI_SETDESKWALLPAPER (change the desktop background image)
#  3 = SPIF_UPDATEINIFILE (1) | SPIF_SENDCHANGE (2) -> persist and notify Windows
SPI_SETDESKWALLPAPER = 20
SPIF_UPDATE_AND_NOTIFY = 3

logger = logging.getLogger("wallpaper_manager.wallpaper")


class WallpaperError(Exception):
    """Friendly error raised when a folder or image cannot be used as wallpaper."""


def scan_image_folder(folder_path: str | Path) -> list[Path]:
    """
    Find all supported image files directly inside the given folder.

    Non-image files and subfolders are ignored cleanly. Raises WallpaperError
    with a plain-English message if the folder is missing or has no images.
    """
    folder_str = str(folder_path).strip()
    if not folder_str:
        raise WallpaperError("Please choose a wallpaper folder first.")

    folder = Path(folder_str)
    if not folder.exists():
        raise WallpaperError(f"Folder not found: {folder}")
    if not folder.is_dir():
        raise WallpaperError(f"Selected path is not a folder: {folder}")

    try:
        entries = list(folder.iterdir())
    except OSError as exc:
        raise WallpaperError(f"Could not open folder '{folder}': {exc}") from exc

    # Keep only regular files whose extension matches JPG, JPEG, PNG, or BMP.
    images = sorted(
        entry
        for entry in entries
        if entry.is_file() and entry.suffix.lower() in SUPPORTED_EXTENSIONS
    )

    if not images:
        raise WallpaperError(
            f"No supported images (.jpg, .jpeg, .png, .bmp) found in:\n{folder}"
        )

    return images


def build_candidate_order(
    images: list[Path], exclude_path: str | Path | None = None
) -> list[Path]:
    """
    Shuffle candidate images while avoiding an immediate repeat when possible.

    If there are multiple images in the folder and `exclude_path` matches the
    most recently shown image, we put all *other* images first and keep
    `exclude_path` at the very end as a last-resort fallback (in case every
    other file turns out to be corrupted).
    """
    if not images:
        return []

    exclude_resolved = str(Path(exclude_path)) if exclude_path else None
    others = [img for img in images if str(img) != exclude_resolved]
    excluded = [img for img in images if str(img) == exclude_resolved]

    random.shuffle(others)
    return others + excluded


def verify_and_prepare_image(image_path: Path, cache_dir: Path) -> tuple[Path, bool]:
    """
    Check that `image_path` is a real, readable image using Pillow.

    Returns (path_to_apply, was_converted):
    - For normal RGB/RGBA/L images, returns the original `image_path` untouched.
    - For unusual color modes (such as CMYK JPEGs) that Windows can reject,
      saves a clean RGB BMP copy inside `cache_dir` so the user's original
      file is never modified.
    """
    if not image_path.exists():
        raise WallpaperError(f"Image file was removed or is unavailable: {image_path}")

    try:
        # First pass: verify file structure is not truncated/corrupted.
        with Image.open(image_path) as probe:
            probe.verify()

        # Second pass: open again to inspect pixel mode and dimensions.
        with Image.open(image_path) as img:
            img.load()
            if img.width <= 0 or img.height <= 0:
                raise WallpaperError(f"Image has invalid dimensions: {image_path.name}")

            # Standard RGB, RGBA, and grayscale images work directly on Windows.
            if img.mode in ("RGB", "RGBA", "L"):
                return image_path, False

            # Convert uncommon modes (e.g. CMYK, P, I;16) to a safe RGB BMP copy.
            return convert_to_cached_bmp(image_path, cache_dir), True

    except WallpaperError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise WallpaperError(
            f"Image '{image_path.name}' is corrupted or unreadable: {exc}"
        ) from exc


def convert_to_cached_bmp(image_path: Path, cache_dir: Path) -> Path:
    """
    Convert an image into a Windows-friendly RGB BMP stored in `cache_dir`.

    We overwrite a single cached filename ('prepared_wallpaper.bmp') so the
    cache never fills up the user's hard drive over time.
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached_path = cache_dir / "prepared_wallpaper.bmp"

    try:
        with Image.open(image_path) as img:
            rgb_img = img.convert("RGB")
            rgb_img.save(cached_path, format="BMP")
        return cached_path
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise WallpaperError(
            f"Could not convert '{image_path.name}' for Windows wallpaper use: {exc}"
        ) from exc


def apply_windows_wallpaper(image_path: Path) -> None:
    """
    Ask Windows to set the desktop wallpaper via SystemParametersInfoW.

    Raises WallpaperError if Windows rejects the call (returns 0).
    """
    if not hasattr(ctypes, "windll"):
        raise WallpaperError(
            "Windows wallpaper API is only available on Windows computers."
        )

    resolved = str(image_path.resolve())
    # SystemParametersInfoW returns non-zero on success, 0 on failure.
    succeeded = ctypes.windll.user32.SystemParametersInfoW(
        SPI_SETDESKWALLPAPER,
        0,
        resolved,
        SPIF_UPDATE_AND_NOTIFY,
    )
    if not succeeded:
        error_code = ctypes.GetLastError()
        raise WallpaperError(
            f"Windows rejected the wallpaper change (error code {error_code})."
        )


def set_wallpaper_from_folder(
    folder_path: str | Path,
    cache_dir: Path,
    exclude_path: str | Path | None = None,
    setter: Callable[[Path], None] | None = None,
) -> tuple[Path, Path]:
    """
    Pick a valid image from `folder_path` and apply it as the desktop wallpaper.

    If a particular file in the folder is corrupted or disappears mid-run, this
    skips it and tries the remaining files before giving up.
    Returns (original_image_path, applied_path).
    """
    images = scan_image_folder(folder_path)
    candidates = build_candidate_order(images, exclude_path=exclude_path)
    apply_fn = setter if setter is not None else apply_windows_wallpaper

    last_error: Exception | None = None

    for candidate in candidates:
        try:
            prepared_path, was_converted = verify_and_prepare_image(candidate, cache_dir)
            try:
                apply_fn(prepared_path)
                logger.info("Applied wallpaper: %s", candidate)
                return candidate, prepared_path
            except WallpaperError as direct_err:
                # If Windows rejected the original JPG/PNG directly, try once more
                # using a safe converted BMP copy in the cache directory.
                if not was_converted:
                    logger.warning(
                        "Direct wallpaper apply failed for %s (%s). Retrying via BMP cache.",
                        candidate,
                        direct_err,
                    )
                    cached_bmp = convert_to_cached_bmp(candidate, cache_dir)
                    apply_fn(cached_bmp)
                    logger.info("Applied wallpaper via BMP cache: %s", candidate)
                    return candidate, cached_bmp
                raise
        except WallpaperError as exc:
            logger.warning("Skipping candidate '%s': %s", candidate, exc)
            last_error = exc
            continue

    raise WallpaperError(
        f"Could not apply any image from '{folder_path}'. Last error: {last_error}"
    )
