"""Windows overlay styles. No shell entry and no activation on display/click."""
import os

WS_EX_APPWINDOW = 0x00040000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000


def foreground_window():
    if os.name!='nt':return None
    import ctypes
    from ctypes import wintypes
    api=ctypes.windll.user32
    api.GetForegroundWindow.restype=wintypes.HWND
    return api.GetForegroundWindow()


def restore_initial_focus(previous, overlay):
    # Older Tk builds activate even their first withdrawn wrapper. Restore only
    # focus stolen by this exact wrapper; never override a user's intervening switch.
    if not previous or not overlay or foreground_window()!=overlay:return
    import ctypes
    from ctypes import wintypes
    api=ctypes.windll.user32
    api.IsWindow.argtypes=[wintypes.HWND]
    api.SetForegroundWindow.argtypes=[wintypes.HWND]
    if api.IsWindow(previous):api.SetForegroundWindow(previous)


def overlay_style(style):
    return (style & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE


def configure_overlay(root):
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL('user32', use_last_error=True)
    api.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    api.GetAncestor.restype = wintypes.HWND
    api.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    api.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    api.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    api.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    api.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    handle = api.GetAncestor(root.winfo_id(), 2)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    old = api.GetWindowLongPtrW(handle, -20)
    new = overlay_style(old)
    if old != new:
        ctypes.set_last_error(0)
        if not api.SetWindowLongPtrW(handle, -20, new) and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
        # Apply cached styles without moving, sizing, reordering or activating.
        if not api.SetWindowPos(handle, None, 0, 0, 0, 0, 0x0037):
            raise ctypes.WinError(ctypes.get_last_error())
    return int(handle)


def show_overlay(root):
    if os.name != 'nt':
        root.deiconify()
        return None
    import ctypes
    from ctypes import wintypes
    handle=configure_overlay(root)
    api=ctypes.WinDLL('user32',use_last_error=True)
    api.ShowWindow.argtypes=[wintypes.HWND,ctypes.c_int]
    # Tk's deiconify explicitly activates its wrapper. WM_SHOWWINDOW from this
    # native call updates Tk's mapped state while SW_SHOWNOACTIVATE keeps focus.
    api.ShowWindow(handle,4)
    return handle
