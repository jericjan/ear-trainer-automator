import ctypes
import math
import sys
import tkinter as tk
from ctypes import windll
from tkinter import ttk

import cv2
import numpy as np
import win32con
import win32gui
import win32ui
from PIL import Image, ImageTk

CANVAS_MAX_W = 960
CANVAS_MAX_H = 720
DOT_R = 6  # radius of each CoF dot on canvas

# Circle of Fifths labels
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
    """12 (x,y) positions, clock-wise from 12 o'clock."""
    pts = []
    for i in range(12):
        a = math.radians(i * 30 - 90)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


class CalibrationTool:
    """
    Multi-tab Tkinter calibration window.
    After mainloop exits, read .result  →  dict with all settings.
    """

    def __init__(self, bgr: np.ndarray):
        self.orig = bgr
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
        """Integer spinbox row; variable stored as self.<varname>_var."""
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
            text="Left-drag: move corner 1\nRight-drag: move corner 2",
            fg="#666",
            font=("Arial", 8),
        ).grid(row=4, column=0, columnspan=2, pady=6)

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
        """Push current state into spinbox variables (suppress re-entry)."""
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
            lbl = COF_LABELS[i]
            lx = cx + (r + dr + 10) * math.cos(math.radians(i * 30 - 90))
            ly = cy + (r + dr + 10) * math.sin(math.radians(i * 30 - 90))
            c.create_text(
                lx,
                ly,
                text=lbl,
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
        cx, clx = lambda v: self._clamp(v, 0, self.cw), lambda v: self._clamp(
            v, 0, self.ch
        )
        if tab == 0:
            self.cx = cx(self._ox + dx)
            self.cy = clx(self._oy + dy)
        elif tab == 1:
            self.dec_x = cx(self._ox + dx)
            self.dec_y = clx(self._oy + dy)
        elif tab == 2:
            self.inc_x = cx(self._ox + dx)
            self.inc_y = clx(self._oy + dy)
        elif tab == 3:
            self.rx1 = cx(self._ox + dx)
            self.ry1 = clx(self._oy + dy)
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


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    hwnd = find_scrcpy_hwnd()
    frame = capture_window(hwnd)
    print(f"Captured: {frame.shape[1]}x{frame.shape[0]} px")

    print("Opening calibration tool…")
    tool = CalibrationTool(frame)

    if tool.result is None:
        print("Cancelled.")
        return

    cfg = tool.result
    print("\nFinal configuration:")
    for k, v in cfg.items():
        print(f"  {k}: {v}")

    annotated = draw_overlay(frame, cfg)
    cv2.imshow("Overlay preview  –  press any key to close", annotated)
    cv2.waitKey(0)
    cv2.destroyAllWindows()

    cv2.imwrite("scrcpy_screenshot.png", annotated)
    print("\nSaved -> scrcpy_screenshot.png")

    print("\nCircle of Fifths click points:")
    cx, cy, r = cfg["circle_cx"], cfg["circle_cy"], cfg["circle_r"]
    for i, (dx, dy) in enumerate(cof_dots(cx, cy, r)):
        print(f"  {COF_LABELS[i]:>3}  →  ({int(dx)}, {int(dy)})")

    print(f"\ndecrease_octave  →  {cfg['dec_oct']}")
    print(f"increase_octave  →  {cfg['inc_oct']}")
    print(f"rectangle        →  {cfg['rect']}")


if __name__ == "__main__":
    main()
