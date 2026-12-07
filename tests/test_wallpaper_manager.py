"""
Automated unit tests for Windows Wallpaper Manager.

These tests verify configuration persistence, folder scanning, image validation,
24-hour Time of Day transitions (including midnight rollover and sleep/wake),
Slideshow intervals (including custom minutes and anti-burst wake handling),
and clean mode switching without modifying your real Windows desktop wallpaper.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from PIL import Image

# Ensure the WallpaperManager folder is importable regardless of working dir.
APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from config_manager import DEFAULT_CONFIG, configure_logging, load_config, save_config
from windows_integration import (
    build_startup_command,
    cleanup_app_data_and_startup,
)
from scheduler import (
    CUSTOM_INTERVAL_OPTION,
    MODE_SLIDESHOW,
    MODE_TIME_OF_DAY,
    ONCE_PER_PERIOD_OPTION,
    ScheduleValidationError,
    WallpaperController,
    get_active_period_instance,
    resolve_slideshow_interval_minutes,
    validate_time_of_day_times,
)
from wallpaper_service import (
    WallpaperError,
    scan_image_folder,
    set_wallpaper_from_folder,
)


def create_test_image(path: Path, color: tuple[int, int, int] = (20, 80, 160), mode: str = "RGB") -> Path:
    """Helper to generate a tiny real image file on disk for testing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new(mode, (32, 32), color=color)
    img.save(path)
    return path


class ConfigManagerTests(unittest.TestCase):
    def test_missing_config_returns_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config(Path(tmp) / "missing.json")
            self.assertEqual(cfg, DEFAULT_CONFIG)

    def test_save_and_load_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "WallpaperManager" / "config.json"
            sample = dict(DEFAULT_CONFIG)
            sample.update(
                {
                    "morning_folder": "C:/Wallpapers/Morning",
                    "afternoon_folder": "C:/Wallpapers/Afternoon",
                    "night_folder": "C:/Wallpapers/Night",
                    "morning_start": "05:30",
                    "afternoon_start": "13:00",
                    "night_start": "20:15",
                    "slideshow_folder": "C:/Wallpapers/Slides",
                    "slideshow_interval_option": CUSTOM_INTERVAL_OPTION,
                    "slideshow_custom_minutes": 12,
                    "active_mode": MODE_SLIDESHOW,
                    "is_running": True,
                }
            )
            self.assertTrue(save_config(sample, cfg_path))
            loaded = load_config(cfg_path)
            self.assertEqual(loaded, sample)

    def test_corrupted_json_falls_back_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text("{not valid json!!!", encoding="utf-8")
            loaded = load_config(cfg_path)
            self.assertEqual(loaded, DEFAULT_CONFIG)


