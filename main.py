import ctypes
import math
import os
import random
import sys
import threading
import time
import tkinter as tk
from ctypes import windll
from tkinter import messagebox, ttk

import cv2
import numpy as np
import win32api
import win32con
import win32gui
import win32ui
from PIL import Image, ImageTk

SETUP_MODE = True

CANVAS_MAX_W = 960
CANVAS_MAX_H = 720
DOT_R = 6

COF_LABELS = ["1", "5", "2", "6", "3", "7", "4#", "2b", "6b", "3b", "7b", "4"]

DEF_CIRCLE_CX = 220
DEF_CIRCLE_CY = 638
DEF_CIRCLE_R = 171

DEF_DEC_OCT = (188, 895)
DEF_INC_OCT = (252, 895)

DEF_RECT_X1 = 204
DEF_RECT_Y1 = 881
DEF_RECT_X2 = 238
DEF_RECT_Y2 = 916

STATIC_DIR = "static"
OCTAVE_RANGE = (3, 4, 5)


def _enum_cb(results, hwnd, _):
    if not win32gui.IsWindowVisible(hwnd):
        return
    title = win32gui.GetWindowText(hwnd)
    cls = win32gui.GetClassName(hwnd)
    if cls in ("SDL_app", "SCRCPY"):
        results.insert(0, (hwnd, cls, title))
    elif "scrcpy" in title.lower() and cls != "ConsoleWindowClass":
        results.append((hwnd, cls, title))


def find_scrcpy_hwnd() -> int:
    candidates = []
    win32gui.EnumWindows(lambda h, _: _enum_cb(candidates, h, _), None)
    if not candidates:
        sys.exit("No scrcpy SDL window found.  Make sure scrcpy is running.")
    hwnd, cls, title = candidates[0]
    print(f"Found  HWND={hwnd}  class={cls!r}  title={title!r}")
    return hwnd


def capture_window(hwnd: int) -> np.ndarray:
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width = right - left
    height = bottom - top

    if width <= 0 or height <= 0:
        sys.exit("Window has zero size – is it minimised?")

    hwnd_dc = win32gui.GetWindowDC(hwnd)
    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
    save_dc = mfc_dc.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    bmp.CreateCompatibleBitmap(mfc_dc, width, height)
    save_dc.SelectObject(bmp)

    # 0x00000002 = PW_RENDERFULLCONTENT
    result = windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 0x00000002)

    if not result:
        save_dc.BitBlt((0, 0), (width, height), mfc_dc, (0, 0), win32con.SRCCOPY)

    info = bmp.GetInfo()
    bits = bmp.GetBitmapBits(True)
    img = np.frombuffer(bits, np.uint8).reshape(info["bmHeight"], info["bmWidth"], 4)

    win32gui.DeleteObject(bmp.GetHandle())
    save_dc.DeleteDC()
    mfc_dc.DeleteDC()
    win32gui.ReleaseDC(hwnd, hwnd_dc)
    return img[:, :, :3]


def cof_dots(cx, cy, r):
    pts = []
    for i in range(12):
        a = math.radians(i * 30 - 90)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def crop_rect(bgr: np.ndarray, rect: tuple) -> np.ndarray:
    x1, y1, x2, y2 = rect
    x1, x2 = sorted([x1, x2])
    y1, y2 = sorted([y1, y2])
    return bgr[y1:y2, x1:x2]


def save_octave_crop(bgr: np.ndarray, rect: tuple, octave: int) -> str:
    """Crop the rect region and save to static/<octave>.png. Returns path."""
    os.makedirs(STATIC_DIR, exist_ok=True)
    crop = crop_rect(bgr, rect)
    if crop.size == 0:
        raise ValueError("Crop region is empty – check rectangle coordinates.")
    path = os.path.join(STATIC_DIR, f"{octave}.png")
    cv2.imwrite(path, crop)
    return path


