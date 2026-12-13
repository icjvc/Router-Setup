"""Dark Tkinter dashboard for the B525 auto setup app."""
from __future__ import annotations

import ctypes
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable

from flow import SetupFlow
from router_client import (
    ANTENNA_LABEL_BY_VALUE,
    ANTENNA_OPTIONS,
    BAND_OPTIONS,
    B525Client,
    DEFAULT_URL,
    DNS_OPTIONS,
    active_band_code,
    dns_provider_label,
    launch_session_janitor,
)

BG = "#1E1E1E"
CARD = "#262626"
CARD_ACTIVE = "#2C2C2C"
BORDER = "#343434"
TEXT = "#F2F2F2"
MUTED = "#9AA0A6"
FAINT = "#70757A"
GREEN = "#43A047"
GREEN_HOVER = "#4CAF50"
AMBER = "#FB8C00"
YELLOW = "#FDD835"
ORANGE = "#FB8C00"
RED = "#E53935"
BLUE = "#64B5F6"
TRACK = "#3A3A3A"
PILL = "#2A2A2A"
PILL_OFF = "#202020"
SECONDARY = "#333333"
SECONDARY_HOVER = "#3D3D3D"
RED_HOVER = "#4A2A2A"
DISABLED_BG = "#2B2B2B"
DISABLED_FG = "#666666"
TITLEBAR_BG = "#181818"
TITLEBAR_HOVER = "#2B2B2B"
TITLEBAR_CLOSE_HOVER = "#C42B1C"

WINDOW_WIDTH = 940
WINDOW_HEIGHT = 650
TITLEBAR_HEIGHT = 36


class _MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]

GAUGE_SPECS = [
    ("RSRP", "dBm", -120.0, -75.0),
    ("RSSI", "dBm", -100.0, -50.0),
    ("SINR", "dB", -5.0, 25.0),
    ("RSRQ", "dB", -20.0, -3.0),
]

STEP_TITLES = [
    "Sign in to router",
    "Check router configuration",
    "Lock selected LTE band",
    "Set preferred antenna",
    "Apply preferred DNS",
    "Read signal quality",
]


PRESET_DIR_NAME = "B525 Auto Setup"
PRESET_FILENAME = "preset.json"

DEFAULT_PRESET: dict[str, str] = {
    "band": "LTE FDD 1800 (B3)",
    "antenna": "External",
    "dns": "Auto (ISP)",
}

# Option labels for the gear modal's "Preferred DNS" dropdown.
GEAR_DNS_OPTIONS = ["Auto (ISP)", "Cloudflare (1.1.1.1)", "Google (8.8.8.8)"]

FACTORY_SETUP_MESSAGE = "Router is in factory-reset mode — run Auto Setup first."


def preset_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expandvars("%LOCALAPPDATA%")
    if not base:
        base = os.path.expanduser("~")
    return os.path.join(base, PRESET_DIR_NAME, PRESET_FILENAME)


