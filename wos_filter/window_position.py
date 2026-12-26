"""Place application windows inside the work area of their owner."""
import ctypes
from ctypes import wintypes
import sys
import tkinter as tk


def centered_rect(owner, area, size):
    left, top, right, bottom = area
    width = min(size[0], right - left)
    height = min(size[1], bottom - top)
    x = max(left, min((owner[0] + owner[2] - width) // 2, right - width))
    y = max(top, min((owner[1] + owner[3] - height) // 2, bottom - height))
    return x, y, width, height


def frame_handle(widget):
    if sys.platform != "win32":
        return 0
    api = ctypes.windll.user32
    api.GetAncestor.restype = wintypes.HWND
    return api.GetAncestor(wintypes.HWND(widget.winfo_toplevel().winfo_id()), 2) or 0


def center_native(child, owner):
    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    api = ctypes.windll.user32
    child, owner = wintypes.HWND(child), wintypes.HWND(owner)
    if not api.IsWindowVisible(owner) or api.IsIconic(owner):
        return False
    parent_rect, window_rect = wintypes.RECT(), wintypes.RECT()
    if not (api.GetWindowRect(owner, ctypes.byref(parent_rect)) and
            api.GetWindowRect(child, ctypes.byref(window_rect))):
        return False
    api.MonitorFromWindow.restype = wintypes.HANDLE
    monitor = api.MonitorFromWindow(owner, 2)  # MONITOR_DEFAULTTONEAREST
    info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
    if not monitor or not api.GetMonitorInfoW(wintypes.HANDLE(monitor), ctypes.byref(info)):
        return False
    def edges(rect):
        return rect.left, rect.top, rect.right, rect.bottom
    size = window_rect.right - window_rect.left, window_rect.bottom - window_rect.top
    x, y, width, height = centered_rect(edges(parent_rect), edges(info.work), size)
    return bool(api.SetWindowPos(child, None, x, y, width, height, 0x0014))  # NOZORDER | NOACTIVATE


def install(root):
    def on_map(event):
        window = event.widget
        if not isinstance(window, tk.Toplevel) or not getattr(window, "_center_on_map", True) or window.overrideredirect():
            return
        owner = window.master.winfo_toplevel()
        if not owner.winfo_ismapped():
            return
        window._center_on_map = False
        if sys.platform == "win32" and center_native(frame_handle(window), frame_handle(owner)):
            return
        ox, oy = owner.winfo_rootx(), owner.winfo_rooty()
        vx, vy = owner.winfo_vrootx(), owner.winfo_vrooty()
        x, y, width, height = centered_rect(
            (ox, oy, ox + owner.winfo_width(), oy + owner.winfo_height()),
            (vx, vy, vx + owner.winfo_vrootwidth(), vy + owner.winfo_vrootheight()),
            (window.winfo_width(), window.winfo_height()))
        window.geometry(f"{width}x{height}+{x}+{y}")
    root.bind_class("Toplevel", "<Map>", on_map, add="+")
