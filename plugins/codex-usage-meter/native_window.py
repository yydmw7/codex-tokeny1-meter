"""Windows overlay styles and Win11 DWM Acrylic helpers.

No shell/taskbar entry and no focus activation on display or interaction.
"""
import ctypes
from ctypes import wintypes
import os

WS_EX_APPWINDOW = 0x00040000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

ACCENT_DISABLED = 0
ACCENT_ENABLE_BLURBEHIND = 3
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
WCA_ACCENT_POLICY = 19


class _AccentPolicy(ctypes.Structure):
    _fields_ = [
        ('AccentState', ctypes.c_int),
        ('AccentFlags', ctypes.c_int),
        ('GradientColor', ctypes.c_uint32),
        ('AnimationId', ctypes.c_int),
    ]


class _WindowCompositionAttributeData(ctypes.Structure):
    _fields_ = [
        ('Attribute', ctypes.c_int),
        ('Data', ctypes.c_void_p),
        ('SizeOfData', ctypes.c_size_t),
    ]


def foreground_window():
    if os.name != 'nt':
        return None
    api = ctypes.windll.user32
    api.GetForegroundWindow.restype = wintypes.HWND
    return api.GetForegroundWindow()


def restore_initial_focus(previous, overlay):
    # Older Tk builds activate even their first withdrawn wrapper. Restore only
    # focus stolen by this exact wrapper; never override a user's intervening switch.
    if not previous or not overlay or foreground_window() != overlay:
        return
    api = ctypes.windll.user32
    api.IsWindow.argtypes = [wintypes.HWND]
    api.SetForegroundWindow.argtypes = [wintypes.HWND]
    if api.IsWindow(previous):
        api.SetForegroundWindow(previous)


def overlay_style(style):
    return (style & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE


def configure_hwnd(handle):
    """Apply zero-focus, zero-taskbar overlay extended styles to any native HWND."""
    if os.name != 'nt' or not handle:
        return None
    api = ctypes.WinDLL('user32', use_last_error=True)
    api.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    api.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    api.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    api.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    api.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    hwnd = int(handle)
    old = api.GetWindowLongPtrW(hwnd, -20)
    new = overlay_style(old)
    if old != new:
        ctypes.set_last_error(0)
        if not api.SetWindowLongPtrW(hwnd, -20, new) and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
        # Apply cached styles without moving, sizing, reordering or activating.
        if not api.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0037):
            raise ctypes.WinError(ctypes.get_last_error())
    return hwnd


def configure_overlay(root):
    if os.name != 'nt':
        return None
    api = ctypes.WinDLL('user32', use_last_error=True)
    api.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    api.GetAncestor.restype = wintypes.HWND
    handle = api.GetAncestor(root.winfo_id(), 2)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return configure_hwnd(handle)


def show_hwnd_noactivate(handle):
    """Show any native HWND without stealing keyboard focus."""
    if os.name != 'nt' or not handle:
        return None
    hwnd = configure_hwnd(handle)
    api = ctypes.WinDLL('user32', use_last_error=True)
    api.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    # SW_SHOWNOACTIVATE = 4
    api.ShowWindow(hwnd, 4)
    return hwnd


def show_overlay(root):
    if os.name != 'nt':
        root.deiconify()
        return None
    handle = configure_overlay(root)
    return show_hwnd_noactivate(handle)


def apply_acrylic(handle, enabled, tint_abgr=0xB8121620, width=0, height=0, radius=0):
    """Apply or clear Windows 10/11 Acrylic frosted glass on a native HWND.

    Clips the Acrylic blur region to the exact rounded capsule/card geometry so
    blur never bleeds outside rounded corners. Gracefully no-ops if unavailable.
    """
    if os.name != 'nt' or not handle:
        return False
    try:
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
        set_wca = getattr(user32, 'SetWindowCompositionAttribute', None)
        if set_wca is None:
            return False
        set_wca.argtypes = [wintypes.HWND, ctypes.POINTER(_WindowCompositionAttributeData)]
        set_wca.restype = wintypes.BOOL
        hwnd = int(handle)
        policy = _AccentPolicy()
        if enabled:
            policy.AccentState = ACCENT_ENABLE_ACRYLICBLURBEHIND
            policy.AccentFlags = 2  # Draw gradient tint
            policy.GradientColor = int(tint_abgr) & 0xFFFFFFFF
        else:
            policy.AccentState = ACCENT_DISABLED
            policy.AccentFlags = 0
            policy.GradientColor = 0
        data = _WindowCompositionAttributeData()
        data.Attribute = WCA_ACCENT_POLICY
        data.Data = ctypes.addressof(policy)
        data.SizeOfData = ctypes.sizeof(policy)
        ok = bool(set_wca(hwnd, ctypes.byref(data)))

        # Keep region clipped when Acrylic is active, or reset when disabled.
        user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        if enabled and width > 0 and height > 0 and radius > 0:
            gdi32.CreateRoundRectRgn.argtypes = [
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int
            ]
            gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
            diam = max(2, int(round(radius * 2)))
            rgn = gdi32.CreateRoundRectRgn(0, 0, int(width) + 1, int(height) + 1, diam, diam)
            if rgn:
                # SetWindowRgn takes ownership of rgn on success.
                if not user32.SetWindowRgn(hwnd, rgn, True):
                    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
                    gdi32.DeleteObject(rgn)
        else:
            user32.SetWindowRgn(hwnd, None, True)
        return ok
    except OSError:
        return False