def load_preset() -> dict[str, str]:
    """Read the saved Auto Setup preset, falling back to the defaults."""
    try:
        with open(preset_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return dict(DEFAULT_PRESET)
    if not isinstance(data, dict):
        return dict(DEFAULT_PRESET)
    return {
        "band": str(data.get("band") or DEFAULT_PRESET["band"]),
        "antenna": str(data.get("antenna") or DEFAULT_PRESET["antenna"]),
        "dns": str(data.get("dns") or DEFAULT_PRESET["dns"]),
    }


def save_preset(data: dict[str, str]) -> None:
    path = preset_path()
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def resource_path(relative: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative)


def _mix(a: str, b: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    ar, ag, ab = int(a[1:3], 16), int(a[3:5], 16), int(a[5:7], 16)
    br, bg, bb = int(b[1:3], 16), int(b[3:5], 16), int(b[5:7], 16)
    return (
        f"#{round(ar + (br - ar) * t):02x}"
        f"{round(ag + (bg - ag) * t):02x}"
        f"{round(ab + (bb - ab) * t):02x}"
    )


def gauge_color(t: float) -> str:
    stops = [(0.0, RED), (0.34, ORANGE), (0.67, YELLOW), (1.0, GREEN)]
    t = max(0.0, min(1.0, t))
    for index in range(len(stops) - 1):
        t0, c0 = stops[index]
        t1, c1 = stops[index + 1]
        if t0 <= t <= t1:
            return _mix(c0, c1, (t - t0) / (t1 - t0))
    return stops[-1][1]


def _format_value(value: float | None) -> str:
    if value is None:
        return "—"
    if abs(value - round(value)) < 0.05:
        return str(int(round(value)))
    return f"{value:.1f}"


def _button(
    parent: tk.Misc,
    text: str,
    command: Callable[[], None],
    kind: str = "secondary",
    *,
    width: int | None = None,
) -> tk.Button:
    if kind == "primary":
        bg, fg, hover = GREEN, "#FFFFFF", GREEN_HOVER
    elif kind == "link":
        bg, fg, hover = CARD, BLUE, CARD_ACTIVE
    elif kind == "danger":
        bg, fg, hover = SECONDARY, TEXT, RED_HOVER
    else:
        bg, fg, hover = SECONDARY, TEXT, SECONDARY_HOVER
    btn = tk.Button(
        parent,
        text=text,
        command=command,
        bg=bg,
        fg=fg,
        activebackground=hover,
        activeforeground=fg,
        disabledforeground=DISABLED_FG,
        relief="flat",
        bd=0,
        highlightthickness=0,
        cursor="hand2",
        font=("Segoe UI", 9, "bold" if kind == "primary" else "normal"),
        padx=12,
        pady=6,
        width=width,
    )
    btn._kind = kind  # type: ignore[attr-defined]
    btn._bg = bg  # type: ignore[attr-defined]
    btn._hover = hover  # type: ignore[attr-defined]

    def enter(_event: object) -> None:
        if str(btn["state"]) != "disabled":
            btn.configure(bg=hover)

    def leave(_event: object) -> None:
        if str(btn["state"]) != "disabled":
            btn.configure(bg=bg)

    btn.bind("<Enter>", enter)
    btn.bind("<Leave>", leave)
    return btn


def _set_enabled(btn: tk.Button, enabled: bool) -> None:
    if enabled:
        btn.configure(
            state="normal",
            bg=btn._bg,  # type: ignore[attr-defined]
            cursor="hand2",
        )
    else:
        btn.configure(state="disabled", bg=DISABLED_BG, cursor="arrow")


class DeviceToggle:
    """Independent Wi-Fi / Wired filter button with a live device count."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        color: str,
        on_change: Callable[[], None],
    ):
        self.color = color
        self.on_change = on_change
        self.enabled = True
        self.frame = tk.Frame(parent, bg=PILL, padx=9, pady=6, cursor="hand2")
        self.dot = tk.Canvas(
            self.frame, width=8, height=8, bg=PILL, highlightthickness=0
        )
        self.dot.pack(side="left", padx=(0, 5))
        self.dot_id = self.dot.create_oval(1, 1, 7, 7, fill=color, outline="")
        self.title_label = tk.Label(
            self.frame,
            text=title,
            bg=PILL,
            fg=TEXT,
            font=("Segoe UI", 8, "bold"),
        )
        self.title_label.pack(side="left")
        self.value_label = tk.Label(
            self.frame,
            text="—",
            bg=PILL,
            fg=TEXT,
            font=("Segoe UI", 9, "bold"),
        )
        self.value_label.pack(side="right")
        for widget in (self.frame, self.dot, self.title_label, self.value_label):
            widget.bind("<Button-1>", self._toggle)

    def _toggle(self, _event: tk.Event) -> None:
        self.enabled = not self.enabled
        self._apply_style()
        self.on_change()

    def _apply_style(self) -> None:
        bg = PILL if self.enabled else PILL_OFF
        self.frame.configure(bg=bg)
        self.dot.configure(bg=bg)
        self.title_label.configure(bg=bg, fg=TEXT if self.enabled else FAINT)
        self.value_label.configure(bg=bg, fg=TEXT if self.enabled else FAINT)
        self.dot.itemconfigure(
            self.dot_id, fill=self.color if self.enabled else "#555555"
        )

    def set_value(self, text: str) -> None:
        self.value_label.configure(text=text)


class StepRow:
    def __init__(self, parent: tk.Misc, number: int, title: str):
        self.state = "pending"
        self.angle = 0
        self.frame = tk.Frame(parent, bg=CARD)
        self.frame.pack(fill="x", pady=1)
        self.icon = tk.Canvas(
            self.frame, width=26, height=26, bg=CARD, highlightthickness=0
        )
        self.icon.pack(side="left", padx=(0, 7), pady=2)
        text_frame = tk.Frame(self.frame, bg=CARD)
        text_frame.pack(side="left", fill="x", expand=True)
        self.title_label = tk.Label(
            text_frame,
            text=title,
            bg=CARD,
            fg="#C8C8C8",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        self.title_label.pack(fill="x", pady=(1, 0))
        self._number = number
        self.draw()

    def _set_bg(self, color: str) -> None:
        self.frame.configure(bg=color)
        self.icon.configure(bg=color)
        self.title_label.master.configure(bg=color)  # type: ignore[union-attr]
        self.title_label.configure(bg=color)

    def set_state(self, state: str) -> None:
        self.state = state
        active = state == "running"
        self._set_bg(CARD_ACTIVE if active else CARD)
        if state in ("done", "skipped", "error", "running"):
            self.title_label.configure(fg=TEXT)
        else:
            self.title_label.configure(fg="#C8C8C8")
        self.draw()

    def draw(self) -> None:
        c = self.icon
        c.delete("all")
        center = 13
        if self.state in ("done", "skipped"):
            c.create_oval(3, 3, 23, 23, fill=GREEN, outline=GREEN)
            c.create_line(
                8, 13, 11, 17, 19, 8, fill="white", width=2, capstyle="round",
                joinstyle="round",
            )
        elif self.state == "error":
            c.create_oval(3, 3, 23, 23, fill=RED, outline=RED)
            c.create_text(
                center, center, text="!", fill="white", font=("Segoe UI", 10, "bold")
            )
        elif self.state == "running":
            c.create_oval(3, 3, 23, 23, outline="#555555", width=2)
            c.create_arc(
                3, 3, 23, 23, start=self.angle, extent=-100, style="arc",
                outline=GREEN, width=2,
            )
        else:
            c.create_oval(3, 3, 23, 23, outline="#555555", width=2)
            c.create_text(
                center, center, text=str(self._number), fill=FAINT,
                font=("Segoe UI", 8, "bold"),
            )


class Gauge:
    def __init__(self, parent: tk.Misc, label: str, unit: str, vmin: float, vmax: float):
        self.label = label
        self.unit = unit
        self.vmin = vmin
        self.vmax = vmax
        self.value: float | None = None
        self.canvas = tk.Canvas(
            parent, width=200, height=140, bg=CARD, highlightthickness=0
        )
        self.canvas.pack(side="left", expand=True)
        self.draw()

    def set_value(self, value: float | None) -> None:
        self.value = value
        self.draw()

    def ratio(self) -> float:
        if self.value is None:
            return 0.0
        return max(0.0, min(1.0, (self.value - self.vmin) / (self.vmax - self.vmin)))

    def quality(self) -> tuple[str, str]:
        if self.value is None:
            return "No reading", FAINT
        r = self.ratio()
        if r >= 0.8:
            return "Excellent", "#66BB6A"
        if r >= 0.6:
            return "Good", "#9CCC65"
        if r >= 0.4:
            return "Fair", YELLOW
        if r >= 0.2:
            return "Weak", ORANGE
        return "Poor", RED

    def draw(self) -> None:
        c = self.canvas
        c.delete("all")
        box = (26, 2, 174, 130)
        c.create_arc(
            *box, start=225, extent=-270, style="arc", outline=TRACK, width=8
        )
        ratio = self.ratio()
        if self.value is not None and ratio > 0:
            segments = 72
            step = 270.0 / segments
            for i in range(segments):
                t0 = i / segments
                if t0 >= ratio:
                    break
                midpoint = (t0 + (i + 1) / segments) / 2.0
                c.create_arc(
                    *box,
                    start=225 - i * step,
                    extent=-(step + 0.7),
                    style="arc",
                    outline=gauge_color(midpoint),
                    width=8,
                )
        value_text = _format_value(self.value)
        c.create_text(100, 46, text=value_text, fill=TEXT, font=("Segoe UI", 20, "bold"))
        c.create_text(100, 68, text=self.unit, fill=MUTED, font=("Segoe UI", 8))
        c.create_text(100, 87, text=self.label, fill="#DDDDDD", font=("Segoe UI", 9, "bold"))
        q_text, q_color = self.quality()
        c.create_text(100, 106, text=q_text, fill=q_color, font=("Segoe UI", 8))
        c.create_text(
            27, 134, text=_format_value(self.vmin), fill=FAINT,
            font=("Segoe UI", 7), anchor="w",
        )
        c.create_text(
            173, 134, text=_format_value(self.vmax), fill=FAINT,
            font=("Segoe UI", 7), anchor="e",
        )


_INSTANCE_MUTEX: Any = None
SINGLE_INSTANCE_MUTEX = "Local\\B525-AutoSetup-SingleInstance"


def _acquire_single_instance() -> bool:
    """Create the named mutex; False when another copy already owns it."""
    global _INSTANCE_MUTEX
    if os.name != "nt":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        _INSTANCE_MUTEX = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
        return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def _activate_existing_instance() -> None:
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, "B525 LTE Setup")
        if hwnd:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def _serving_text(signal: dict[str, Any]) -> str:
    band = signal.get("band")
    pci = signal.get("pci")
    cell_id = signal.get("cell_id")
    band_text = f"B{band}" if band is not None else "—"
    pci_text = str(pci) if pci not in (None, "") else "—"
    cell_text = str(cell_id) if cell_id not in (None, "") else "—"
    return f"Serving cell: {band_text} · PCI: {pci_text} · Cell ID: {cell_text}"


class App:
    def __init__(self, root: tk.Tk):
        if not _acquire_single_instance():
            _activate_existing_instance()
            try:
                root.destroy()
            except Exception:
                pass
            raise SystemExit(0)
        self.root = root
        self.queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self.client: B525Client | None = None
        self.flow: SetupFlow | None = None
        self._janitor_process: Any = None
        self.cancel = threading.Event()
        self.running = False
        self.refreshing = False
        self.control_busy = False
        self.session_ready = False
        self.spinner_angle = 0
        self.progress_ratio = 0.0
        self._value_labels: dict[str, tk.Label] = {}
        self._closing = False
        self._polling = False
        self._poll_inflight = False
        self._retry_after_id: str | None = None
        self._current_band_code: str | None = None
        self._current_antenna = 0
        self._current_dns = "Auto (ISP)"
        self.needs_factory_setup = False
        self._band_label_to_code: dict[str, str] = {}
        self._band_code_to_label: dict[str, str] = {}
        self._band_options: list[dict[str, str]] = []
        self._drag_offset: tuple[int, int] | None = None

        self.root.title("B525 LTE Setup")
        self.root.configure(bg=BG)
        # A custom title bar keeps the window to exactly Minimize and Close
        # without the grayed-out Maximize button Windows draws for fixed-size
        # native frames.
        self.root.overrideredirect(True)
        self.root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        self.root.minsize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.root.maxsize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Alt-F4>", self._alt_f4)
        self.root.bind("<Map>", self._on_map)
        self._set_icon()
        self._center()
        self.root.after(120, self._apply_window_chrome)
        self._configure_styles()

        self._build_titlebar()
        self._build_header()
        self._build_gauges()
        self._build_body()

        self._set_status("STARTING", MUTED)
        self._set_controls_enabled(False)
        self.root.after(80, self._poll)
        self.root.after(60, self._tick)
        self.root.after(180, self._auto_start)

    # ------------------------------------------------------------------ layout
    def _set_icon(self) -> None:
        path = resource_path(os.path.join("assets", "icon.ico"))
        try:
            if os.path.exists(path):
                self.root.iconbitmap(path)
        except Exception:
            pass

    def _center(self) -> None:
        self.root.update_idletasks()
        x = max(0, (self.root.winfo_screenwidth() - WINDOW_WIDTH) // 2)
        y = max(0, (self.root.winfo_screenheight() - WINDOW_HEIGHT) // 3)
        self.root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}+{x}+{y}")

    def _top_hwnd(self) -> int:
        """Return the real top-level HWND behind Tk's overrideredirect child."""
        try:
            user32 = ctypes.windll.user32
            user32.GetParent.argtypes = [ctypes.c_void_p]
            user32.GetParent.restype = ctypes.c_void_p
            child = int(self.root.winfo_id())
            parent = user32.GetParent(ctypes.c_void_p(child))
            return int(parent or child)
        except Exception:
            return int(self.root.winfo_id())

    def _on_map(self, event: tk.Event) -> None:
        if event.widget is self.root:
            self.root.after_idle(self._apply_window_chrome)

    def _apply_window_chrome(self) -> None:
        try:
            self.root.update_idletasks()
            user32 = ctypes.windll.user32
            # Borderless Tk windows are tool windows by default. Clearing
            # WS_EX_TOOLWINDOW and forcing WS_EX_APPWINDOW keeps the window in
            # the taskbar/Alt-Tab and lets it restore after minimizing.
            for hwnd in {self._top_hwnd(), int(self.root.winfo_id())}:
                ex_style = user32.GetWindowLongW(hwnd, -20)
                ex_style = (ex_style | 0x00040000) & ~0x00000080
                user32.SetWindowLongW(hwnd, -20, ex_style)
                user32.SetWindowPos(
                    hwnd, 0, 0, 0, 0, 0, 0x0027  # NOMOVE|NOSIZE|NOZORDER|FRAMECHANGED
                )
            hwnd = self._top_hwnd()
            icon_path = resource_path(os.path.join("assets", "icon.ico"))
            if os.path.exists(icon_path):
                user32.LoadImageW.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_wchar_p,
                    ctypes.c_uint,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_uint,
                ]
                user32.LoadImageW.restype = ctypes.c_void_p
                icon = user32.LoadImageW(
                    None, icon_path, 1, 0, 0, 0x00000010 | 0x00000040
                )
                if icon:
                    user32.SendMessageW.argtypes = [
                        ctypes.c_void_p,
                        ctypes.c_uint,
                        ctypes.c_void_p,
                        ctypes.c_void_p,
                    ]
                    user32.SendMessageW.restype = ctypes.c_void_p
                    user32.SendMessageW(hwnd, 0x0080, 0, icon)  # ICON_SMALL
                    user32.SendMessageW(hwnd, 0x0080, 1, icon)  # ICON_BIG
            dwmapi = ctypes.windll.dwmapi
            corner = ctypes.c_int(2)  # DWMWCP_ROUND
            dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
            border = ctypes.c_int(0x00303030)  # COLORREF
            dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border), ctypes.sizeof(border))
            margins = _MARGINS(1, 1, 1, 1)
            dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
        except Exception:
            pass

    def _build_titlebar(self) -> None:
        bar = tk.Frame(self.root, bg=TITLEBAR_BG, height=TITLEBAR_HEIGHT)
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)

        close_btn = tk.Label(
            bar,
            text="✕",
            bg=TITLEBAR_BG,
            fg="#C8C8C8",
            font=("Segoe UI", 10),
            width=4,
            cursor="hand2",
        )
        close_btn.pack(side="right", fill="y")
        close_btn.bind("<Button-1>", lambda _event: self._on_close())
        close_btn.bind(
            "<Enter>", lambda _event: close_btn.configure(bg=TITLEBAR_CLOSE_HOVER, fg="#FFFFFF")
        )
        close_btn.bind(
            "<Leave>", lambda _event: close_btn.configure(bg=TITLEBAR_BG, fg="#C8C8C8")
        )

        minimize_btn = tk.Label(
            bar,
            text="—",
            bg=TITLEBAR_BG,
            fg="#C8C8C8",
            font=("Segoe UI", 10),
            width=4,
            cursor="hand2",
        )
        minimize_btn.pack(side="right", fill="y")
        minimize_btn.bind("<Button-1>", lambda _event: self._minimize_window())
        minimize_btn.bind(
            "<Enter>", lambda _event: minimize_btn.configure(bg=TITLEBAR_HOVER)
        )
        minimize_btn.bind(
            "<Leave>", lambda _event: minimize_btn.configure(bg=TITLEBAR_BG)
        )

        icon = tk.Canvas(
            bar, width=18, height=18, bg=TITLEBAR_BG, highlightthickness=0
        )
        icon.pack(side="left", padx=(14, 8))
        icon.create_rectangle(2, 2, 16, 16, fill=GREEN, outline="")
        icon.create_text(9, 9, text="B", fill="#FFFFFF", font=("Segoe UI", 8, "bold"))

        title = tk.Label(
            bar,
            text="B525 LTE Setup",
            bg=TITLEBAR_BG,
            fg="#E6E6E6",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        title.pack(side="left")

        for widget in (bar, icon, title):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._drag_window)
            widget.bind("<ButtonRelease-1>", self._end_drag)
            widget.bind("<Double-Button-1>", lambda _event: "break")

    def _start_drag(self, event: tk.Event) -> None:
        self._drag_offset = (
            event.x_root - self.root.winfo_x(),
            event.y_root - self.root.winfo_y(),
        )

    def _drag_window(self, event: tk.Event) -> None:
        if self._drag_offset is None:
            return
        x = event.x_root - self._drag_offset[0]
        y = event.y_root - self._drag_offset[1]
        self.root.geometry(f"+{x}+{y}")

    def _end_drag(self, _event: tk.Event) -> None:
        self._drag_offset = None

    def _minimize_window(self) -> None:
        try:
            ctypes.windll.user32.ShowWindow(self._top_hwnd(), 6)  # SW_MINIMIZE
        except Exception:
            try:
                self.root.iconify()
            except Exception:
                pass

    def _alt_f4(self, _event: tk.Event) -> str:
        self._on_close()
        return "break"

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Dark.TCombobox",
            fieldbackground=SECONDARY,
            background=SECONDARY,
            foreground=TEXT,
            arrowcolor=TEXT,
            bordercolor=BORDER,
            lightcolor=SECONDARY,
            darkcolor=SECONDARY,
            padding=(6, 4),
            relief="flat",
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[
                ("readonly", SECONDARY),
                ("disabled", DISABLED_BG),
            ],
            foreground=[
                ("readonly", TEXT),
                ("disabled", DISABLED_FG),
            ],
            selectbackground=[("readonly", SECONDARY)],
            selectforeground=[("readonly", TEXT)],
            background=[("readonly", SECONDARY)],
            arrowcolor=[("disabled", DISABLED_FG)],
        )
        self.root.option_add("*TCombobox*Listbox.background", SECONDARY)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", GREEN)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
        self.root.option_add("*TCombobox*Listbox.font", ("Segoe UI", 9))

    def _build_header(self) -> None:
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=20, pady=(9, 4))
        left = tk.Frame(header, bg=BG)
        left.pack(side="left")
        tk.Label(
            left,
            text="B525 LTE Setup",
            bg=BG,
            fg=TEXT,
            font=("Segoe UI", 18, "bold"),
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            left,
            text=f"Huawei B525s-65a  -  {DEFAULT_URL.replace('http://', '')}",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(anchor="w", pady=(1, 0))

        self.refresh_btn = _button(header, "Refresh", self._refresh, "secondary")
        self.refresh_btn.pack(side="right", padx=(8, 0))

        self.reboot_btn = _button(header, "Reboot", self._reboot, "danger")
        self.reboot_btn.pack(side="right", padx=(8, 0))

        center = tk.Frame(header, bg=BG)
        center.place(relx=0.5, rely=0.5, anchor="center")
        self.run_setup_btn = _button(
            center, "Run Auto Setup", self._run_auto_setup, "primary"
        )
        self.run_setup_btn.pack(side="left", padx=(0, 4))
        self.gear_btn = _button(center, "Settings", self._open_gear_modal, "secondary")
        self.gear_btn.pack(side="left")
        self._set_header_buttons(False)

        self.signal_bars = tk.Canvas(
            header, width=38, height=20, bg=BG, highlightthickness=0
        )
        self.signal_bars.pack(side="right", padx=(10, 2))
        self.network_badge = tk.Label(
            header,
            text="",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=3,
        )
        self.network_badge.pack(side="right", padx=(8, 0))
        self._draw_signal_bars(None)

        pill = tk.Frame(header, bg=PILL, padx=12, pady=6)
        pill.pack(side="right")
        self.status_dot = tk.Canvas(
            pill, width=9, height=9, bg=PILL, highlightthickness=0
        )
        self.status_dot.pack(side="left", padx=(0, 6))
        self.status_dot_id = self.status_dot.create_oval(
            1, 1, 8, 8, fill=MUTED, outline=""
        )
        self.status_label = tk.Label(
            pill,
            text="STARTING",
            bg=PILL,
            fg=MUTED,
            font=("Segoe UI", 8, "bold"),
        )
        self.status_label.pack(side="left")

    def _card(self, parent: tk.Misc) -> tk.Frame:
        return tk.Frame(
            parent,
            bg=CARD,
            highlightbackground=BORDER,
            highlightthickness=1,
        )

    def _build_body(self) -> None:
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=(0, 0))
        body.grid_columnconfigure(0, weight=3, minsize=552)
        body.grid_columnconfigure(1, weight=2, minsize=328)
        body.grid_rowconfigure(0, weight=1)

        self._build_progress_card(body)
        self._build_status_card(body)

    def _build_progress_card(self, parent: tk.Misc) -> None:
        card = self._card(parent)
        card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="both", expand=True, padx=16, pady=9)

        head = tk.Frame(inner, bg=CARD)
        head.pack(fill="x")
        tk.Label(
            head,
            text="Setup Progress",
            bg=CARD,
            fg=TEXT,
            font=("Segoe UI", 11, "bold"),
            anchor="w",
        ).pack(side="left")
        self.percent_label = tk.Label(
            head,
            text="0%",
            bg=CARD,
            fg=MUTED,
            font=("Segoe UI", 9, "bold"),
        )
        self.percent_label.pack(side="right")

        self.progress_canvas = tk.Canvas(
            inner, height=6, bg=CARD, highlightthickness=0
        )
        self.progress_canvas.pack(fill="x", pady=(5, 6))
        self.progress_canvas.bind("<Configure>", lambda _e: self._draw_progress())

        self.steps_frame = tk.Frame(inner, bg=CARD)
        self.steps_frame.pack(fill="x")
        self.rows: list[StepRow] = []
        for index, title in enumerate(STEP_TITLES, start=1):
            self.rows.append(StepRow(self.steps_frame, index, title))

    def _build_status_card(self, parent: tk.Misc) -> None:
        card = self._card(parent)
        card.grid(row=0, column=1, sticky="nsew")
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="both", expand=True, padx=14, pady=9)

        head = tk.Frame(inner, bg=CARD)
        head.pack(fill="x")
        tk.Label(
            head,
            text="Router Status",
            bg=CARD,
            fg=TEXT,
            font=("Segoe UI", 11, "bold"),
            anchor="w",
        ).pack(side="left")
        self.live_label = tk.Label(
            head,
            text="",
            bg=CARD,
            fg=GREEN,
            font=("Segoe UI", 8, "bold"),
        )
        self.live_label.pack(side="right")

        info = tk.Frame(inner, bg=CARD)
        info.pack(fill="x", pady=(6, 4))
        info.grid_columnconfigure(1, weight=1)
        for row_index, (key, label) in enumerate((("ssid", "Wi-Fi SSID"),)):
            tk.Label(
                info,
                text=label,
                bg=CARD,
                fg=MUTED,
                font=("Segoe UI", 8),
                anchor="w",
            ).grid(row=row_index, column=0, sticky="w", pady=1)
            value = tk.Label(
                info,
                text="—",
                bg=CARD,
                fg=TEXT,
                font=("Segoe UI", 8, "bold"),
                anchor="e",
                justify="right",
            )
            value.grid(row=row_index, column=1, sticky="e", pady=1)
            self._value_labels[key] = value

        tk.Frame(inner, bg=BORDER, height=1).pack(fill="x", pady=(2, 7))

        self.band_var = tk.StringVar(value="—")
        self.antenna_var = tk.StringVar(value="—")
        self.dns_var = tk.StringVar(value="—")

        self.band_combo = self._control_row(
            inner, "LTE band", self.band_var, self._on_band_selected
        )
        self.band_hint = tk.Label(
            inner,
            text=_serving_text({}),
            bg=CARD,
            fg=FAINT,
            font=("Segoe UI", 8),
            anchor="w",
        )
        self.band_hint.pack(fill="x", padx=(58, 0), pady=(0, 3))

        self.antenna_combo = self._control_row(
            inner,
            "Antenna",
            self.antenna_var,
            self._on_antenna_selected,
            values=[label for label, _value in ANTENNA_OPTIONS],
        )
        self.dns_combo = self._control_row(
            inner,
            "DNS",
            self.dns_var,
            self._on_dns_selected,
            values=[label for label, _manual, _primary, _secondary in DNS_OPTIONS],
        )

        tk.Frame(inner, bg=BORDER, height=1).pack(fill="x", pady=(5, 7))

        badges = tk.Frame(inner, bg=CARD)
        badges.pack(fill="x")
        self.wifi_toggle = DeviceToggle(
            badges, "Wi-Fi", BLUE, self._render_device_list
        )
        self.wifi_toggle.frame.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.wired_toggle = DeviceToggle(
            badges, "Wired", GREEN, self._render_device_list
        )
        self.wired_toggle.frame.pack(side="left", fill="x", expand=True, padx=(4, 0))

        self.device_list_frame = tk.Frame(inner, bg="#202020")
        self.device_list = tk.Listbox(
            self.device_list_frame,
            bg="#202020",
            fg=TEXT,
            selectbackground=SECONDARY,
            selectforeground=TEXT,
            highlightthickness=0,
            bd=0,
            activestyle="none",
            font=("Segoe UI", 8),
            height=5,
        )
        device_scroll = tk.Scrollbar(
            self.device_list_frame,
            orient="vertical",
            command=self.device_list.yview,
            bg=CARD,
            troughcolor="#202020",
            activebackground=SECONDARY,
            highlightthickness=0,
            bd=0,
            width=8,
        )
        self.device_list.configure(yscrollcommand=device_scroll.set)
        self.device_list.pack(side="left", fill="both", expand=True)
        device_scroll.pack(side="right", fill="y")
        self.device_list_frame.pack(fill="both", expand=True, pady=(6, 0))
        self._devices: dict[str, Any] = {}
        self._device_rows: list[str] = []

        self.status_activity = tk.Label(
            inner,
            text="Starting automatically…",
            bg=CARD,
            fg=MUTED,
            font=("Segoe UI", 8),
            anchor="w",
            justify="left",
            wraplength=292,
        )
        self.status_activity.pack(fill="x", pady=(7, 0))

    def _control_row(
        self,
        parent: tk.Misc,
        label: str,
        variable: tk.StringVar,
        callback: Callable[[], None],
        *,
        values: list[str] | None = None,
    ) -> ttk.Combobox:
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=2)
        tk.Label(
            row,
            text=label,
            bg=CARD,
            fg=MUTED,
            font=("Segoe UI", 8),
            anchor="w",
            width=8,
        ).pack(side="left")
        combo = ttk.Combobox(
            row,
            textvariable=variable,
            state="disabled",
            style="Dark.TCombobox",
            values=values or [],
            width=24,
            font=("Segoe UI", 8),
        )
        combo.pack(side="left", fill="x", expand=True)
        combo.bind("<<ComboboxSelected>>", lambda _event: callback())
        return combo

    def _render_device_list(self) -> None:
        show_wifi = self.wifi_toggle.enabled
        show_wired = self.wired_toggle.enabled
        if not show_wifi and not show_wired:
            self.device_list_frame.pack_forget()
            return
        if not self.device_list_frame.winfo_manager():
            self.device_list_frame.pack(
                fill="both", expand=True, pady=(6, 0), before=self.status_activity
            )

        hosts = self._devices.get("hosts") or []
        rows: list[str] = []
        for host in hosts:
            kind = host.get("kind")
            if kind == "wifi" and not show_wifi:
                continue
            if kind == "wired" and not show_wired:
                continue
            name = (host.get("HostName") or "").strip() or "Unknown"
            ip = (host.get("IpAddress") or "").strip() or "—"
            mac = (host.get("MacAddress") or "").strip() or "—"
            label = "Wi-Fi" if kind == "wifi" else "Wired"
            rows.append(f"{name}  ·  {ip}  ·  {mac}  ·  {label}")
        if not rows:
            rows = ["No connected devices"]
        if rows == self._device_rows:
            return
        self._device_rows = rows
        self.device_list.delete(0, "end")
        for row in rows:
            self.device_list.insert("end", row)

    def _build_gauges(self) -> None:
        card = self._card(self.root)
        self.gauge_card = card
        card.pack(side="bottom", fill="x", padx=20, pady=(8, 10))
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="x", padx=16, pady=(7, 4))
        head = tk.Frame(inner, bg=CARD)
        head.pack(fill="x")
        tk.Label(
            head,
            text="Signal Quality",
            bg=CARD,
            fg=TEXT,
            font=("Segoe UI", 11, "bold"),
        ).pack(side="left")
        self.updated_label = tk.Label(
            head,
            text="Updated: —",
            bg=CARD,
            fg=MUTED,
            font=("Segoe UI", 8),
        )
        self.updated_label.pack(side="right")
        gauge_row = tk.Frame(inner, bg=CARD)
        gauge_row.pack(fill="x", pady=(1, 0))
        self.gauges = [Gauge(gauge_row, *spec) for spec in GAUGE_SPECS]

    def _draw_progress(self) -> None:
        canvas = self.progress_canvas
        canvas.delete("all")
        width = max(1, canvas.winfo_width())
        canvas.create_rectangle(0, 0, width, 6, fill=TRACK, outline="")
        if self.progress_ratio > 0:
            canvas.create_rectangle(
                0,
                0,
                max(2, int(width * self.progress_ratio)),
                6,
                fill=GREEN,
                outline="",
            )

    # ------------------------------------------------------------------ status
    def _draw_signal_bars(self, count: int | None) -> None:
        canvas = getattr(self, "signal_bars", None)
        if canvas is None:
            return
        canvas.delete("all")
        active = max(0, min(5, count or 0))
        for index in range(5):
            x = 4 + index * 6
            height = 5 + index * 3
            canvas.create_rectangle(
                x,
                18 - height,
                x + 4,
                18,
                fill=GREEN if index < active else TRACK,
                outline="",
            )

    def _apply_monitoring(self, monitoring: dict[str, Any] | None) -> None:
        if not monitoring:
            return
        self._draw_signal_bars(monitoring.get("signal_icon"))
        network = str(monitoring.get("network_type_ex") or "")
        if network == "1011":
            self.network_badge.configure(text="4G+", bg="#17351F", fg="#69F0AE")
        elif network == "101":
            self.network_badge.configure(text="4G", bg=PILL, fg=TEXT)
        else:
            self.network_badge.configure(text="", bg=BG, fg=MUTED)

    def _set_status(self, text: str, color: str) -> None:
        self.status_label.configure(text=text, fg=color)
        self.status_dot.itemconfigure(self.status_dot_id, fill=color)

    def _set_activity(self, text: str) -> None:
        short = text if len(text) <= 96 else text[:93].rstrip() + "..."
        if hasattr(self, "status_activity"):
            self.status_activity.configure(text=short)

    def _factory_guard(self) -> None:
        """Refuse manual edits until Auto Setup has finished on a fresh router."""
        self._set_activity(FACTORY_SETUP_MESSAGE)
        messagebox.showwarning("Factory reset", FACTORY_SETUP_MESSAGE, parent=self.root)

    def _set_busy(self, busy: bool) -> None:
        self.running = busy
        self._set_header_buttons(not busy and not self._closing)
        self._set_controls_enabled(not busy and not self.control_busy)

    def _set_controls_enabled(self, enabled: bool) -> None:
        enabled = enabled and not self.needs_factory_setup
        state = "readonly" if enabled else "disabled"
        for combo in (self.band_combo, self.antenna_combo, self.dns_combo):
            combo.configure(state=state)
        self.live_label.configure(text="LIVE" if enabled else "")

    def _set_header_buttons(
        self, enabled: bool, *, reboot: bool | None = None
    ) -> None:
        if reboot is None:
            reboot = enabled and not self.needs_factory_setup
        _set_enabled(self.refresh_btn, enabled)
        _set_enabled(self.reboot_btn, reboot)
        if hasattr(self, "run_setup_btn"):
            _set_enabled(self.run_setup_btn, enabled)
        if hasattr(self, "gear_btn"):
            _set_enabled(self.gear_btn, enabled)

    # ------------------------------------------------------------------ startup
    def _auto_start(self) -> None:
        """Connect/sign in and start live monitoring (no config changes)."""
        self._start_flow(auto_setup=None)

    def _run_auto_setup(self) -> None:
        """Run Auto Setup using the saved preset."""
        if self._closing or self.running:
            return
        preset = load_preset()
        self._start_flow(auto_setup=preset)

    def _start_flow(self, auto_setup: dict[str, Any] | None = None) -> None:
        if self._closing or self.running:
            return
        self._cancel_retry()
        self._stop_polling()
        self._reset_dashboard()
        self.session_ready = False
        self.cancel = threading.Event()
        if self.client is not None:
            try:
                self.client.close()
            except Exception:
                pass
        self.client = B525Client(log=self._thread_message)
        self.flow = SetupFlow(self.client, self.queue.put, self.cancel, auto_setup=auto_setup)
        self._set_busy(True)
        self._set_status("CONNECTING", AMBER)
        if auto_setup:
            self._set_activity("Running Auto Setup...")
        else:
            self._set_activity("Connecting to router...")
        threading.Thread(target=self.flow.run, daemon=True).start()

    def _open_gear_modal(self) -> None:
        if self._closing:
            return
        preset = load_preset()
        dlg = tk.Toplevel(self.root)
        dlg.title("Auto Setup Preset")
        dlg.configure(bg=BG)
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        frame = tk.Frame(dlg, bg=BG, padx=16, pady=14)
        frame.pack(fill="both", expand=True)
        tk.Label(
            frame,
            text="Auto Setup Preset",
            bg=BG,
            fg=TEXT,
            font=("Segoe UI", 11, "bold"),
            anchor="w",
        ).pack(anchor="w", pady=(0, 10))

        # Band options
        band_labels = [opt["label"] for opt in self._band_options] if self._band_options else []
        if not band_labels:
            band_labels = ["LTE FDD 1800 (B3)"]
        if preset.get("band") and preset["band"] not in band_labels:
            band_labels.insert(0, preset["band"])

        antenna_labels = [label for label, _v in ANTENNA_OPTIONS]
        dns_labels = list(GEAR_DNS_OPTIONS)

        def add_row(label: str, values: list[str], current: str) -> tk.StringVar:
            row = tk.Frame(frame, bg=BG)
            row.pack(fill="x", pady=4)
            tk.Label(
                row, text=label, bg=BG, fg=MUTED, font=("Segoe UI", 9),
                width=16, anchor="w",
            ).pack(side="left")
            var = tk.StringVar(value=current if current in values else (values[0] if values else ""))
            combo = ttk.Combobox(
                row, textvariable=var, state="readonly",
                values=values, width=28, style="Dark.TCombobox", font=("Segoe UI", 9),
            )
            combo.pack(side="left", fill="x", expand=True)
            return var

        band_var = add_row("Preferred LTE Band", band_labels, preset.get("band", DEFAULT_PRESET["band"]))
        antenna_var = add_row("Preferred Antenna", antenna_labels, preset.get("antenna", DEFAULT_PRESET["antenna"]))
        dns_var = add_row("Preferred DNS", dns_labels, preset.get("dns", DEFAULT_PRESET["dns"]))

        btns = tk.Frame(frame, bg=BG)
        btns.pack(fill="x", pady=(14, 0))

        def on_save() -> None:
            data = {
                "band": band_var.get() or DEFAULT_PRESET["band"],
                "antenna": antenna_var.get() or DEFAULT_PRESET["antenna"],
                "dns": dns_var.get() or DEFAULT_PRESET["dns"],
            }
            # resolve band code if known
            for opt in self._band_options:
                if opt.get("label") == data["band"]:
                    data["band_code"] = opt.get("code", "")
                    break
            try:
                save_preset(data)
                self._set_activity("Auto Setup preset saved.")
            except Exception as exc:
                messagebox.showerror("Preset", f"Could not save preset: {exc}", parent=dlg)
                return
            dlg.destroy()

        def on_cancel() -> None:
            dlg.destroy()

        save_btn = _button(btns, "Save", on_save, "primary", width=10)
        save_btn.pack(side="right", padx=(8, 0))
        cancel_btn = _button(btns, "Cancel", on_cancel, "secondary", width=10)
        cancel_btn.pack(side="right")

        # Center dialog over root
        dlg.update_idletasks()
        try:
            rx = self.root.winfo_x()
            ry = self.root.winfo_y()
            rw = self.root.winfo_width()
            rh = self.root.winfo_height()
            dw = dlg.winfo_width()
            dh = dlg.winfo_height()
            dlg.geometry(f"+{rx + max(0, (rw - dw)//2)}+{ry + max(0, (rh - dh)//3)}")
        except Exception:
            pass
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _reset_dashboard(self) -> None:
        for row in self.rows:
            row.set_state("pending")
        self.progress_ratio = 0.0
        self.percent_label.configure(text="0%")
        self._draw_progress()
        for key in self._value_labels:
            self._value_labels[key].configure(text="—", fg=TEXT)
        self.updated_label.configure(text="Updated: —")
        for gauge in self.gauges:
            gauge.set_value(None)
        self._draw_signal_bars(None)
        self.network_badge.configure(text="", bg=BG, fg=MUTED)
        self.band_var.set("—")
        self.antenna_var.set("—")
        self.dns_var.set("—")
        self.band_hint.configure(text=_serving_text({}))
        self._set_devices({})
        self._current_band_code = None
        self._current_antenna = 0
        self._current_dns = "Auto (ISP)"
        self.live_label.configure(text="")

    # ------------------------------------------------------------------ events
    def _thread_message(self, text: str) -> None:
        self.queue.put({"type": "message", "text": text})

    def _poll(self) -> None:
        try:
            while True:
                event = self.queue.get_nowait()
                self._handle_event(event)
        except queue.Empty:
            pass
        if not self._closing:
            self.root.after(70, self._poll)

    def _handle_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "step":
            index = int(event.get("index", 0))
            if 1 <= index <= len(self.rows):
                self.rows[index - 1].set_state(event.get("state", "pending"))
                completed = sum(
                    1 for row in self.rows if row.state in ("done", "skipped")
                )
                self.progress_ratio = completed / len(self.rows)
                self.percent_label.configure(text=f"{round(self.progress_ratio * 100)}%")
                self._draw_progress()
            if event.get("state") == "error":
                self._set_status("ERROR", RED)
        elif kind == "message":
            self._set_activity(event.get("text", ""))
        elif kind == "summary":
            self._apply_snapshot(event.get("data", {}))
        elif kind == "complete":
            self.session_ready = True
            self._set_busy(False)
            self._set_status("LIVE", GREEN)
            self._set_activity("Live monitoring active · signal and devices update every 2 s.")
            self._set_header_buttons(True)
            self._start_polling()
            self._queue_status_load()
        elif kind == "fatal":
            self.session_ready = False
            self._set_busy(False)
            self._set_controls_enabled(False)
            self._set_status("ERROR", RED)
            message = event.get("message", "Unknown error")
            self._set_activity(message)
            self._set_header_buttons(not self._closing, reboot=False)
            if event.get("code") == "NETWORK":
                self._schedule_retry(15)
        elif kind == "live":
            self._apply_live(event)
        elif kind == "live_error":
            if not self._closing:
                self._set_status("RETRYING", AMBER)
                self._set_activity(
                    "Connection lost. Retrying automatically… "
                    + str(event.get("message", ""))
                )
        elif kind == "live_done":
            self._poll_inflight = False
            if self._polling and not self._closing:
                self.root.after(2000, self._poll_worker_start)
        elif kind == "status":
            self.refreshing = False
            self.session_ready = True
            self._apply_status(event.get("data", {}))
            self._set_header_buttons(not self.running and not self._closing)
        elif kind == "status_error":
            self.refreshing = False
            self._set_header_buttons(not self.running and not self._closing)
            self._set_status("RETRYING", AMBER)
            self._set_activity(f"Status refresh failed: {event.get('message', '')}")
        elif kind == "control_ok":
            self.control_busy = False
            self.session_ready = True
            self._set_controls_enabled(True)
            self._set_header_buttons(True)
            self._set_status("LIVE", GREEN)
            self._set_activity(event.get("message", ""))
            self._queue_status_load()
        elif kind == "control_error":
            self.control_busy = False
            self._set_controls_enabled(True)
            self._set_header_buttons(True)
            self._set_status("ERROR", RED)
            self._set_activity(event.get("message", "The setting could not be applied."))
            self._sync_controls()
        elif kind == "reboot_ok":
            self.control_busy = False
            self.session_ready = False
            self._stop_polling()
            self.client = None
            self._set_controls_enabled(False)
            _set_enabled(self.refresh_btn, not self._closing)
            _set_enabled(self.reboot_btn, False)
            self._set_status("REBOOTING", AMBER)
            self._set_activity(
                event.get(
                    "message",
                    "Router is rebooting. It will be back in about one minute.",
                )
            )
        elif kind == "reboot_error":
            self.control_busy = False
            self._set_controls_enabled(True)
            self._set_header_buttons(not self.running and not self._closing)
            self._set_status("ERROR", RED)
            self._set_activity(event.get("message", "The router could not be rebooted."))
        # Progress spinner
        if self.running:
            self._set_busy(True)

    def _apply_snapshot(self, data: dict[str, Any]) -> None:
        if not data:
            return
        signal = data.get("signal") or {}
        for gauge, key in zip(self.gauges, ("rsrp", "rssi", "sinr", "rsrq")):
            gauge.set_value(signal.get(key))
        self._apply_monitoring(data.get("monitoring"))
        self.updated_label.configure(text=f"Updated: {data.get('updated', '—')}")

        self._value_labels["ssid"].configure(text=data.get("ssid") or "—")

        code = data.get("band_code")
        if code:
            self._current_band_code = code
            self._sync_band_combo(code)
        self.band_hint.configure(text=_serving_text(signal))

        antenna_set = data.get("antenna_set")
        if antenna_set in ANTENNA_LABEL_BY_VALUE:
            self._current_antenna = int(antenna_set)
            self.antenna_var.set(ANTENNA_LABEL_BY_VALUE[int(antenna_set)])
        provider = data.get("dns_provider")
        if provider:
            self._current_dns = str(provider)
            self.dns_var.set(str(provider))
        self._set_devices(data.get("devices") or {})

    def _apply_live(self, event: dict[str, Any]) -> None:
        signal = event.get("signal") or {}
        for gauge, key in zip(self.gauges, ("rsrp", "rssi", "sinr", "rsrq")):
            gauge.set_value(signal.get(key))
        self._apply_monitoring(event.get("monitoring"))
        self.updated_label.configure(
            text=f"Updated: {event.get('updated') or '—'}"
        )
        self.band_hint.configure(text=_serving_text(signal))
        self._set_devices(event.get("devices") or {})
        if not self.running and not self.control_busy and not self.refreshing:
            if str(self.status_label.cget("text")) in ("RETRYING", "ERROR"):
                if self.needs_factory_setup:
                    self._set_status("SETUP", AMBER)
                    self._set_activity(FACTORY_SETUP_MESSAGE)
                else:
                    self._set_status("LIVE", GREEN)
                    self._set_activity(
                        "Live monitoring active · signal and devices update every 2 s."
                    )

    def _set_devices(self, devices: dict[str, Any]) -> None:
        self._devices = devices or {}
        wireless = self._devices.get("wireless")
        wired = self._devices.get("wired")
        self.wifi_toggle.set_value(str(wireless) if wireless is not None else "—")
        self.wired_toggle.set_value(str(wired) if wired is not None else "—")
        self._render_device_list()

    # ------------------------------------------------------------------ data
    def _queue_status_load(self) -> None:
        if self.client is None or self._closing:
            return
        if self.refreshing:
            return
        self.refreshing = True
        self._set_header_buttons(False)
        client = self.client
        self._set_status("REFRESHING", BLUE)
        self._set_activity("Reading router status…")

        def worker() -> None:
            try:
                info = client.get_device_information()
                net = client.get_net_mode()
                antenna_set = client.get_antenna_set_type()
                dns = client.get_dns_settings()
                devices = client.get_connected_devices()
                ssids = client.get_wlan_ssids()
                signal = client.get_signal()
                monitoring = client.get_monitoring_status()
                options = client.get_band_options()
                try:
                    needs_factory_setup = client.needs_factory_setup()
                except Exception:
                    needs_factory_setup = False
                self.queue.put(
                    {
                        "type": "status",
                        "data": {
                            "info": info,
                            "net": net,
                            "antenna_set": antenna_set,
                            "dns": dns,
                            "devices": devices,
                            "ssids": ssids,
                            "signal": signal,
                            "monitoring": monitoring,
                            "options": options,
                            "needs_factory_setup": needs_factory_setup,
                        },
                    }
                )
            except Exception as exc:
                self.queue.put({"type": "status_error", "message": str(exc)})

        threading.Thread(target=worker, daemon=True).start()

    def _apply_status(self, data: dict[str, Any]) -> None:
        if not data:
            return
        options = data.get("options") or []
        if options:
            self._band_options = list(options)
            self._band_label_to_code = {
                option["label"]: option["code"] for option in self._band_options
            }
            self._band_code_to_label = {
                option["code"]: option["label"] for option in self._band_options
            }
            self.band_combo.configure(
                values=[option["label"] for option in self._band_options]
            )

        ssids = data.get("ssids") or []
        self._value_labels["ssid"].configure(
            text=ssids[0].get("WifiSsid", "—") if ssids else "—"
        )

        net = data.get("net") or {}
        code = active_band_code(net)
        if code:
            self._current_band_code = code
            self._sync_band_combo(code)

        antenna_set = data.get("antenna_set")
        if antenna_set in ANTENNA_LABEL_BY_VALUE:
            self._current_antenna = int(antenna_set)
            self.antenna_var.set(ANTENNA_LABEL_BY_VALUE[int(antenna_set)])

        dns = data.get("dns") or {}
        provider = dns_provider_label(dns) if dns else "—"
        self._current_dns = provider
        self.dns_var.set(provider)

        signal = data.get("signal") or {}
        for gauge, key in zip(self.gauges, ("rsrp", "rssi", "sinr", "rsrq")):
            gauge.set_value(signal.get(key))
        self._apply_monitoring(data.get("monitoring"))
        self.band_hint.configure(text=_serving_text(signal))
        self.updated_label.configure(
            text=f"Updated: {data.get('updated') or _clock()}"
        )
        self._set_devices(data.get("devices") or {})
        self.needs_factory_setup = bool(data.get("needs_factory_setup"))
        if self.needs_factory_setup:
            self._set_status("SETUP", AMBER)
            self._set_activity(FACTORY_SETUP_MESSAGE)
        else:
            self._set_status("LIVE", GREEN)
            self._set_activity("Live monitoring active · signal and devices update every 2 s.")
        self._set_controls_enabled(True)
        self._set_header_buttons(not self.running and not self._closing)
        if self.needs_factory_setup:
            self.live_label.configure(text="SETUP")

    def _sync_band_combo(self, code: str | None) -> None:
        if code and code in self._band_code_to_label:
            self.band_var.set(self._band_code_to_label[code])
        elif code:
            option = next(
                (item for item in self._band_options if item["code"] == code), None
            )
            if option:
                self.band_var.set(option["label"])

    def _sync_controls(self) -> None:
        self._sync_band_combo(self._current_band_code)
        self.antenna_var.set(
            ANTENNA_LABEL_BY_VALUE.get(self._current_antenna, "—")
        )
        self.dns_var.set(self._current_dns or "—")

    # ------------------------------------------------------------------ polling
    def _start_polling(self) -> None:
        if self._polling or self._closing:
            return
        self._polling = True
        self._poll_inflight = False
        self.root.after(150, self._poll_worker_start)

    def _stop_polling(self) -> None:
        self._polling = False

    def _poll_worker_start(self) -> None:
        if not self._polling or self._closing or self.client is None:
            return
        if self.running or self.control_busy or self._poll_inflight:
            self.root.after(500, self._poll_worker_start)
            return
        self._poll_inflight = True
        client = self.client

        def worker() -> None:
            try:
                signal = client.get_signal()
                monitoring = client.get_monitoring_status()
                devices = client.get_connected_devices()
                self.queue.put(
                    {
                        "type": "live",
                        "signal": signal,
                        "monitoring": monitoring,
                        "devices": devices,
                        "updated": _clock(),
                    }
                )
            except Exception as exc:
                self.queue.put(
                    {
                        "type": "live_error",
                        "message": str(exc),
                        "code": getattr(exc, "code", None),
                    }
                )
            finally:
                self.queue.put({"type": "live_done"})

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------ actions
    def _refresh(self) -> None:
        if self._closing:
            return
        if self.running:
            return
        if self.client is None or not self.session_ready:
            self._auto_start()
            return
        self._queue_status_load()
        if not self._polling:
            self._start_polling()

    def _reboot(self) -> None:
        if self._closing or self.running or self.control_busy or self.refreshing:
            return
        if self.client is None or not self.session_ready:
            self._set_activity("Connect to the router before rebooting.")
            return
        if self.needs_factory_setup:
            self._factory_guard()
            return
        confirmed = messagebox.askyesno(
            "Reboot router",
            "Restart the router now?\n\n"
            "The connection will drop and the router will be offline for about a minute.",
            parent=self.root,
        )
        if not confirmed:
            return
        client = self.client
        self.control_busy = True
        self._set_controls_enabled(False)
        self._set_header_buttons(False)
        self._set_status("REBOOTING", AMBER)
        self._set_activity("Rebooting router...")

        def worker() -> None:
            try:
                result = client.reboot_router()
                message = "Router is rebooting. It will be back in about one minute."
                if isinstance(result, dict) and result.get("message"):
                    message = str(result["message"])
                self.queue.put({"type": "reboot_ok", "message": message})
            except Exception as exc:
                self.queue.put({"type": "reboot_error", "message": str(exc)})

        threading.Thread(target=worker, daemon=True).start()

    def _on_band_selected(self) -> None:
        if self.running or self.control_busy or self.client is None:
            return
        if self.needs_factory_setup:
            self._factory_guard()
            self._sync_controls()
            return
        label = self.band_var.get()
        code = self._band_label_to_code.get(label)
        if not code or code == self._current_band_code:
            return
        self._start_control(
            lambda: self.client.set_net_mode(code),  # type: ignore[union-attr]
            f"Applying LTE band: {label}…",
            f"LTE band set to {label}.",
        )

    def _on_antenna_selected(self) -> None:
        if self.running or self.control_busy or self.client is None:
            return
        if self.needs_factory_setup:
            self._factory_guard()
            self._sync_controls()
            return
        label = self.antenna_var.get()
        value = next(
            (item_value for item_label, item_value in ANTENNA_OPTIONS if item_label == label),
            None,
        )
        if value is None or value == self._current_antenna:
            return
        self._start_control(
            lambda: self.client.set_antenna_type(value),  # type: ignore[union-attr]
            f"Applying antenna mode: {label}…",
            f"Antenna set to {label}.",
        )

    def _on_dns_selected(self) -> None:
        if self.running or self.control_busy or self.client is None:
            return
        if self.needs_factory_setup:
            self._factory_guard()
            self._sync_controls()
            return
        label = self.dns_var.get()
        if label not in {item[0] for item in DNS_OPTIONS} or label == self._current_dns:
            return
        self._start_control(
            lambda: self.client.set_dns(label),  # type: ignore[union-attr]
            f"Applying DNS: {label}…",
            f"DNS set to {label}.",
        )

    def _start_control(
        self,
        action: Callable[[], Any],
        pending: str,
        success: str,
    ) -> None:
        self.control_busy = True
        self._set_controls_enabled(False)
        self._set_header_buttons(False)
        self._set_status("APPLYING", BLUE)
        self._set_activity(pending)

        def worker() -> None:
            try:
                action()
                self.queue.put({"type": "control_ok", "message": success})
            except Exception as exc:
                self.queue.put({"type": "control_error", "message": str(exc)})

        threading.Thread(target=worker, daemon=True).start()

    def _schedule_retry(self, seconds: int) -> None:
        self._cancel_retry()

        def retry() -> None:
            self._retry_after_id = None
            if not self._closing and not self.running:
                self._auto_start()

        self._retry_after_id = self.root.after(seconds * 1000, retry)

    def _cancel_retry(self) -> None:
        if self._retry_after_id is not None:
            try:
                self.root.after_cancel(self._retry_after_id)
            except Exception:
                pass
            self._retry_after_id = None

    # ------------------------------------------------------------------ spinners
    def _tick(self) -> None:
        if self.running and not self._closing:
            self.spinner_angle = (self.spinner_angle + 14) % 360
            for row in self.rows:
                if row.state == "running":
                    row.angle = self.spinner_angle
                    row.draw()
        if not self._closing:
            self.root.after(60, self._tick)

    # ------------------------------------------------------------------ close
    def _on_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._stop_polling()
        self._cancel_retry()
        self.cancel.set()
        if self.client is not None:
            try:
                timestamp = self.client.save_session()
                if timestamp is not None:
                    self._janitor_process = launch_session_janitor(
                        timestamp, self.client.session_cache_path
                    )
            except Exception:
                pass
            try:
                self.client.close()
            except Exception:
                pass
        self._remove_detached_children()
        try:
            self.root.destroy()
        except Exception:
            pass
        try:
            self.root.quit()
        except Exception:
            pass

    def _remove_detached_children(self) -> None:
        """Reap the detached janitor child process so nothing outlives the exit."""
        process = getattr(self, "_janitor_process", None)
        self._janitor_process = None
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except Exception:
                    process.kill()
                    try:
                        process.wait(timeout=5)
                    except Exception:
                        pass
        except Exception:
            pass


def _clock() -> str:
    return time.strftime("%H:%M:%S")
