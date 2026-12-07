"""
Tkinter graphical interface and Windows system-tray integration.

This module provides a simple, beginner-friendly desktop window using Python's
built-in Tkinter/ttk widgets, plus a Windows system-tray icon powered by
pystray and Pillow so closing the window keeps wallpaper switching running in
the background.
"""

from __future__ import annotations

import logging
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

import pystray
from PIL import Image, ImageDraw

from config_manager import (
    get_app_data_dir,
    get_cache_dir,
    get_config_path,
    load_config,
    save_config,
)
from scheduler import (
    CUSTOM_INTERVAL_OPTION,
    MODE_SLIDESHOW,
    MODE_TIME_OF_DAY,
    ONCE_PER_PERIOD_OPTION,
    SLIDESHOW_PRESETS_MINUTES,
    ScheduleValidationError,
    WallpaperController,
)
from wallpaper_service import WallpaperError
from windows_integration import (
    cleanup_app_data_and_startup,
    get_install_target_path,
    is_startup_enabled,
    open_location_for_deletion,
    set_startup_enabled,
)

# How often (in milliseconds) the background Tkinter timer checks whether a
# Time of Day transition or Slideshow interval is due. 5 seconds uses virtually
# zero CPU while remaining responsive after sleep/wake or clock changes.
TICK_INTERVAL_MS = 5000

logger = logging.getLogger("wallpaper_manager.ui")


def create_tray_icon_image(size: int = 64) -> Image.Image:
    """
    Draw a crisp, simple landscape/frame icon in memory using Pillow.

    Generating the icon in code avoids external .ico file path issues when
    packaging into a single .exe file.
    """
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded dark-blue background frame
    draw.rounded_rectangle(
        [(2, 6), (size - 3, size - 7)],
        radius=10,
        fill=(33, 94, 168, 255),
        outline=(255, 255, 255, 230),
        width=3,
    )
    # Warm sun circle
    draw.ellipse([(14, 15), (26, 27)], fill=(255, 214, 70, 255))
    # Simple mountain silhouette
    draw.polygon(
        [(8, size - 11), (26, 29), (41, size - 11)],
        fill=(225, 240, 255, 255),
    )
    draw.polygon(
        [(27, size - 11), (42, 24), (size - 9, size - 11)],
        fill=(170, 210, 250, 255),
    )
    return img


