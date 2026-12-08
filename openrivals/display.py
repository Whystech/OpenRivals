"""Next-launch borderless placement for the owned original-client process."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import time

from .prepare_runtime import RuntimeSetupError


GAME_CLASSES = ("ACEonline_R", "AirRivals_R", "AceEP43")
OVERLAPPED_WINDOW = 0x00CF0000
POPUP = 0x80000000


def _user32():
    api = ctypes.WinDLL("user32", use_last_error=True)
    api.GetSystemMetrics.argtypes = [ctypes.c_int]
    api.GetSystemMetrics.restype = ctypes.c_int
    api.SetThreadDpiAwarenessContext.argtypes = [wintypes.HANDLE]
    api.SetThreadDpiAwarenessContext.restype = wintypes.HANDLE
    api.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    api.GetWindowThreadProcessId.restype = wintypes.DWORD
    api.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    api.GetClassNameW.restype = ctypes.c_int
    api.IsWindowVisible.argtypes = [wintypes.HWND]
    api.IsWindowVisible.restype = wintypes.BOOL
    api.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    api.GetWindowRect.restype = wintypes.BOOL
    api.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    api.SetWindowPos.restype = wintypes.BOOL
    return api


@contextmanager
def _physical_pixels(api):
    previous = api.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    if not previous:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        if not api.SetThreadDpiAwarenessContext(previous):
            raise ctypes.WinError(ctypes.get_last_error())


def desktop_size():
    api = _user32()
    with _physical_pixels(api):
        size = (api.GetSystemMetrics(0), api.GetSystemMetrics(1))
    if min(size) <= 0:
        raise RuntimeSetupError("Windows did not report a valid primary-display resolution.")
    return size


def _set_borderless(api, window, size):
    get_style = getattr(api, "GetWindowLongPtrW", None) or api.GetWindowLongW
    set_style = getattr(api, "SetWindowLongPtrW", None) or api.SetWindowLongW
    get_style.argtypes = [wintypes.HWND, ctypes.c_int]
    get_style.restype = ctypes.c_ssize_t
    set_style.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    set_style.restype = ctypes.c_ssize_t
    ctypes.set_last_error(0)
    style = get_style(window, -16)
    if not style and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    ctypes.set_last_error(0)
    if not set_style(window, -16, (style & ~OVERLAPPED_WINDOW) | POPUP) and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    # Keep Z order and focus unchanged; refresh the non-client frame.
    if not api.SetWindowPos(window, None, 0, 0, *size, 0x0004 | 0x0010 | 0x0020):
        raise ctypes.WinError(ctypes.get_last_error())
    applied_style = get_style(window, -16)
    if applied_style & OVERLAPPED_WINDOW or not applied_style & POPUP:
        raise RuntimeSetupError("The original client did not accept a borderless window frame.")
    rectangle = wintypes.RECT()
    if not api.GetWindowRect(window, ctypes.byref(rectangle)):
        raise ctypes.WinError(ctypes.get_last_error())
    if (rectangle.left, rectangle.top, rectangle.right, rectangle.bottom) != (0, 0, *size):
        raise RuntimeSetupError("The original client did not accept borderless desktop placement.")


def apply_borderless(process, size, *, timeout=30):
    api = _user32()
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    api.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    api.EnumWindows.restype = wintypes.BOOL
    deadline = time.monotonic() + timeout
    with _physical_pixels(api):
        while process.poll() is None:
            matches = []

            @callback_type
            def visit(window, unused):
                pid = wintypes.DWORD()
                api.GetWindowThreadProcessId(window, ctypes.byref(pid))
                if pid.value == process.pid and api.IsWindowVisible(window):
                    name = ctypes.create_unicode_buffer(256)
                    api.GetClassNameW(window, name, len(name))
                    if name.value in GAME_CLASSES:
                        matches.append(window)
                return True

            if not api.EnumWindows(visit, 0):
                raise ctypes.WinError(ctypes.get_last_error())
            if len(matches) > 1:
                raise RuntimeSetupError("More than one owned ACE render window was found; borderless was not applied.")
            if matches:
                pid = wintypes.DWORD()
                api.GetWindowThreadProcessId(matches[0], ctypes.byref(pid))
                if pid.value != process.pid or process.poll() is not None:
                    raise RuntimeSetupError("The owned client window closed before borderless could be applied.")
                _set_borderless(api, matches[0], size)
                return
            if time.monotonic() >= deadline:
                raise RuntimeSetupError("Timed out waiting for the owned ACE render window. Borderless was not applied.")
            time.sleep(0.1)
    raise RuntimeSetupError("The original client exited before its borderless window was ready.")