def detect_octave(bgr: np.ndarray, rect: tuple):
    """
    Crop `rect` from `bgr`, then compare against every saved static/<n>.png
    using normalised cross-correlation (TM_CCOEFF_NORMED).

    Returns (best_octave, best_score, {octave: score, ...})
    or None if no reference images exist.

    Both the live crop and each reference are resized to the same shape before
    comparison so a slightly-off rectangle never causes a size mismatch.
    """
    live = crop_rect(bgr, rect)
    if live.size == 0:
        raise ValueError("Live crop is empty – check rectangle coordinates.")

    live_gray = cv2.cvtColor(live, cv2.COLOR_BGR2GRAY)

    scores = {}
    for oct_val in OCTAVE_RANGE:
        path = os.path.join(STATIC_DIR, f"{oct_val}.png")
        if not os.path.exists(path):
            continue
        ref = cv2.imread(path)
        if ref is None:
            continue
        ref_gray = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY)

        if ref_gray.shape != live_gray.shape:
            ref_gray = cv2.resize(
                ref_gray,
                (live_gray.shape[1], live_gray.shape[0]),
                interpolation=cv2.INTER_AREA,
            )

        result = cv2.matchTemplate(live_gray, ref_gray, cv2.TM_CCOEFF_NORMED)
        scores[oct_val] = float(result[0, 0])

    if not scores:
        return None

    best = max(scores, key=scores.__getitem__)
    return best, scores[best], scores


def _window_origin(hwnd: int):
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    return l, t


def touch_point(hwnd: int, x: int, y: int, duration: float = 0.05):
    """
    Simulate a tap (mouse down → sleep → mouse up) at image-pixel (x, y)
    inside the scrcpy window.  duration=0 is an instant click.
    """
    wl, wt = _window_origin(hwnd)
    sx, sy = wl + x, wt + y

    ctypes.windll.user32.SetCursorPos(sx, sy)
    time.sleep(0.02)

    ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)
    if duration > 0:
        time.sleep(duration)
    ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(0.05)


def long_press(hwnd: int, x: int, y: int, duration: float = 0.5):
    touch_point(hwnd, x, y, duration=duration)


def _run_in_thread(fn):
    """Decorator: call fn in a daemon thread."""

    def wrapper(*args, **kwargs):
        t = threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True)
        t.start()

    return wrapper


@_run_in_thread
def test_decrease_octave(hwnd: int, cfg: dict, times: int = 1):
    for _ in range(times):
        x, y = cfg["dec_oct"]
        touch_point(hwnd, x, y, duration=0.1)
        time.sleep(0.15)
    print(f"[test] decreased octave {times}×")


@_run_in_thread
def test_increase_octave(hwnd: int, cfg: dict, times: int = 1):
    for _ in range(times):
        x, y = cfg["inc_oct"]
        touch_point(hwnd, x, y, duration=0.1)
        time.sleep(0.15)
    print(f"[test] increased octave {times}×")


@_run_in_thread
def test_notes_scan(
    hwnd: int, cfg: dict, press_duration: float = 0.5, gap: float = 0.3
):
    """Long-press each CoF dot in order (12 o'clock first) for press_duration."""
    cx = cfg["circle_cx"]
    cy = cfg["circle_cy"]
    r = cfg["circle_r"]
    pts = cof_dots(cx, cy, r)
    print("[test] starting note scan …")
    for i, (dx, dy) in enumerate(pts):
        label = COF_LABELS[i]
        print(f"  long-press {label:>3}  @ ({int(dx)}, {int(dy)})")
        long_press(hwnd, int(dx), int(dy), duration=press_duration)
        time.sleep(gap)
    print("[test] note scan complete")


