"""
Scheduling and mode-management logic for Windows Wallpaper Manager.

This module contains pure Python time and state logic with no GUI dependencies,
so every rule (24-hour period math, midnight rollover, sleep/wake handling,
slideshow intervals, and single-active-mode switching) can be verified by
automated tests.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, time as dt_time, timedelta
from pathlib import Path
from typing import Any, Callable

from wallpaper_service import WallpaperError, set_wallpaper_from_folder

MODE_TIME_OF_DAY = "time_of_day"
MODE_SLIDESHOW = "slideshow"

# Friendly preset intervals offered in Slideshow Mode.
SLIDESHOW_PRESETS_MINUTES: dict[str, int] = {
    "1 minute": 1,
    "5 minutes": 5,
    "15 minutes": 15,
    "30 minutes": 30,
    "1 hour": 60,
}
CUSTOM_INTERVAL_OPTION = "Custom"
ONCE_PER_PERIOD_OPTION = "Once per period"

PERIOD_LABELS = {
    "morning": "Morning",
    "afternoon": "Afternoon",
    "night": "Night",
}

logger = logging.getLogger("wallpaper_manager.scheduler")


class ScheduleValidationError(ValueError):
    """Raised when user-entered transition times or intervals are invalid."""


def parse_hhmm(value: str, field_name: str = "Time") -> dt_time:
    """
    Parse a strict 24-hour 'HH:MM' string (00:00 through 23:59) into a time object.
    """
    text = value.strip()
    parts = text.split(":")
    if len(parts) != 2 or len(parts[0]) != 2 or len(parts[1]) != 2:
        raise ScheduleValidationError(
            f"{field_name} must use 24-hour HH:MM format (for example, 06:00 or 19:30)."
        )

    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError as exc:
        raise ScheduleValidationError(
            f"{field_name} must contain only numbers in HH:MM format."
        ) from exc

    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ScheduleValidationError(
            f"{field_name} must be a valid 24-hour time between 00:00 and 23:59."
        )

    return dt_time(hour=hour, minute=minute)


def validate_time_of_day_times(
    morning_str: str, afternoon_str: str, night_str: str
) -> tuple[dt_time, dt_time, dt_time]:
    """
    Validate all three transition times and ensure they are distinct and in
    chronological order (Morning < Afternoon < Night) so the day has no gaps
    or overlaps.
    """
    morning_t = parse_hhmm(morning_str, "Morning start time")
    afternoon_t = parse_hhmm(afternoon_str, "Afternoon start time")
    night_t = parse_hhmm(night_str, "Night start time")

    if not (morning_t < afternoon_t < night_t):
        raise ScheduleValidationError(
            "Transition times must be distinct and in order: "
            "Morning < Afternoon < Night (for example 06:00, 12:00, 19:00)."
        )

    return morning_t, afternoon_t, night_t


def resolve_slideshow_interval_minutes(
    interval_option: str, custom_minutes: Any
) -> int:
    """
    Return the slideshow interval in whole minutes from either a preset label
    or the user's custom minutes input.
    """
    if interval_option in SLIDESHOW_PRESETS_MINUTES:
        return SLIDESHOW_PRESETS_MINUTES[interval_option]

    if interval_option != CUSTOM_INTERVAL_OPTION:
        raise ScheduleValidationError(
            f"Unknown slideshow interval option: {interval_option}"
        )

    try:
        # Reject booleans or empty strings cleanly
        if isinstance(custom_minutes, bool):
            raise ValueError("Boolean is not a valid minute count")
        minutes = int(str(custom_minutes).strip())
    except (ValueError, TypeError) as exc:
        raise ScheduleValidationError(
            "Custom interval must be a whole number of minutes (for example, 10)."
        ) from exc

    if minutes < 1 or minutes > 1440:
        raise ScheduleValidationError(
            "Custom interval must be between 1 and 1440 minutes (24 hours)."
        )

    return minutes


def resolve_tod_period_interval_minutes(
    interval_option: str, custom_minutes: Any, period_label: str
) -> int | None:
    """
    Resolve a Time-of-Day period's optional slideshow interval.

    Returns None when set to 'Once per period' (meaning change only when
    entering that period), or a whole number of minutes (1..1440) when cycling
    within that period is enabled.
    """
    if interval_option == ONCE_PER_PERIOD_OPTION:
        return None
    try:
        return resolve_slideshow_interval_minutes(interval_option, custom_minutes)
    except ScheduleValidationError as exc:
        raise ScheduleValidationError(f"{period_label}: {exc}") from exc


def get_active_period_instance(
    now: datetime,
    morning_t: dt_time,
    afternoon_t: dt_time,
    night_t: dt_time,
) -> tuple[str, datetime]:
    """
    Determine which time-of-day period is active at `now`, plus the exact
    date-and-time when *this specific period instance* began.

    Returning the exact start datetime solves two tricky edge cases cleanly:
    1. Midnight rollover: 23:59 and 00:05 both belong to the *same* Night
       instance (which started at yesterday/today's night_t), so crossing
       midnight does NOT randomly re-change the wallpaper.
    2. Sleep / multi-day runs: If the computer sleeps from Monday 08:00 to
       Tuesday 08:00, Tuesday's Morning started on Tuesday 06:00 rather than
       Monday 06:00, so the app knows a fresh Morning period has begun.
    """
    current_t = now.time()
    today = now.date()

    if current_t < morning_t:
        # Between 00:00 and morning_start: still in the Night that started yesterday.
        period_start = datetime.combine(today - timedelta(days=1), night_t)
        return "night", period_start
    if current_t < afternoon_t:
        period_start = datetime.combine(today, morning_t)
        return "morning", period_start
    if current_t < night_t:
        period_start = datetime.combine(today, afternoon_t)
        return "afternoon", period_start

    period_start = datetime.combine(today, night_t)
    return "night", period_start


@dataclass
class ControllerState:
    """Tracks the currently running mode, timers, and last applied wallpaper."""

    is_running: bool = False
    active_mode: str = MODE_TIME_OF_DAY
    generation: int = 0  # Incremented on every stop/start to prevent stale ticks
    last_period_name: str | None = None
    last_period_start: datetime | None = None
    last_wallpaper_path: Path | None = None
    next_slideshow_monotonic: float | None = None
    next_tod_cycle_monotonic: float | None = None
    status_message: str = "Stopped"
    last_error: str | None = None


class WallpaperController:
    """
    Coordinates Time of Day Mode, Slideshow Mode, and clean switching between them.

    Only one mode can be active at a time. Whenever the user stops, switches
    modes, or re-applies settings, the previous schedule generation is
    invalidated so two schedulers can never run simultaneously.
    """

    def __init__(
        self,
        cache_dir: Path,
        wallpaper_applier: Callable[..., tuple[Path, Path]] = set_wallpaper_from_folder,
    ) -> None:
        self.cache_dir = cache_dir
        self._apply_from_folder = wallpaper_applier
        self.state = ControllerState()

    def _folder_for_period(self, config: dict[str, Any], period_name: str) -> str:
        """Map 'morning' / 'afternoon' / 'night' to the configured folder path."""
        key_map = {
            "morning": "morning_folder",
            "afternoon": "afternoon_folder",
            "night": "night_folder",
        }
        return str(config.get(key_map[period_name], "")).strip()

    def _period_interval_minutes(
        self, config: dict[str, Any], period_name: str
    ) -> int | None:
        """Return cycling interval in minutes for a Time of Day period, or None."""
        option = str(
            config.get(f"{period_name}_interval_option", ONCE_PER_PERIOD_OPTION)
        )
        custom = config.get(f"{period_name}_custom_minutes", 10)
        return resolve_tod_period_interval_minutes(
            option, custom, PERIOD_LABELS[period_name]
        )

    @staticmethod
    def _format_tod_status(
        label: str,
        selected_name: str,
        interval_minutes: int | None,
        running: bool = True,
    ) -> str:
        """Format a clear status line for Time of Day Mode."""
        prefix = "Running" if running else "Stopped"
        if interval_minutes is not None:
            return (
                f"{prefix} (Time of Day: {label}, every {interval_minutes} min) "
                f"— {selected_name}"
            )
        return f"{prefix} (Time of Day: {label}) — {selected_name}"

    def _validate_mode_config(
        self, mode: str, config: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """
        Validate all settings needed for `mode` before starting it.
        Returns a small dictionary of parsed parameters.
        """
        if mode == MODE_TIME_OF_DAY:
            morning_t, afternoon_t, night_t = validate_time_of_day_times(
                str(config.get("morning_start", "")),
                str(config.get("afternoon_start", "")),
                str(config.get("night_start", "")),
            )
            period_name, period_start = get_active_period_instance(
                now, morning_t, afternoon_t, night_t
            )
            # Validate all three folders and all three per-period slideshow
            # intervals up front so any typo shows an immediate clear message.
            period_intervals: dict[str, int | None] = {}
            for p_name in ("morning", "afternoon", "night"):
                folder = self._folder_for_period(config, p_name)
                if not folder:
                    raise ScheduleValidationError(
                        f"Please select a folder for {PERIOD_LABELS[p_name]} wallpapers."
                    )
                period_intervals[p_name] = self._period_interval_minutes(
                    config, p_name
                )

            return {
                "morning_t": morning_t,
                "afternoon_t": afternoon_t,
                "night_t": night_t,
                "period_name": period_name,
                "period_start": period_start,
                "folder": self._folder_for_period(config, period_name),
                "period_interval_minutes": period_intervals[period_name],
            }

        if mode == MODE_SLIDESHOW:
            folder = str(config.get("slideshow_folder", "")).strip()
            if not folder:
                raise ScheduleValidationError(
                    "Please select a folder for Slideshow wallpapers."
                )
            interval_minutes = resolve_slideshow_interval_minutes(
                str(config.get("slideshow_interval_option", "5 minutes")),
                config.get("slideshow_custom_minutes", 10),
            )
            return {
                "folder": folder,
                "interval_seconds": interval_minutes * 60,
                "interval_minutes": interval_minutes,
            }

        raise ScheduleValidationError(f"Unsupported mode: {mode}")

    def start_or_apply(
        self,
        config: dict[str, Any],
        now: datetime | None = None,
        monotonic_now: float | None = None,
    ) -> Path:
        """
        Stop any previous scheduler, validate the selected mode, apply a
        wallpaper right away, and activate scheduling.
        """
        current_now = now if now is not None else datetime.now()
        current_mono = (
            monotonic_now if monotonic_now is not None else time.monotonic()
        )
        mode = str(config.get("active_mode", MODE_TIME_OF_DAY))

        # Bump generation immediately so any prior schedule is cancelled first.
        self.state.generation += 1
        self.state.active_mode = mode
        self.state.last_error = None

        params = self._validate_mode_config(mode, config, current_now)

        if mode == MODE_TIME_OF_DAY:
            selected, _ = self._apply_from_folder(
                params["folder"],
                self.cache_dir,
                exclude_path=self.state.last_wallpaper_path,
            )
            interval_min = params["period_interval_minutes"]
            self.state.is_running = True
            self.state.last_period_name = params["period_name"]
            self.state.last_period_start = params["period_start"]
            self.state.last_wallpaper_path = selected
            self.state.next_slideshow_monotonic = None
            self.state.next_tod_cycle_monotonic = (
                current_mono + interval_min * 60 if interval_min is not None else None
            )
            label = PERIOD_LABELS[params["period_name"]]
            self.state.status_message = self._format_tod_status(
                label, selected.name, interval_min, running=True
            )
            return selected

        # Slideshow mode
        selected, _ = self._apply_from_folder(
            params["folder"],
            self.cache_dir,
            exclude_path=self.state.last_wallpaper_path,
        )
        self.state.is_running = True
        self.state.last_period_name = None
        self.state.last_period_start = None
        self.state.last_wallpaper_path = selected
        self.state.next_tod_cycle_monotonic = None
        self.state.next_slideshow_monotonic = current_mono + params["interval_seconds"]
        self.state.status_message = (
            f"Running (Slideshow: every {params['interval_minutes']} min) — {selected.name}"
        )
        return selected

    def stop(self) -> None:
        """Stop automatic wallpaper switching without closing the app."""
        self.state.generation += 1
        self.state.is_running = False
        self.state.next_slideshow_monotonic = None
        self.state.next_tod_cycle_monotonic = None
        mode_name = (
            "Time of Day"
            if self.state.active_mode == MODE_TIME_OF_DAY
            else "Slideshow"
        )
        self.state.status_message = f"Stopped ({mode_name} selected)"

    def switch_mode(
        self,
        new_mode: str,
        config: dict[str, Any],
        now: datetime | None = None,
        monotonic_now: float | None = None,
    ) -> Path | None:
        """
        Switch cleanly from the previous mode to `new_mode`.

        1. Stops the previous mode's scheduler.
        2. Preserves all settings for both modes in `config`.
        3. If automatic switching was running, immediately activates `new_mode`
           and applies its wallpaper. If it was stopped, simply switches the
           selected mode and waits for the user to click Start / Apply.
        """
        was_running = self.state.is_running
        self.stop()
        config["active_mode"] = new_mode
        self.state.active_mode = new_mode
        self.state.last_error = None

        if was_running:
            return self.start_or_apply(config, now=now, monotonic_now=monotonic_now)

        mode_name = "Time of Day" if new_mode == MODE_TIME_OF_DAY else "Slideshow"
        self.state.status_message = f"Stopped ({mode_name} selected)"
        return None

    def change_now(
        self,
        config: dict[str, Any],
        now: datetime | None = None,
        monotonic_now: float | None = None,
    ) -> Path:
        """
        Immediately pick and apply a wallpaper for the currently selected mode,
        whether automatic switching is running or stopped.
        """
        current_now = now if now is not None else datetime.now()
        current_mono = (
            monotonic_now if monotonic_now is not None else time.monotonic()
        )
        mode = str(config.get("active_mode", MODE_TIME_OF_DAY))
        params = self._validate_mode_config(mode, config, current_now)

        selected, _ = self._apply_from_folder(
            params["folder"],
            self.cache_dir,
            exclude_path=self.state.last_wallpaper_path,
        )
        self.state.last_wallpaper_path = selected
        self.state.last_error = None

        if mode == MODE_TIME_OF_DAY:
            label = PERIOD_LABELS[params["period_name"]]
            interval_min = params["period_interval_minutes"]
            if self.state.is_running:
                self.state.last_period_name = params["period_name"]
                self.state.last_period_start = params["period_start"]
                if interval_min is not None:
                    self.state.next_tod_cycle_monotonic = (
                        current_mono + interval_min * 60
                    )
                else:
                    self.state.next_tod_cycle_monotonic = None
                self.state.status_message = self._format_tod_status(
                    label, selected.name, interval_min, running=True
                )
            else:
                self.state.status_message = self._format_tod_status(
                    label, selected.name, interval_min, running=False
                )
        else:
            if self.state.is_running:
                # Reset the slideshow countdown so it doesn't switch again right away.
                self.state.next_slideshow_monotonic = (
                    current_mono + params["interval_seconds"]
                )
                self.state.status_message = (
                    f"Running (Slideshow: every {params['interval_minutes']} min) "
                    f"— {selected.name}"
                )
            else:
                self.state.status_message = (
                    f"Stopped (Slideshow) — {selected.name}"
                )

        return selected

    def tick(
        self,
        config: dict[str, Any],
        now: datetime | None = None,
        monotonic_now: float | None = None,
    ) -> Path | None:
        """
        Called periodically by the lightweight Tkinter `after()` timer.

        Checks if a wallpaper change is due right now and performs at most ONE
        change per tick. Returns the newly applied wallpaper path, or None if
        no change was needed.
        """
        if not self.state.is_running:
            return None

        current_now = now if now is not None else datetime.now()
        current_mono = (
            monotonic_now if monotonic_now is not None else time.monotonic()
        )
        mode = self.state.active_mode

        try:
            if mode == MODE_TIME_OF_DAY:
                morning_t, afternoon_t, night_t = validate_time_of_day_times(
                    str(config.get("morning_start", "")),
                    str(config.get("afternoon_start", "")),
                    str(config.get("night_start", "")),
                )
                period_name, period_start = get_active_period_instance(
                    current_now, morning_t, afternoon_t, night_t
                )
                interval_min = self._period_interval_minutes(config, period_name)
                entered_new_period = (
                    period_name != self.state.last_period_name
                    or period_start != self.state.last_period_start
                )

                if not entered_new_period:
                    # Same period: only change if cycling is enabled for this
                    # period and its interval has elapsed.
                    if interval_min is None:
                        return None
                    if self.state.next_tod_cycle_monotonic is None:
                        self.state.next_tod_cycle_monotonic = (
                            current_mono + interval_min * 60
                        )
                        return None
                    if current_mono < self.state.next_tod_cycle_monotonic:
                        return None

                # Schedule next intra-period cycle relative to *now* before
                # applying so waking from sleep causes at most one change.
                self.state.next_tod_cycle_monotonic = (
                    current_mono + interval_min * 60
                    if interval_min is not None
                    else None
                )

                folder = self._folder_for_period(config, period_name)
                selected, _ = self._apply_from_folder(
                    folder,
                    self.cache_dir,
                    exclude_path=self.state.last_wallpaper_path,
                )
                self.state.last_period_name = period_name
                self.state.last_period_start = period_start
                self.state.last_wallpaper_path = selected
                self.state.last_error = None
                label = PERIOD_LABELS[period_name]
                self.state.status_message = self._format_tod_status(
                    label, selected.name, interval_min, running=True
                )
                return selected

            if mode == MODE_SLIDESHOW:
                if (
                    self.state.next_slideshow_monotonic is None
                    or current_mono < self.state.next_slideshow_monotonic
                ):
                    return None

                interval_minutes = resolve_slideshow_interval_minutes(
                    str(config.get("slideshow_interval_option", "5 minutes")),
                    config.get("slideshow_custom_minutes", 10),
                )
                folder = str(config.get("slideshow_folder", "")).strip()

                # Always schedule the NEXT change relative to *now* so waking
                # from sleep never triggers a rapid burst of catch-up changes.
                self.state.next_slideshow_monotonic = (
                    current_mono + interval_minutes * 60
                )

                selected, _ = self._apply_from_folder(
                    folder,
                    self.cache_dir,
                    exclude_path=self.state.last_wallpaper_path,
                )
                self.state.last_wallpaper_path = selected
                self.state.last_error = None
                self.state.status_message = (
                    f"Running (Slideshow: every {interval_minutes} min) — {selected.name}"
                )
                return selected

        except (ScheduleValidationError, WallpaperError) as exc:
            # Keep the app alive and show a clear error message if a folder was
            # unplugged or deleted while running; if it comes back later, the
            # next tick can recover automatically.
            logger.error("Scheduled wallpaper update failed: %s", exc)
            self.state.last_error = str(exc)
            self.state.status_message = f"Error: {exc}"
            if mode == MODE_SLIDESHOW:
                # Back off for at least 30 seconds before retrying a broken folder.
                self.state.next_slideshow_monotonic = current_mono + 30
            elif self.state.next_tod_cycle_monotonic is not None:
                self.state.next_tod_cycle_monotonic = current_mono + 30
            return None

        return None