class WallpaperServiceTests(unittest.TestCase):
    def test_missing_and_empty_folders_raise_friendly_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist"
            with self.assertRaises(WallpaperError):
                scan_image_folder(missing)

            empty = Path(tmp) / "empty"
            empty.mkdir()
            (empty / "notes.txt").write_text("not an image", encoding="utf-8")
            (empty / "subfolder").mkdir()
            with self.assertRaises(WallpaperError):
                scan_image_folder(empty)

    def test_scans_supported_formats_and_skips_corrupted_images(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "pics"
            cache_dir = Path(tmp) / "cache"
            good_img = create_test_image(folder / "valid.png")
            bad_img = folder / "broken.jpg"
            bad_img.write_bytes(b"corrupted image bytes")

            applied_calls: list[Path] = []

            def fake_setter(p: Path) -> None:
                applied_calls.append(p)

            selected, applied = set_wallpaper_from_folder(
                folder, cache_dir, setter=fake_setter
            )
            self.assertEqual(selected, good_img)
            self.assertEqual(applied, good_img)
            self.assertEqual(applied_calls, [good_img])

    def test_unusual_color_mode_converts_to_cache_without_touching_original(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "pics"
            folder.mkdir(parents=True, exist_ok=True)
            cache_dir = Path(tmp) / "cache"
            palette_img = folder / "palette.png"
            # Mode "P" (paletted) triggers safe conversion to cached RGB BMP
            Image.new("P", (32, 32)).save(palette_img)
            original_bytes = palette_img.read_bytes()

            applied_calls: list[Path] = []
            selected, applied = set_wallpaper_from_folder(
                folder, cache_dir, setter=applied_calls.append
            )
            self.assertEqual(selected, palette_img)
            self.assertEqual(applied, cache_dir / "prepared_wallpaper.bmp")
            self.assertTrue(applied.exists())
            self.assertEqual(palette_img.read_bytes(), original_bytes)

    def test_single_image_folder_and_bmp_fallback_on_windows_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "single"
            cache_dir = Path(tmp) / "cache"
            only_img = create_test_image(folder / "only.jpg")

            attempts: list[Path] = []

            def flaky_then_ok_setter(p: Path) -> None:
                attempts.append(p)
                if p == only_img:
                    raise WallpaperError("Simulated Windows rejection on raw JPG")

            selected, applied = set_wallpaper_from_folder(
                folder, cache_dir, setter=flaky_then_ok_setter
            )
            self.assertEqual(selected, only_img)
            self.assertEqual(applied, cache_dir / "prepared_wallpaper.bmp")
            self.assertEqual(attempts, [only_img, cache_dir / "prepared_wallpaper.bmp"])


class SchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.cache_dir = self.root / "cache"

        self.morning_dir = self.root / "morning"
        self.afternoon_dir = self.root / "afternoon"
        self.night_dir = self.root / "night"
        self.slide_dir = self.root / "slideshow"

        self.morning_img = create_test_image(self.morning_dir / "m1.jpg")
        self.afternoon_img = create_test_image(self.afternoon_dir / "a1.png")
        self.night_img = create_test_image(self.night_dir / "n1.bmp")
        self.slide_img1 = create_test_image(self.slide_dir / "s1.jpg", color=(10, 10, 10))
        self.slide_img2 = create_test_image(self.slide_dir / "s2.jpg", color=(200, 200, 200))

        self.applied_history: list[Path] = []

        def fake_setter(p: Path) -> None:
            self.applied_history.append(p)

        self.controller = WallpaperController(
            cache_dir=self.cache_dir,
            wallpaper_applier=lambda folder, cache, exclude_path=None: set_wallpaper_from_folder(
                folder, cache, exclude_path=exclude_path, setter=fake_setter
            ),
        )

        self.config = dict(DEFAULT_CONFIG)
        self.config.update(
            {
                "morning_folder": str(self.morning_dir),
                "afternoon_folder": str(self.afternoon_dir),
                "night_folder": str(self.night_dir),
                "morning_start": "06:00",
                "afternoon_start": "12:00",
                "night_start": "19:00",
                "slideshow_folder": str(self.slide_dir),
                "slideshow_interval_option": "5 minutes",
                "slideshow_custom_minutes": 10,
                "active_mode": MODE_TIME_OF_DAY,
            }
        )

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_time_validation_requires_chronological_hhmm(self) -> None:
        m, a, n = validate_time_of_day_times("06:00", "12:00", "19:00")
        self.assertEqual((m.hour, a.hour, n.hour), (6, 12, 19))

        with self.assertRaises(ScheduleValidationError):
            validate_time_of_day_times("6:00", "12:00", "19:00")
        with self.assertRaises(ScheduleValidationError):
            validate_time_of_day_times("12:00", "12:00", "19:00")
        with self.assertRaises(ScheduleValidationError):
            validate_time_of_day_times("14:00", "12:00", "19:00")

    def test_midnight_rollover_keeps_same_night_instance(self) -> None:
        m, a, n = validate_time_of_day_times("06:00", "12:00", "19:00")
        before_midnight = datetime(2026, 12, 3, 23, 59)
        after_midnight = datetime(2026, 12, 4, 0, 5)

        p1, start1 = get_active_period_instance(before_midnight, m, a, n)
        p2, start2 = get_active_period_instance(after_midnight, m, a, n)
        self.assertEqual(p1, "night")
        self.assertEqual(p2, "night")
        self.assertEqual(start1, start2)

    def test_time_of_day_transitions_no_repeats_and_multiday_wake(self) -> None:
        t1 = datetime(2026, 12, 3, 8, 0)
        selected = self.controller.start_or_apply(self.config, now=t1)
        self.assertEqual(selected, self.morning_img)
        self.assertEqual(len(self.applied_history), 1)

        # Still morning -> must NOT re-change wallpaper
        self.assertIsNone(self.controller.tick(self.config, now=datetime(2026, 12, 3, 11, 30)))
        self.assertEqual(len(self.applied_history), 1)

        # Crosses into afternoon -> changes once
        changed = self.controller.tick(self.config, now=datetime(2026, 12, 3, 12, 0))
        self.assertEqual(changed, self.afternoon_img)

        # Crosses into night, then past midnight -> changes at 19:00, NOT at 00:05
        changed_night = self.controller.tick(self.config, now=datetime(2026, 12, 3, 19, 1))
        self.assertEqual(changed_night, self.night_img)
        self.assertIsNone(self.controller.tick(self.config, now=datetime(2026, 12, 4, 0, 5)))

        # PC sleeps until Morning of next day -> transitions to morning
        changed_next_morning = self.controller.tick(
            self.config, now=datetime(2026, 12, 4, 7, 15)
        )
        self.assertEqual(changed_next_morning, self.morning_img)

    def test_slideshow_custom_interval_no_repeat_and_sleep_protection(self) -> None:
        self.assertEqual(resolve_slideshow_interval_minutes("1 hour", 10), 60)
        self.assertEqual(resolve_slideshow_interval_minutes(CUSTOM_INTERVAL_OPTION, "7"), 7)
        with self.assertRaises(ScheduleValidationError):
            resolve_slideshow_interval_minutes(CUSTOM_INTERVAL_OPTION, "0")
        with self.assertRaises(ScheduleValidationError):
            resolve_slideshow_interval_minutes(CUSTOM_INTERVAL_OPTION, "abc")

        self.config["active_mode"] = MODE_SLIDESHOW
        self.config["slideshow_interval_option"] = CUSTOM_INTERVAL_OPTION
        self.config["slideshow_custom_minutes"] = 2

        first = self.controller.start_or_apply(self.config, monotonic_now=100.0)
        self.assertIn(first, {self.slide_img1, self.slide_img2})

        # Before 2 minutes (120s) -> no change
        self.assertIsNone(self.controller.tick(self.config, monotonic_now=219.0))

        # After 2 minutes -> changes once and avoids repeating `first`
        second = self.controller.tick(self.config, monotonic_now=220.0)
        self.assertIsNotNone(second)
        self.assertNotEqual(second, first)

        # Simulate long sleep (2 hours = 7200s later) -> only ONE change, no burst
        count_before = len(self.applied_history)
        third = self.controller.tick(self.config, monotonic_now=7420.0)
        self.assertIsNotNone(third)
        self.assertEqual(len(self.applied_history), count_before + 1)
        # Immediately after wake tick, next interval is 120s away
        self.assertIsNone(self.controller.tick(self.config, monotonic_now=7421.0))

    def test_mode_switching_stops_previous_and_preserves_settings(self) -> None:
        self.controller.start_or_apply(
            self.config, now=datetime(2026, 12, 3, 9, 0), monotonic_now=10.0
        )
        gen_before = self.controller.state.generation

        switched = self.controller.switch_mode(
            MODE_SLIDESHOW,
            self.config,
            now=datetime(2026, 12, 3, 9, 5),
            monotonic_now=20.0,
        )
        self.assertIn(switched, {self.slide_img1, self.slide_img2})
        self.assertGreater(self.controller.state.generation, gen_before)
        self.assertEqual(self.controller.state.active_mode, MODE_SLIDESHOW)
        # Time of Day folder settings are untouched
        self.assertEqual(self.config["morning_folder"], str(self.morning_dir))

        # Switch back to Time of Day
        switched_back = self.controller.switch_mode(
            MODE_TIME_OF_DAY,
            self.config,
            now=datetime(2026, 12, 3, 14, 0),
            monotonic_now=30.0,
        )
        self.assertEqual(switched_back, self.afternoon_img)
        self.assertEqual(self.controller.state.active_mode, MODE_TIME_OF_DAY)
        self.assertIsNone(self.controller.state.next_slideshow_monotonic)

    def test_time_of_day_per_period_slideshow_and_sleep_protection(self) -> None:
        morning_img2 = create_test_image(self.morning_dir / "m2.jpg", color=(90, 120, 40))
        night_img2 = create_test_image(self.night_dir / "n2.bmp", color=(15, 25, 60))

        # Morning cycles every 2 minutes (Custom), Afternoon stays Once per period,
        # Night cycles every 5 minutes.
        self.config["morning_interval_option"] = CUSTOM_INTERVAL_OPTION
        self.config["morning_custom_minutes"] = 2
        self.config["afternoon_interval_option"] = ONCE_PER_PERIOD_OPTION
        self.config["night_interval_option"] = "5 minutes"

        first = self.controller.start_or_apply(
            self.config, now=datetime(2026, 12, 3, 8, 0), monotonic_now=100.0
        )
        self.assertIn(first, {self.morning_img, morning_img2})

        # Before 2 minutes -> no change
        self.assertIsNone(
            self.controller.tick(
                self.config, now=datetime(2026, 12, 3, 8, 1, 59), monotonic_now=219.0
            )
        )
        # After 2 minutes -> cycles to the other Morning image
        second = self.controller.tick(
            self.config, now=datetime(2026, 12, 3, 8, 2, 0), monotonic_now=220.0
        )
        self.assertIn(second, {self.morning_img, morning_img2})
        self.assertNotEqual(second, first)

        # Enter Afternoon (Once per period) -> switches immediately, then stops cycling
        afternoon_first = self.controller.tick(
            self.config, now=datetime(2026, 12, 3, 12, 0), monotonic_now=500.0
        )
        self.assertEqual(afternoon_first, self.afternoon_img)
        self.assertIsNone(self.controller.state.next_tod_cycle_monotonic)
        self.assertIsNone(
            self.controller.tick(
                self.config, now=datetime(2026, 12, 3, 14, 0), monotonic_now=7700.0
            )
        )

        # Enter Night (5 minutes) -> switches immediately, then cycles past midnight
        night_first = self.controller.tick(
            self.config, now=datetime(2026, 12, 3, 23, 58), monotonic_now=8000.0
        )
        self.assertIn(night_first, {self.night_img, night_img2})

        # 5 minutes later (00:03 next day, still Night) -> cycles once to other Night image
        night_second = self.controller.tick(
            self.config, now=datetime(2026, 12, 4, 0, 3), monotonic_now=8300.0
        )
        self.assertIn(night_second, {self.night_img, night_img2})
        self.assertNotEqual(night_second, night_first)

        # Long sleep (1 hour later, still Night) -> only ONE wake update, no burst
        count_before = len(self.applied_history)
        night_third = self.controller.tick(
            self.config, now=datetime(2026, 12, 4, 1, 3), monotonic_now=11900.0
        )
        self.assertIsNotNone(night_third)
        self.assertEqual(len(self.applied_history), count_before + 1)
        self.assertIsNone(
            self.controller.tick(
                self.config, now=datetime(2026, 12, 4, 1, 3, 5), monotonic_now=11905.0
            )
        )


class WindowsIntegrationTests(unittest.TestCase):
    def test_startup_command_includes_tray_flag(self) -> None:
        cmd = build_startup_command(APP_DIR / "app.py")
        self.assertIn("--tray", cmd)
        self.assertIn("app.py", cmd)

    def test_cleanup_removes_app_data_even_with_open_log_handler(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_data = Path(tmp) / "WallpaperManager"
            configure_logging(app_data)
            save_config(DEFAULT_CONFIG, app_data / "config.json")
            (app_data / "cache").mkdir(parents=True, exist_ok=True)
            (app_data / "cache" / "prepared_wallpaper.bmp").write_bytes(b"bmp")

            startup_removed = False

            def fake_disable_startup() -> None:
                nonlocal startup_removed
                startup_removed = True

            warnings = cleanup_app_data_and_startup(
                app_data, disable_startup_fn=fake_disable_startup
            )
            self.assertEqual(warnings, [])
            self.assertTrue(startup_removed)
            self.assertFalse(app_data.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