class WallpaperManagerApp:
    """Main desktop application window + background system-tray controller."""

    def __init__(
        self,
        root: tk.Tk,
        app_data_dir: Path | None = None,
        start_in_tray: bool = False,
    ) -> None:
        self.root = root
        self.app_data_dir = (
            app_data_dir if app_data_dir is not None else get_app_data_dir()
        )
        self.config_path = get_config_path(self.app_data_dir)
        self.cache_dir = get_cache_dir(self.app_data_dir)

        # Load saved settings (or safe defaults on first launch / bad JSON).
        self.config: dict[str, Any] = load_config(self.config_path)
        self.controller = WallpaperController(cache_dir=self.cache_dir)

        self._tick_after_id: str | None = None
        self._clock_after_id: str | None = None
        self._tray_icon: pystray.Icon | None = None
        self._is_exiting = False

        self._configure_window()
        self._init_tk_variables()
        self._build_widgets()
        self._sync_mode_visibility()
        self._update_status_display()
        self._start_tray_icon()

        # If the user launched with --tray (e.g. from Windows startup), hide
        # the window right away so it runs quietly by the clock.
        if start_in_tray:
            self.root.withdraw()
        else:
            self._start_clock()

        # If automatic switching was running last time, resume it cleanly after
        # the window finishes initializing.
        if self.config.get("is_running"):
            self.root.after(150, self._restore_previous_session)

    def _configure_window(self) -> None:
        """Set window title, icon, sizing, and close-to-tray behavior."""
        self.root.title("Wallpaper Manager")
        self.root.resizable(False, False)

        # Use the same Pillow-drawn icon for the window title bar and taskbar.
        try:
            self._window_icon_photo = self._pil_to_tk_photo(create_tray_icon_image(32))
            self.root.iconphoto(True, self._window_icon_photo)
        except Exception as exc:  # pragma: no cover - cosmetic fallback
            logger.debug("Could not set window icon: %s", exc)

        # Clicking the top-right 'X' hides to tray instead of quitting.
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

    @staticmethod
    def _pil_to_tk_photo(image: Image.Image) -> tk.PhotoImage:
        """Convert a Pillow RGBA image to a Tk PhotoImage without ImageTk."""
        import io

        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return tk.PhotoImage(data=buffer.getvalue())

    def _init_tk_variables(self) -> None:
        """Create Tkinter variables bound to our configuration dictionary."""
        self.mode_var = tk.StringVar(value=self.config["active_mode"])

        # Time of Day fields
        self.morning_folder_var = tk.StringVar(value=self.config["morning_folder"])
        self.afternoon_folder_var = tk.StringVar(value=self.config["afternoon_folder"])
        self.night_folder_var = tk.StringVar(value=self.config["night_folder"])
        self.morning_start_var = tk.StringVar(value=self.config["morning_start"])
        self.afternoon_start_var = tk.StringVar(value=self.config["afternoon_start"])
        self.night_start_var = tk.StringVar(value=self.config["night_start"])

        # Per-period cycling intervals for Time of Day Mode
        self.tod_interval_vars: dict[str, tk.StringVar] = {
            period: tk.StringVar(value=self.config[f"{period}_interval_option"])
            for period in ("morning", "afternoon", "night")
        }
        self.tod_custom_min_vars: dict[str, tk.StringVar] = {
            period: tk.StringVar(value=str(self.config[f"{period}_custom_minutes"]))
            for period in ("morning", "afternoon", "night")
        }
        self.tod_custom_frames: dict[str, ttk.Frame] = {}

        # Live 24-hour clock display
        self.clock_var = tk.StringVar(
            value=datetime.now().strftime("Current Time: %H:%M:%S")
        )

        # Slideshow fields
        self.slideshow_folder_var = tk.StringVar(value=self.config["slideshow_folder"])
        self.slideshow_interval_var = tk.StringVar(
            value=self.config["slideshow_interval_option"]
        )
        self.slideshow_custom_min_var = tk.StringVar(
            value=str(self.config["slideshow_custom_minutes"])
        )

        # Status display variables
        self.status_badge_var = tk.StringVar(value="Stopped")
        self.status_detail_var = tk.StringVar(value="Choose folders and click Start / Apply.")

        # Windows startup option (disabled by default; reads real registry state)
        self.start_with_windows_var = tk.BooleanVar(value=is_startup_enabled())

    def _build_widgets(self) -> None:
        """Construct a clean, easy-to-read Windows utility layout."""
        main_frame = ttk.Frame(self.root, padding=14)
        main_frame.pack(fill="both", expand=True)

        # --- Header with Live 24-Hour Clock (including seconds) ---
        header_frame = ttk.Frame(main_frame)
        header_frame.pack(fill="x", pady=(0, 8))

        ttk.Label(
            header_frame,
            text="Wallpaper Manager",
            font=("Segoe UI", 11, "bold"),
        ).pack(side="left")

        ttk.Label(
            header_frame,
            textvariable=self.clock_var,
            font=("Consolas", 11, "bold"),
            foreground="#1F4E79",
        ).pack(side="right")

        # --- Mode Selector ---
        mode_frame = ttk.LabelFrame(main_frame, text="Wallpaper Mode", padding=10)
        mode_frame.pack(fill="x", pady=(0, 10))

        ttk.Radiobutton(
            mode_frame,
            text="Time of Day (Morning / Afternoon / Night)",
            value=MODE_TIME_OF_DAY,
            variable=self.mode_var,
            command=self._on_mode_selected,
        ).pack(side="left", padx=(0, 16))

        ttk.Radiobutton(
            mode_frame,
            text="Slideshow (Timed Rotation)",
            value=MODE_SLIDESHOW,
            variable=self.mode_var,
            command=self._on_mode_selected,
        ).pack(side="left")

        # --- Container that swaps between Time of Day and Slideshow settings ---
        self.settings_container = ttk.Frame(main_frame)
        self.settings_container.pack(fill="x", pady=(0, 10))

        self._build_time_of_day_panel()
        self._build_slideshow_panel()

        # --- Common Action Buttons ---
        controls_frame = ttk.Frame(main_frame)
        controls_frame.pack(fill="x", pady=(0, 10))

        self.start_btn = ttk.Button(
            controls_frame,
            text="Start / Apply",
            command=self.on_start_or_apply,
        )
        self.start_btn.pack(side="left", padx=(0, 8))

        self.stop_btn = ttk.Button(
            controls_frame,
            text="Stop",
            command=self.on_stop,
        )
        self.stop_btn.pack(side="left", padx=(0, 8))

        self.change_now_btn = ttk.Button(
            controls_frame,
            text="Change Now",
            command=self.on_change_now,
        )
        self.change_now_btn.pack(side="left")

        # --- Status Indicator ---
        status_frame = ttk.LabelFrame(main_frame, text="Status", padding=10)
        status_frame.pack(fill="x")

        self.status_badge_label = ttk.Label(
            status_frame,
            textvariable=self.status_badge_var,
            font=("Segoe UI", 9, "bold"),
        )
        self.status_badge_label.pack(anchor="w")

        ttk.Label(
            status_frame,
            textvariable=self.status_detail_var,
            wraplength=490,
            justify="left",
        ).pack(anchor="w", pady=(3, 6))

        ttk.Label(
            status_frame,
            text="Tip: Closing this window keeps it running in the Windows system tray (near the clock).",
            foreground="#555555",
            font=("Segoe UI", 8),
        ).pack(anchor="w")

        # --- Windows Startup & Uninstall Options ---
        app_options_frame = ttk.Frame(main_frame)
        app_options_frame.pack(fill="x", pady=(10, 0))

        ttk.Checkbutton(
            app_options_frame,
            text="Start automatically with Windows (quietly in tray)",
            variable=self.start_with_windows_var,
            command=self.on_toggle_start_with_windows,
        ).pack(side="left")

        ttk.Button(
            app_options_frame,
            text="Uninstall / Remove App...",
            command=self.on_uninstall_app,
        ).pack(side="right")

    def _build_time_of_day_panel(self) -> None:
        """Build the settings panel for Time of Day Mode."""
        self.tod_frame = ttk.LabelFrame(
            self.settings_container, text="Time of Day Settings", padding=10
        )

        # Build Morning, Afternoon, and Night folder + cycling rows uniformly.
        periods = [
            ("morning", "Morning", self.morning_folder_var),
            ("afternoon", "Afternoon", self.afternoon_folder_var),
            ("night", "Night", self.night_folder_var),
        ]
        row_cursor = 0
        for period_key, period_label, folder_var in periods:
            row_cursor = self._add_tod_period_rows(
                self.tod_frame, row_cursor, period_key, period_label, folder_var
            )

        ttk.Separator(self.tod_frame, orient="horizontal").grid(
            row=row_cursor, column=0, columnspan=3, sticky="ew", pady=10
        )
        row_cursor += 1

        # Transition time rows (24-hour HH:MM)
        times_row = ttk.Frame(self.tod_frame)
        times_row.grid(row=row_cursor, column=0, columnspan=3, sticky="w")

        self._add_time_field(times_row, 0, "Morning starts:", self.morning_start_var)
        self._add_time_field(times_row, 2, "Afternoon starts:", self.afternoon_start_var)
        self._add_time_field(times_row, 4, "Night starts:", self.night_start_var)

        ttk.Label(
            self.tod_frame,
            text="Use 24-hour HH:MM format in order (e.g., 06:00, 12:00, 19:00).",
            foreground="#555555",
            font=("Segoe UI", 8),
        ).grid(row=row_cursor + 1, column=0, columnspan=3, sticky="w", pady=(6, 0))

        self.tod_frame.columnconfigure(1, weight=1)

    def _add_tod_period_rows(
        self,
        parent: ttk.Frame,
        start_row: int,
        period_key: str,
        period_label: str,
        folder_var: tk.StringVar,
    ) -> int:
        """Add folder selector + per-period slideshow interval controls."""
        self._add_folder_row(parent, start_row, f"{period_label} folder:", folder_var)

        ttk.Label(parent, text="Cycle every:", foreground="#444444").grid(
            row=start_row + 1, column=0, sticky="w", padx=(14, 8), pady=(0, 6)
        )

        cycle_controls = ttk.Frame(parent)
        cycle_controls.grid(
            row=start_row + 1, column=1, columnspan=2, sticky="w", pady=(0, 6)
        )

        tod_options = (
            [ONCE_PER_PERIOD_OPTION]
            + list(SLIDESHOW_PRESETS_MINUTES.keys())
            + [CUSTOM_INTERVAL_OPTION]
        )
        combo = ttk.Combobox(
            cycle_controls,
            textvariable=self.tod_interval_vars[period_key],
            values=tod_options,
            state="readonly",
            width=16,
        )
        combo.pack(side="left")
        combo.bind(
            "<<ComboboxSelected>>",
            lambda _event, key=period_key: self._sync_tod_custom_visibility(key),
        )

        custom_frame = ttk.Frame(cycle_controls)
        ttk.Label(custom_frame, text="Minutes:").pack(side="left", padx=(10, 4))
        ttk.Entry(
            custom_frame,
            textvariable=self.tod_custom_min_vars[period_key],
            width=6,
        ).pack(side="left", padx=(0, 4))
        ttk.Label(
            custom_frame,
            text="(1–1440)",
            foreground="#555555",
            font=("Segoe UI", 8),
        ).pack(side="left")

        self.tod_custom_frames[period_key] = custom_frame
        self._sync_tod_custom_visibility(period_key)

        return start_row + 2

    def _sync_tod_custom_visibility(self, period_key: str) -> None:
        """Show a period's custom minutes box only when 'Custom' is selected."""
        frame = self.tod_custom_frames[period_key]
        if self.tod_interval_vars[period_key].get() == CUSTOM_INTERVAL_OPTION:
            frame.pack(side="left")
        else:
            frame.pack_forget()

    def _build_slideshow_panel(self) -> None:
        """Build the settings panel for Slideshow Mode."""
        self.slideshow_frame = ttk.LabelFrame(
            self.settings_container, text="Slideshow Settings", padding=10
        )

        self._add_folder_row(
            self.slideshow_frame, 0, "Wallpaper folder:", self.slideshow_folder_var
        )

        ttk.Label(self.slideshow_frame, text="Change every:").grid(
            row=1, column=0, sticky="w", pady=(8, 0), padx=(0, 8)
        )

        interval_options = list(SLIDESHOW_PRESETS_MINUTES.keys()) + [
            CUSTOM_INTERVAL_OPTION
        ]
        self.interval_combo = ttk.Combobox(
            self.slideshow_frame,
            textvariable=self.slideshow_interval_var,
            values=interval_options,
            state="readonly",
            width=16,
        )
        self.interval_combo.grid(row=1, column=1, sticky="w", pady=(8, 0))
        self.interval_combo.bind(
            "<<ComboboxSelected>>", lambda _event: self._sync_custom_interval_visibility()
        )

        # Optional custom minutes input shown only when "Custom" is selected
        self.custom_interval_frame = ttk.Frame(self.slideshow_frame)
        ttk.Label(self.custom_interval_frame, text="Custom minutes:").pack(
            side="left", padx=(0, 6)
        )
        ttk.Entry(
            self.custom_interval_frame,
            textvariable=self.slideshow_custom_min_var,
            width=8,
        ).pack(side="left", padx=(0, 6))
        ttk.Label(
            self.custom_interval_frame,
            text="(whole number, 1–1440)",
            foreground="#555555",
            font=("Segoe UI", 8),
        ).pack(side="left")

        self.slideshow_frame.columnconfigure(1, weight=1)
        self._sync_custom_interval_visibility()

    def _add_folder_row(
        self, parent: ttk.Frame, row: int, label_text: str, target_var: tk.StringVar
    ) -> None:
        """Create a label, a read-only path box, and a native Browse button."""
        ttk.Label(parent, text=label_text).grid(
            row=row, column=0, sticky="w", pady=3, padx=(0, 8)
        )
        entry = ttk.Entry(parent, textvariable=target_var, width=42, state="readonly")
        entry.grid(row=row, column=1, sticky="ew", pady=3, padx=(0, 8))
        ttk.Button(
            parent,
            text="Browse...",
            command=lambda: self._browse_folder(target_var),
        ).grid(row=row, column=2, sticky="e", pady=3)

    @staticmethod
    def _add_time_field(
        parent: ttk.Frame, col: int, label_text: str, target_var: tk.StringVar
    ) -> None:
        """Create a compact HH:MM input field."""
        ttk.Label(parent, text=label_text).grid(
            row=0, column=col, sticky="w", padx=(0, 4)
        )
        ttk.Entry(parent, textvariable=target_var, width=7).grid(
            row=0, column=col + 1, sticky="w", padx=(0, 14)
        )

    def _browse_folder(self, target_var: tk.StringVar) -> None:
        """Open the native Windows folder picker and save the user's choice."""
        initial = target_var.get().strip()
        initial_dir = initial if initial and Path(initial).is_dir() else None
        chosen = filedialog.askdirectory(
            parent=self.root,
            title="Select Wallpaper Folder",
            initialdir=initial_dir,
        )
        if chosen:
            target_var.set(str(Path(chosen)))
            self._collect_form_into_config()
            save_config(self.config, self.config_path)

    def _sync_mode_visibility(self) -> None:
        """Show only the settings relevant to the currently selected mode."""
        self.tod_frame.pack_forget()
        self.slideshow_frame.pack_forget()

        if self.mode_var.get() == MODE_TIME_OF_DAY:
            self.tod_frame.pack(fill="x")
        else:
            self.slideshow_frame.pack(fill="x")
            self._sync_custom_interval_visibility()

    def _sync_custom_interval_visibility(self) -> None:
        """Show the custom minutes box only when 'Custom' is chosen."""
        if self.slideshow_interval_var.get() == CUSTOM_INTERVAL_OPTION:
            self.custom_interval_frame.grid(
                row=2, column=0, columnspan=3, sticky="w", pady=(8, 0)
            )
        else:
            self.custom_interval_frame.grid_forget()

    def _collect_form_into_config(self) -> None:
        """Copy all current UI values into `self.config`."""
        self.config["active_mode"] = self.mode_var.get()
        self.config["morning_folder"] = self.morning_folder_var.get().strip()
        self.config["afternoon_folder"] = self.afternoon_folder_var.get().strip()
        self.config["night_folder"] = self.night_folder_var.get().strip()
        self.config["morning_start"] = self.morning_start_var.get().strip()
        self.config["afternoon_start"] = self.afternoon_start_var.get().strip()
        self.config["night_start"] = self.night_start_var.get().strip()

        for period in ("morning", "afternoon", "night"):
            self.config[f"{period}_interval_option"] = self.tod_interval_vars[
                period
            ].get()
            raw_tod_min = self.tod_custom_min_vars[period].get().strip()
            try:
                parsed_tod_min = int(raw_tod_min)
                if 1 <= parsed_tod_min <= 1440:
                    self.config[f"{period}_custom_minutes"] = parsed_tod_min
            except ValueError:
                pass

        self.config["slideshow_folder"] = self.slideshow_folder_var.get().strip()
        self.config["slideshow_interval_option"] = self.slideshow_interval_var.get()

        # Keep custom minutes as an integer if valid; if invalid, leave raw text
        # out of config.json or validate when Start / Apply is pressed.
        raw_custom = self.slideshow_custom_min_var.get().strip()
        try:
            parsed_custom = int(raw_custom)
            if 1 <= parsed_custom <= 1440:
                self.config["slideshow_custom_minutes"] = parsed_custom
        except ValueError:
            pass

    def _build_runtime_config_snapshot(self) -> dict[str, Any]:
        """
        Return a snapshot including any unvalidated custom-minutes input so
        controller validation can report clear errors to the user.
        """
        self._collect_form_into_config()
        snapshot = dict(self.config)
        snapshot["slideshow_custom_minutes"] = self.slideshow_custom_min_var.get().strip()
        for period in ("morning", "afternoon", "night"):
            snapshot[f"{period}_custom_minutes"] = (
                self.tod_custom_min_vars[period].get().strip()
            )
        return snapshot

    # ------------------------------------------------------------------
    # Live 24-hour clock with seconds (pauses automatically when hidden)
    # ------------------------------------------------------------------

    def _start_clock(self) -> None:
        """Update the 24-hour clock label and schedule the next second tick."""
        self._cancel_clock()
        if self._is_exiting:
            return
        now = datetime.now()
        self.clock_var.set(now.strftime("Current Time: %H:%M:%S"))
        # Align the next tick shortly after the next whole second flips.
        delay_ms = max(100, 1000 - (now.microsecond // 1000) + 15)
        self._clock_after_id = self.root.after(delay_ms, self._start_clock)

    def _cancel_clock(self) -> None:
        """Cancel any pending clock refresh callback."""
        if self._clock_after_id is not None:
            try:
                self.root.after_cancel(self._clock_after_id)
            except tk.TclError:
                pass
            self._clock_after_id = None

    def _cancel_tick_timer(self) -> None:
        """Cancel any pending Tkinter `after()` callback safely."""
        if self._tick_after_id is not None:
            try:
                self.root.after_cancel(self._tick_after_id)
            except tk.TclError:
                pass
            self._tick_after_id = None

    def _schedule_next_tick(self) -> None:
        """Schedule the next lightweight background check on the GUI thread."""
        self._cancel_tick_timer()
        if self.controller.state.is_running and not self._is_exiting:
            expected_gen = self.controller.state.generation
            self._tick_after_id = self.root.after(
                TICK_INTERVAL_MS, lambda: self._on_tick(expected_gen)
            )

    def _on_tick(self, expected_generation: int) -> None:
        """Run one periodic scheduler check without blocking the UI."""
        self._tick_after_id = None
        if self._is_exiting or not self.controller.state.is_running:
            return
        if expected_generation != self.controller.state.generation:
            return

        snapshot = self._build_runtime_config_snapshot()
        self.controller.tick(snapshot)
        self._update_status_display()
        self._schedule_next_tick()

    def _on_mode_selected(self) -> None:
        """Handle clicking the Time of Day / Slideshow mode selector."""
        new_mode = self.mode_var.get()
        self._sync_mode_visibility()
        self._collect_form_into_config()

        if self.controller.state.is_running:
            try:
                snapshot = self._build_runtime_config_snapshot()
                self.controller.switch_mode(new_mode, snapshot)
                self.config["is_running"] = True
                save_config(self.config, self.config_path)
                self._schedule_next_tick()
            except (ScheduleValidationError, WallpaperError) as exc:
                self.controller.stop()
                self._cancel_tick_timer()
                self.config["is_running"] = False
                save_config(self.config, self.config_path)
                self.controller.state.last_error = str(exc)
                self.controller.state.status_message = f"Stopped — {exc}"
                messagebox.showwarning("Mode Settings Needed", str(exc), parent=self.root)
        else:
            self.controller.switch_mode(new_mode, self.config)
            save_config(self.config, self.config_path)

        self._update_status_display()
        self._refresh_tray_menu()

    def on_start_or_apply(self) -> None:
        """Validate settings, save config, apply wallpaper now, and start scheduling."""
        snapshot = self._build_runtime_config_snapshot()
        try:
            self.controller.start_or_apply(snapshot)
        except (ScheduleValidationError, WallpaperError) as exc:
            self.controller.stop()
            self._cancel_tick_timer()
            self.config["is_running"] = False
            save_config(self.config, self.config_path)
            self._update_status_display(error_text=str(exc))
            self._refresh_tray_menu()
            messagebox.showerror("Cannot Start Wallpaper Switching", str(exc), parent=self.root)
            return

        self.config["is_running"] = True
        save_config(self.config, self.config_path)
        self._schedule_next_tick()
        self._update_status_display()
        self._refresh_tray_menu()

    def on_stop(self) -> None:
        """Pause/stop automatic switching while keeping the app open."""
        self._cancel_tick_timer()
        self.controller.stop()
        self._collect_form_into_config()
        self.config["is_running"] = False
        save_config(self.config, self.config_path)
        self._update_status_display()
        self._refresh_tray_menu()

    def on_change_now(self) -> None:
        """Immediately pick and apply a wallpaper for the selected mode."""
        snapshot = self._build_runtime_config_snapshot()
        try:
            self.controller.change_now(snapshot)
            save_config(self.config, self.config_path)
            if self.controller.state.is_running:
                self._schedule_next_tick()
            self._update_status_display()
        except (ScheduleValidationError, WallpaperError) as exc:
            self._update_status_display(error_text=str(exc))
            messagebox.showerror("Cannot Change Wallpaper", str(exc), parent=self.root)

    def _restore_previous_session(self) -> None:
        """Auto-start automatic switching on launch if it was active last time."""
        snapshot = self._build_runtime_config_snapshot()
        try:
            self.controller.start_or_apply(snapshot)
            self._schedule_next_tick()
        except (ScheduleValidationError, WallpaperError) as exc:
            logger.warning("Could not auto-resume previous session: %s", exc)
            self.controller.stop()
            self.config["is_running"] = False
            save_config(self.config, self.config_path)
            self.controller.state.status_message = f"Stopped — {exc}"
        self._update_status_display()
        self._refresh_tray_menu()

    def _update_status_display(self, error_text: str | None = None) -> None:
        """Refresh the visible status badge, detail text, and button states."""
        state = self.controller.state
        if error_text:
            self.status_badge_var.set("● Error")
            self.status_badge_label.configure(foreground="#B00020")
            self.status_detail_var.set(error_text)
        elif state.last_error:
            self.status_badge_var.set("● Warning")
            self.status_badge_label.configure(foreground="#B26A00")
            self.status_detail_var.set(state.status_message)
        elif state.is_running:
            self.status_badge_var.set("● Running")
            self.status_badge_label.configure(foreground="#1B6E2D")
            self.status_detail_var.set(state.status_message)
        else:
            self.status_badge_var.set("● Stopped")
            self.status_badge_label.configure(foreground="#555555")
            self.status_detail_var.set(state.status_message)

        self.stop_btn.configure(state="normal" if state.is_running else "disabled")

    # ------------------------------------------------------------------
    # Windows System Tray integration (pystray runs in its own thread,
    # so every UI call MUST bounce onto Tkinter's main thread via after())
    # ------------------------------------------------------------------

    def _build_tray_menu(self) -> pystray.Menu:
        """Create the right-click menu for the system-tray icon."""
        return pystray.Menu(
            pystray.MenuItem(
                "Open Wallpaper Manager",
                self._tray_open_window,
                default=True,
            ),
            pystray.MenuItem(
                lambda _item: "Pause" if self.controller.state.is_running else "Resume",
                self._tray_toggle_pause_resume,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", self._tray_exit),
        )

    def _start_tray_icon(self) -> None:
        """Launch the system-tray icon in a background daemon thread."""
        try:
            self._tray_icon = pystray.Icon(
                name="WallpaperManager",
                icon=create_tray_icon_image(64),
                title="Wallpaper Manager",
                menu=self._build_tray_menu(),
            )
            tray_thread = threading.Thread(
                target=self._tray_icon.run,
                name="TrayIconThread",
                daemon=True,
            )
            tray_thread.start()
        except Exception as exc:
            logger.error("Failed to start system tray icon: %s", exc)
            self._tray_icon = None

    def _refresh_tray_menu(self) -> None:
        """Ask pystray to redraw the menu label (Pause vs Resume)."""
        if self._tray_icon is not None:
            try:
                self._tray_icon.update_menu()
            except Exception:
                pass

    def _tray_open_window(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        """Tray callback: show and focus the main window on the GUI thread."""
        self.root.after(0, self.show_from_tray)

    def _tray_toggle_pause_resume(
        self, _icon: pystray.Icon, _item: pystray.MenuItem
    ) -> None:
        """Tray callback: pause if running, or resume if stopped."""
        self.root.after(0, self._toggle_pause_resume_on_main_thread)

    def _tray_exit(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        """Tray callback: cleanly terminate the entire application."""
        self.root.after(0, self.exit_app)

    def _toggle_pause_resume_on_main_thread(self) -> None:
        """Toggle Pause/Resume safely on Tkinter's main thread."""
        if self.controller.state.is_running:
            self.on_stop()
        else:
            self.on_start_or_apply()

    def show_from_tray(self) -> None:
        """Restore the hidden main window and bring it to the front."""
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()
        self._start_clock()

    def hide_to_tray(self) -> None:
        """Hide the main window while leaving scheduling + tray active."""
        self._cancel_clock()
        self._collect_form_into_config()
        save_config(self.config, self.config_path)
        self.root.withdraw()

    def on_toggle_start_with_windows(self) -> None:
        """Enable or disable automatic Windows login startup via the Registry."""
        desired = bool(self.start_with_windows_var.get())
        try:
            set_startup_enabled(desired)
        except OSError as exc:
            # Revert checkbox if Windows refused the registry update.
            self.start_with_windows_var.set(not desired)
            messagebox.showerror(
                "Windows Startup Error",
                f"Could not update Windows startup setting:\n{exc}",
                parent=self.root,
            )

    def on_uninstall_app(self) -> None:
        """
        Cleanly remove all hidden app files (settings, cache, logs) and any
        Windows startup entry, then instruct the user to delete the .exe.
        """
        confirmed = messagebox.askyesno(
            "Uninstall Wallpaper Manager",
            "This will remove:\n"
            "• Your saved Wallpaper Manager settings, logs, and cache\n"
            "• The Windows auto-startup entry (if enabled)\n\n"
            "Wallpaper Manager will then close and open its folder so you can "
            "delete the program file.\n\n"
            "Continue?",
            parent=self.root,
        )
        if not confirmed:
            return

        # Stop any active wallpaper timers before cleaning up.
        self._cancel_clock()
        self._cancel_tick_timer()
        self.controller.stop()

        warnings = cleanup_app_data_and_startup(self.app_data_dir)
        target_path = get_install_target_path()

        if warnings:
            messagebox.showwarning(
                "Partial Cleanup",
                "Some items could not be removed automatically:\n\n"
                + "\n".join(warnings)
                + f"\n\nYou can still delete:\n{target_path}",
                parent=self.root,
            )
        else:
            item_name = (
                target_path.name
                if target_path.is_file()
                else f"the '{target_path.name}' folder"
            )
            messagebox.showinfo(
                "Ready to Delete",
                "All saved settings, logs, and Windows startup entries have been removed!\n\n"
                "Final step to delete the app completely:\n"
                "1. Click OK to close Wallpaper Manager.\n"
                f"2. Delete {item_name} in the folder that opens.",
                parent=self.root,
            )

        open_location_for_deletion(target_path)
        self.exit_app(save_settings=False)

    def exit_app(self, save_settings: bool = True) -> None:
        """Stop all timers, remove the tray icon, and exit cleanly."""
        if self._is_exiting:
            return
        self._is_exiting = True

        self._cancel_clock()
        self._cancel_tick_timer()
        self.controller.stop()
        if save_settings:
            self._collect_form_into_config()
            save_config(self.config, self.config_path)

        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
            self._tray_icon = None

        try:
            self.root.quit()
            self.root.destroy()
        except tk.TclError:
            pass
