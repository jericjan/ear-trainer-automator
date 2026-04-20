import ctypes
import sys
from ctypes import windll

import cv2
import numpy as np
import win32con
import win32gui
import win32ui


def find_scrcpy_hwnd() -> int:
    candidates = []

    def callback(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd)
        cls = win32gui.GetClassName(hwnd)

        if cls in ("SDL_app", "SCRCPY"):
            candidates.insert(0, (hwnd, cls, title))
            return

        if "scrcpy" in title.lower() and cls != "ConsoleWindowClass":
            candidates.append((hwnd, cls, title))

    win32gui.EnumWindows(callback, None)

    if not candidates:
        sys.exit(
            "\nNo scrcpy SDL window found.\n"
            "Make sure scrcpy.exe is running and its window is not minimised."
        )

    hwnd, cls, title = candidates[0]
    print(f"Found window  HWND={hwnd}  class={cls!r}  title={title!r}")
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

    bmp_info = bmp.GetInfo()
    bmp_bits = bmp.GetBitmapBits(True)
    img = np.frombuffer(bmp_bits, dtype=np.uint8)
    img = img.reshape((bmp_info["bmHeight"], bmp_info["bmWidth"], 4))

    win32gui.DeleteObject(bmp.GetHandle())
    save_dc.DeleteDC()
    mfc_dc.DeleteDC()
    win32gui.ReleaseDC(hwnd, hwnd_dc)

    return img[:, :, :3]


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    hwnd = find_scrcpy_hwnd()
    frame = capture_window(hwnd)

    print(f"Captured: {frame.shape[1]}x{frame.shape[0]} px")

    cv2.imshow("scrcpy screenshot  -  press any key to close", frame)
    cv2.waitKey(0)
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