class CalibrationTool:
    """
    Multi-tab Tkinter calibration window.
    Pass `hwnd` so the Rectangle tab can re-capture a live frame for snapshots.
    After mainloop exits, read .result → dict, or None if closed without confirm.
    """

    def __init__(self, bgr: np.ndarray, hwnd: int):
        self.orig = bgr
        self.hwnd = hwnd
        oh, ow = bgr.shape[:2]

        scale = min(CANVAS_MAX_W / ow, CANVAS_MAX_H / oh, 1.0)
        self.scale = scale
        self.cw = int(ow * scale)
        self.ch = int(oh * scale)

        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        self._pil = Image.fromarray(rgb).resize((self.cw, self.ch), Image.LANCZOS)
        self.result = None

        s = scale
        self.cx = int(DEF_CIRCLE_CX * s)
        self.cy = int(DEF_CIRCLE_CY * s)
        self.r = int(DEF_CIRCLE_R * s)

        self.dec_x = int(DEF_DEC_OCT[0] * s)
        self.dec_y = int(DEF_DEC_OCT[1] * s)
        self.inc_x = int(DEF_INC_OCT[0] * s)
        self.inc_y = int(DEF_INC_OCT[1] * s)

        self.rx1 = int(DEF_RECT_X1 * s)
        self.ry1 = int(DEF_RECT_Y1 * s)
        self.rx2 = int(DEF_RECT_X2 * s)
        self.ry2 = int(DEF_RECT_Y2 * s)

        self._build_ui()

    def _build_ui(self):
        root = tk.Tk()
        self.root = root
        root.title("Overlay Calibration")
        root.resizable(False, False)

        self.tk_img = ImageTk.PhotoImage(self._pil)

        self.canvas = tk.Canvas(
            root,
            width=self.cw,
            height=self.ch,
            cursor="crosshair",
            highlightthickness=0,
        )
        self.canvas.grid(row=0, column=0, padx=6, pady=6)
        self.canvas.create_image(0, 0, anchor="nw", image=self.tk_img)

        panel = tk.Frame(root)
        panel.grid(row=0, column=1, sticky="ns", padx=6, pady=6)

        nb = ttk.Notebook(panel)
        nb.pack(fill="both", expand=True)
        self.nb = nb

        self._tab_circle(nb)
        self._tab_point(nb, "decrease_octave", "dec")
        self._tab_point(nb, "increase_octave", "inc")
        self._tab_rect(nb)
        self._tab_tests(nb)

        nb.bind("<<NotebookTabChanged>>", lambda e: self._draw())

        ttk.Button(panel, text="✔  Confirm", command=self._confirm).pack(
            pady=8, fill="x"
        )

        self.lbl = tk.Label(
            panel,
            text="",
            fg="#555",
            wraplength=220,
            justify="left",
            font=("Courier", 8),
        )
        self.lbl.pack(pady=4)

        self.canvas.bind("<ButtonPress-1>", self._lmb_down)
        self.canvas.bind("<B1-Motion>", self._lmb_drag)
        self.canvas.bind("<ButtonPress-3>", self._rmb_down)
        self.canvas.bind("<B3-Motion>", self._rmb_drag)

        self._draw()
        root.mainloop()

    def _spin_row(self, parent, label, varname, lo, hi, row):
        tk.Label(parent, text=label, width=10, anchor="e").grid(
            row=row, column=0, padx=4, pady=2, sticky="e"
        )
        var = tk.IntVar(value=getattr(self, varname))
        setattr(self, varname + "_var", var)
        sb = ttk.Spinbox(
            parent, from_=lo, to=hi, textvariable=var, width=7, command=self._on_spin
        )
        sb.grid(row=row, column=1, padx=4, pady=2)
        var.trace_add("write", lambda *_: self._on_spin())

    def _tab_circle(self, nb):
        f = ttk.Frame(nb)
        nb.add(f, text="Circle of 5ths")
        self._spin_row(f, "Centre X", "cx", 0, self.cw, 0)
        self._spin_row(f, "Centre Y", "cy", 0, self.ch, 1)
        self._spin_row(f, "Radius", "r", 1, max(self.cw, self.ch) // 2, 2)
        tk.Label(
            f,
            text="Left-drag: move centre\nRight-drag: resize",
            fg="#666",
            font=("Arial", 8),
        ).grid(row=3, column=0, columnspan=2, pady=6)

    def _tab_point(self, nb, title, prefix):
        f = ttk.Frame(nb)
        nb.add(f, text=title.replace("_", " "))
        self._spin_row(f, "X", prefix + "_x", 0, self.cw, 0)
        self._spin_row(f, "Y", prefix + "_y", 0, self.ch, 1)
        tk.Label(f, text="Left-drag: move point", fg="#666", font=("Arial", 8)).grid(
            row=2, column=0, columnspan=2, pady=6
        )

    def _tab_rect(self, nb):
        f = ttk.Frame(nb)
        nb.add(f, text="Rectangle")
        self._spin_row(f, "X1", "rx1", 0, self.cw, 0)
        self._spin_row(f, "Y1", "ry1", 0, self.ch, 1)
        self._spin_row(f, "X2", "rx2", 0, self.cw, 2)
        self._spin_row(f, "Y2", "ry2", 0, self.ch, 3)
        tk.Label(
            f,
            text="Left-drag: corner 1  |  Right-drag: corner 2",
            fg="#666",
            font=("Arial", 8),
        ).grid(row=4, column=0, columnspan=2, pady=4)

        ttk.Separator(f, orient="horizontal").grid(
            row=5, column=0, columnspan=2, sticky="ew", pady=6
        )

        tk.Label(f, text="Capture octave reference:", font=("Arial", 9, "bold")).grid(
            row=6, column=0, columnspan=2, pady=2
        )

        btn_frame = tk.Frame(f)
        btn_frame.grid(row=7, column=0, columnspan=2, pady=4)
        self._oct_status_vars = {}
        for oct_val in OCTAVE_RANGE:
            var = tk.StringVar(value=self._octave_btn_label(oct_val))
            self._oct_status_vars[oct_val] = var
            ttk.Button(
                btn_frame,
                textvariable=var,
                command=lambda v=oct_val: self._capture_octave(v),
                width=18,
            ).pack(pady=2, fill="x")

        ttk.Separator(f, orient="horizontal").grid(
            row=8, column=0, columnspan=2, sticky="ew", pady=6
        )

        tk.Label(f, text="Detect current octave:", font=("Arial", 9, "bold")).grid(
            row=9, column=0, columnspan=2, pady=2
        )

        self._detect_result_var = tk.StringVar(value="")
        tk.Label(
            f,
            textvariable=self._detect_result_var,
            font=("Arial", 10, "bold"),
            fg="#00cc44",
        ).grid(row=10, column=0, columnspan=2, pady=2)

        ttk.Button(
            f, text="🔍  Detect octave", command=self._detect_octave, width=18
        ).grid(row=11, column=0, columnspan=2, pady=4)

    def _tab_tests(self, nb):
        f = ttk.Frame(nb)
        nb.add(f, text="Tests")

        row = 0
        tk.Label(f, text="Octave controls", font=("Arial", 9, "bold")).grid(
            row=row, column=0, columnspan=2, pady=(8, 2)
        )
        row += 1

        ttk.Button(
            f, text="▼  Decrease octave", command=self._test_dec_oct, width=20
        ).grid(row=row, column=0, columnspan=2, pady=2)
        row += 1

        ttk.Button(
            f, text="▲  Increase octave", command=self._test_inc_oct, width=20
        ).grid(row=row, column=0, columnspan=2, pady=2)
        row += 1

        ttk.Separator(f, orient="horizontal").grid(
            row=row, column=0, columnspan=2, sticky="ew", pady=8
        )
        row += 1

        tk.Label(f, text="Note scan", font=("Arial", 9, "bold")).grid(
            row=row, column=0, columnspan=2, pady=(0, 2)
        )
        row += 1

        tk.Label(f, text="Hold (s)", width=10, anchor="e").grid(
            row=row, column=0, padx=4, pady=2, sticky="e"
        )
        self._note_dur_var = tk.DoubleVar(value=0.5)
        ttk.Spinbox(
            f,
            from_=0.1,
            to=5.0,
            increment=0.1,
            textvariable=self._note_dur_var,
            format="%.1f",
            width=7,
        ).grid(row=row, column=1, padx=4, pady=2)
        row += 1

        tk.Label(f, text="Gap (s)", width=10, anchor="e").grid(
            row=row, column=0, padx=4, pady=2, sticky="e"
        )
        self._note_gap_var = tk.DoubleVar(value=0.3)
        ttk.Spinbox(
            f,
            from_=0.05,
            to=5.0,
            increment=0.05,
            textvariable=self._note_gap_var,
            format="%.2f",
            width=7,
        ).grid(row=row, column=1, padx=4, pady=2)
        row += 1

        ttk.Button(
            f, text="▶  Scan all 12 notes", command=self._test_note_scan, width=20
        ).grid(row=row, column=0, columnspan=2, pady=4)
        row += 1

        self._test_status_var = tk.StringVar(value="")
        tk.Label(
            f,
            textvariable=self._test_status_var,
            fg="#888",
            font=("Arial", 8),
            wraplength=200,
        ).grid(row=row, column=0, columnspan=2, pady=2)

    def _current_cfg(self) -> dict:
        """Return a cfg dict from the current canvas state (pre-confirm)."""
        s = self.scale
        return dict(
            circle_cx=int(self.cx / s),
            circle_cy=int(self.cy / s),
            circle_r=int(self.r / s),
            dec_oct=(int(self.dec_x / s), int(self.dec_y / s)),
            inc_oct=(int(self.inc_x / s), int(self.inc_y / s)),
            rect=(
                int(self.rx1 / s),
                int(self.ry1 / s),
                int(self.rx2 / s),
                int(self.ry2 / s),
            ),
        )

    def _test_dec_oct(self):
        self._test_status_var.set("Sending decrease octave tap…")
        self.root.after(100, lambda: self._test_status_var.set(""))
        test_decrease_octave(self.hwnd, self._current_cfg())

    def _test_inc_oct(self):
        self._test_status_var.set("Sending increase octave tap…")
        self.root.after(100, lambda: self._test_status_var.set(""))
        test_increase_octave(self.hwnd, self._current_cfg())

    def _test_note_scan(self):
        dur = self._note_dur_var.get()
        gap = self._note_gap_var.get()
        total = 12 * (dur + gap)
        self._test_status_var.set(f"Scanning 12 notes (~{total:.1f}s)…")
        self.root.after(
            int(total * 1000) + 500, lambda: self._test_status_var.set("Scan complete.")
        )
        test_notes_scan(self.hwnd, self._current_cfg(), press_duration=dur, gap=gap)

    def _octave_btn_label(self, oct_val: int) -> str:
        path = os.path.join(STATIC_DIR, f"{oct_val}.png")
        exists = "✔" if os.path.exists(path) else " "
        return f"[{exists}] Capture octave {oct_val}"

    def _capture_octave(self, oct_val: int):
        """Re-grab a fresh frame, crop the rect region, save to static/<n>.png."""
        try:
            fresh = capture_window(self.hwnd)
            rect = (
                int(self.rx1 / self.scale),
                int(self.ry1 / self.scale),
                int(self.rx2 / self.scale),
                int(self.ry2 / self.scale),
            )
            path = save_octave_crop(fresh, rect, oct_val)
            self._oct_status_vars[oct_val].set(self._octave_btn_label(oct_val))
            messagebox.showinfo(
                "Octave captured",
                f"Octave {oct_val} saved to:\n{os.path.abspath(path)}",
            )
        except Exception as exc:
            messagebox.showerror("Capture failed", str(exc))

    def _detect_octave(self):
        """
        Grab a fresh frame, crop the rect, compare against each static/<n>.png
        using cv2.matchTemplate (TM_CCOEFF_NORMED), report the best match.
        """
        try:
            fresh = capture_window(self.hwnd)
            rect = (
                int(self.rx1 / self.scale),
                int(self.ry1 / self.scale),
                int(self.rx2 / self.scale),
                int(self.ry2 / self.scale),
            )
            result = detect_octave(fresh, rect)
            if result is None:
                self._detect_result_var.set("No reference images found!")
            else:
                octave, score, all_scores = result
                lines = [f"Octave: {octave}  (score {score:.3f})"]
                for v, s in sorted(all_scores.items()):
                    marker = " ◀" if v == octave else ""
                    lines.append(f"  {v}: {s:.3f}{marker}")
                self._detect_result_var.set(f"Octave {octave}")

                print("\nOctave detection:")
                for ln in lines:
                    print(" ", ln)
        except Exception as exc:
            self._detect_result_var.set(f"Error: {exc}")
            messagebox.showerror("Detection failed", str(exc))

    def _on_spin(self):
        def _get(name):
            try:
                return int(getattr(self, name + "_var").get())
            except Exception:
                return getattr(self, name)

        self.cx = _get("cx")
        self.cy = _get("cy")
        self.r = max(1, _get("r"))
        self.dec_x = _get("dec_x")
        self.dec_y = _get("dec_y")
        self.inc_x = _get("inc_x")
        self.inc_y = _get("inc_y")
        self.rx1 = _get("rx1")
        self.ry1 = _get("ry1")
        self.rx2 = _get("rx2")
        self.ry2 = _get("ry2")
        self._draw()

    def _sync_vars(self):
        pairs = [
            ("cx", self.cx),
            ("cy", self.cy),
            ("r", self.r),
            ("dec_x", self.dec_x),
            ("dec_y", self.dec_y),
            ("inc_x", self.inc_x),
            ("inc_y", self.inc_y),
            ("rx1", self.rx1),
            ("ry1", self.ry1),
            ("rx2", self.rx2),
            ("ry2", self.ry2),
        ]
        for name, val in pairs:
            try:
                getattr(self, name + "_var").set(int(val))
            except Exception:
                pass

    def _draw(self):
        c = self.canvas
        c.delete("overlay")
        tab = self.nb.index(self.nb.select())

        cx, cy, r = self.cx, self.cy, self.r
        active_circle = tab == 0
        ring_color = "#00ff00" if active_circle else "#009900"
        dot_color = "#ff4444" if active_circle else "#994444"

        c.create_oval(
            cx - r, cy - r, cx + r, cy + r, outline=ring_color, width=2, tags="overlay"
        )
        c.create_line(cx - 8, cy, cx + 8, cy, fill=ring_color, tags="overlay")
        c.create_line(cx, cy - 8, cx, cy + 8, fill=ring_color, tags="overlay")

        for i, (dx, dy) in enumerate(cof_dots(cx, cy, r)):
            dr = DOT_R
            c.create_oval(
                dx - dr,
                dy - dr,
                dx + dr,
                dy + dr,
                fill=dot_color,
                outline="#ffffff",
                width=1,
                tags="overlay",
            )
            lx = cx + (r + dr + 10) * math.cos(math.radians(i * 30 - 90))
            ly = cy + (r + dr + 10) * math.sin(math.radians(i * 30 - 90))
            c.create_text(
                lx,
                ly,
                text=COF_LABELS[i],
                fill="#ffff00",
                font=("Arial", 8, "bold"),
                tags="overlay",
            )

        active_dec = tab == 1
        self._draw_point(
            c, self.dec_x, self.dec_y, "Dec Oct", "#ff8800" if active_dec else "#885500"
        )

        active_inc = tab == 2
        self._draw_point(
            c, self.inc_x, self.inc_y, "Inc Oct", "#00aaff" if active_inc else "#005588"
        )

        active_rect = tab == 3
        rect_color = "#cc44ff" if active_rect else "#662288"
        c.create_rectangle(
            self.rx1,
            self.ry1,
            self.rx2,
            self.ry2,
            outline=rect_color,
            width=2,
            tags="overlay",
        )
        if active_rect:
            for px, py in [(self.rx1, self.ry1), (self.rx2, self.ry2)]:
                c.create_oval(
                    px - 5,
                    py - 5,
                    px + 5,
                    py + 5,
                    fill=rect_color,
                    outline="white",
                    width=1,
                    tags="overlay",
                )

        s = self.scale
        info = (
            f"Circle  ctr=({int(cx/s)},{int(cy/s)})  r={int(r/s)}\n"
            f"Dec Oct ({int(self.dec_x/s)},{int(self.dec_y/s)})\n"
            f"Inc Oct ({int(self.inc_x/s)},{int(self.inc_y/s)})\n"
            f"Rect    ({int(self.rx1/s)},{int(self.ry1/s)})"
            f" → ({int(self.rx2/s)},{int(self.ry2/s)})"
        )
        self.lbl.config(text=info)

    def _draw_point(self, c, x, y, label, color):
        r = 8
        c.create_oval(
            x - r,
            y - r,
            x + r,
            y + r,
            fill=color,
            outline="#ffffff",
            width=2,
            tags="overlay",
        )
        c.create_text(
            x,
            y - r - 8,
            text=label,
            fill=color,
            font=("Arial", 8, "bold"),
            tags="overlay",
        )

    def _active_tab(self):
        return self.nb.index(self.nb.select())

    def _clamp(self, v, lo, hi):
        return max(lo, min(hi, v))

    def _lmb_down(self, e):
        self._mx0, self._my0 = e.x, e.y
        tab = self._active_tab()
        if tab == 0:
            self._ox, self._oy = self.cx, self.cy
        elif tab == 1:
            self._ox, self._oy = self.dec_x, self.dec_y
        elif tab == 2:
            self._ox, self._oy = self.inc_x, self.inc_y
        elif tab == 3:
            self._ox, self._oy = self.rx1, self.ry1

    def _lmb_drag(self, e):
        dx, dy = e.x - self._mx0, e.y - self._my0
        tab = self._active_tab()
        cx = lambda v: self._clamp(v, 0, self.cw)  # noqa: E731
        cy = lambda v: self._clamp(v, 0, self.ch)  # noqa: E731
        if tab == 0:
            self.cx = cx(self._ox + dx)
            self.cy = cy(self._oy + dy)
        elif tab == 1:
            self.dec_x = cx(self._ox + dx)
            self.dec_y = cy(self._oy + dy)
        elif tab == 2:
            self.inc_x = cx(self._ox + dx)
            self.inc_y = cy(self._oy + dy)
        elif tab == 3:
            self.rx1 = cx(self._ox + dx)
            self.ry1 = cy(self._oy + dy)
        self._sync_vars()
        self._draw()

    def _rmb_down(self, e):
        self._mx0, self._my0 = e.x, e.y
        tab = self._active_tab()
        if tab == 0:
            self._or = self.r
        elif tab == 3:
            self._ox, self._oy = self.rx2, self.ry2

    def _rmb_drag(self, e):
        dx, dy = e.x - self._mx0, e.y - self._my0
        tab = self._active_tab()
        if tab == 0:
            self.r = max(1, self._or + dx)
        elif tab == 3:
            self.rx2 = self._clamp(self._ox + dx, 0, self.cw)
            self.ry2 = self._clamp(self._oy + dy, 0, self.ch)
        self._sync_vars()
        self._draw()

    def _confirm(self):
        s = self.scale
        self.result = dict(
            circle_cx=int(self.cx / s),
            circle_cy=int(self.cy / s),
            circle_r=int(self.r / s),
            dec_oct=(int(self.dec_x / s), int(self.dec_y / s)),
            inc_oct=(int(self.inc_x / s), int(self.inc_y / s)),
            rect=(
                int(self.rx1 / s),
                int(self.ry1 / s),
                int(self.rx2 / s),
                int(self.ry2 / s),
            ),
        )
        self.root.destroy()


def draw_overlay(bgr, cfg):
    out = bgr.copy()
    cx = cfg["circle_cx"]
    cy = cfg["circle_cy"]
    r = cfg["circle_r"]

    cv2.circle(out, (cx, cy), r, (0, 255, 0), 2, cv2.LINE_AA)

    for i, (dx, dy) in enumerate(cof_dots(cx, cy, r)):
        ix, iy = int(dx), int(dy)
        cv2.circle(out, (ix, iy), DOT_R, (0, 0, 255), -1, cv2.LINE_AA)
        cv2.circle(out, (ix, iy), DOT_R, (255, 255, 255), 1, cv2.LINE_AA)
        lx = int(cx + (r + DOT_R + 12) * math.cos(math.radians(i * 30 - 90)))
        ly = int(cy + (r + DOT_R + 12) * math.sin(math.radians(i * 30 - 90)))
        cv2.putText(
            out,
            COF_LABELS[i],
            (lx - 8, ly + 4),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            (0, 255, 255),
            1,
            cv2.LINE_AA,
        )

    dx, dy = cfg["dec_oct"]
    cv2.circle(out, (dx, dy), 10, (0, 140, 255), -1, cv2.LINE_AA)
    cv2.circle(out, (dx, dy), 10, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.putText(
        out,
        "dec_oct",
        (dx - 28, dy - 14),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.4,
        (0, 180, 255),
        1,
        cv2.LINE_AA,
    )

    ix, iy = cfg["inc_oct"]
    cv2.circle(out, (ix, iy), 10, (255, 140, 0), -1, cv2.LINE_AA)
    cv2.circle(out, (ix, iy), 10, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.putText(
        out,
        "inc_oct",
        (ix - 28, iy - 14),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.4,
        (255, 180, 0),
        1,
        cv2.LINE_AA,
    )

    x1, y1, x2, y2 = cfg["rect"]
    cv2.rectangle(out, (x1, y1), (x2, y2), (200, 80, 255), 2, cv2.LINE_AA)

    return out


def set_octave(hwnd: int, cfg: dict, target_oct: int):
    """Detect current octave and press inc/dec until it matches target_oct."""
    try:
        fresh = capture_window(hwnd)
        result = detect_octave(fresh, cfg["rect"])
        if result is None:
            print("[set_octave] No reference images found. Cannot switch octave.")
            return
        curr_oct, _, _ = result
        if curr_oct == target_oct:
            return

        diff = target_oct - curr_oct
        print(f"[set_octave] Switching: {curr_oct} -> {target_oct}")
        btn_coords = cfg["inc_oct"] if diff > 0 else cfg["dec_oct"]
        for _ in range(abs(diff)):
            touch_point(hwnd, btn_coords[0], btn_coords[1], duration=0.1)
            time.sleep(0.3)
    except Exception as e:
        print(f"[set_octave] Error: {e}")


class NoteTesterGUI:
    def __init__(self, hwnd, cfg):
        self.hwnd = hwnd
        self.cfg = cfg
        self.root = tk.Tk()
        self.root.title("Note Tester Selection")
        self.root.geometry("320x450")

        tk.Label(
            self.root, text="Select Notes to Test", font=("Arial", 12, "bold")
        ).pack(pady=10)

        self.vars = {}
        frame = tk.Frame(self.root)
        frame.pack(pady=5)

        for i, label in enumerate(COF_LABELS):
            v = tk.BooleanVar(value=True)
            self.vars[label] = v
            cb = tk.Checkbutton(frame, text=label, variable=v, width=6, anchor="w")
            cb.grid(row=i // 3, column=i % 3, padx=5, pady=2)

        self.go_btn = ttk.Button(self.root, text="GO", command=self._on_go)
        self.go_btn.pack(pady=20)

        tk.Label(
            self.root, text="Z: Correct  |  X: Incorrect  |  Q: Quit", fg="blue"
        ).pack()
        self.root.mainloop()

    def _on_go(self):
        selected = [lbl for lbl, v in self.vars.items() if v.get()]
        if not selected:
            messagebox.showwarning(
                "Selection Error", "Please select at least one note."
            )
            return

        self.go_btn.config(state="disabled")
        threading.Thread(target=self._test_loop, args=(selected,), daemon=True).start()

    def _test_loop(self, notes):
        print("\n[Note Tester] Started. Focus on scrcpy. Z=Correct, X=Wrong, Q=Quit.")
        pts = cof_dots(
            self.cfg["circle_cx"], self.cfg["circle_cy"], self.cfg["circle_r"]
        )
        note_map = {lbl: pts[i] for i, lbl in enumerate(COF_LABELS)}

        correct_count = 0
        total_count = 0

        def poll_input():
            """DRY helper to check for Z, X, or Q and update counts."""
            nonlocal correct_count, total_count
            for key_char in ("Z", "X", "Q"):
                if win32api.GetAsyncKeyState(ord(key_char)) & 0x8000:
                    while win32api.GetAsyncKeyState(ord(key_char)) & 0x8000:
                        time.sleep(0.01)  # Wait for release
                    if key_char == "Z":
                        correct_count += 1
                        total_count += 1
                    elif key_char == "X":
                        total_count += 1
                    return key_char
            return None

        while True:
            target_oct = random.choice(OCTAVE_RANGE)
            target_note = random.choice(notes)
            nx, ny = note_map[target_note]

            print(f" >> Testing: {target_note} (Octave {target_oct})")
            set_octave(self.hwnd, self.cfg, target_oct)

            quit_loop = False
            while True:
                key = poll_input()
                if key == "Q":
                    quit_loop = True
                    break
                if key in ("Z", "X"):
                    break

                # Pulse: 0.5s ON
                touch_point(self.hwnd, int(nx), int(ny), duration=0.5)

                # Pulse Gap: 0.5s OFF (poll for input during the gap)
                advance_note = False
                for _ in range(10):
                    time.sleep(0.05)
                    key = poll_input()
                    if key == "Q":
                        quit_loop = True
                        advance_note = True
                        break
                    if key in ("Z", "X"):
                        advance_note = True
                        break

                if advance_note:
                    break

            if quit_loop:
                score_summary = f"Final Score: {correct_count} / {total_count}"
                print(f"[Note Tester] Stopped. {score_summary}")
                self.root.after(
                    0, lambda: messagebox.showinfo("Test Results", score_summary)
                )
                self.root.after(0, lambda: self.go_btn.config(state="normal"))
                break


SAVED_CFG = dict(
    circle_cx=DEF_CIRCLE_CX,
    circle_cy=DEF_CIRCLE_CY,
    circle_r=DEF_CIRCLE_R,
    dec_oct=DEF_DEC_OCT,
    inc_oct=DEF_INC_OCT,
    rect=(DEF_RECT_X1, DEF_RECT_Y1, DEF_RECT_X2, DEF_RECT_Y2),
)


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    hwnd = find_scrcpy_hwnd()
    frame = capture_window(hwnd)
    print(f"Captured: {frame.shape[1]}x{frame.shape[0]} px")

    if SETUP_MODE:
        print("SETUP_MODE=True  →  opening calibration tool…")
        tool = CalibrationTool(frame, hwnd)
        if tool.result is None:
            print("Cancelled.")
            return
        cfg = tool.result
        print("\nConfirmed configuration:")
        for k, v in cfg.items():
            print(f"  {k}: {v}")
        print(
            "\nTip: copy the values above into SAVED_CFG and set SETUP_MODE = False"
            " to skip this dialog next time."
        )
    else:
        print("SETUP_MODE=False  →  using SAVED_CFG, skipping calibration.")
        cfg = SAVED_CFG

    annotated = draw_overlay(frame, cfg)
    cv2.imshow("Overlay preview  –  press any key to close", annotated)
    cv2.waitKey(0)
    cv2.destroyAllWindows()

    print("\nCircle of Fifths click points:")
    cx, cy, r = cfg["circle_cx"], cfg["circle_cy"], cfg["circle_r"]
    for i, (dx, dy) in enumerate(cof_dots(cx, cy, r)):
        print(f"  {COF_LABELS[i]:>3}  →  ({int(dx)}, {int(dy)})")
    print(f"\ndecrease_octave  →  {cfg['dec_oct']}")
    print(f"increase_octave  →  {cfg['inc_oct']}")
    print(f"rectangle        →  {cfg['rect']}")

    NoteTesterGUI(hwnd, cfg)


if __name__ == "__main__":
    main()
