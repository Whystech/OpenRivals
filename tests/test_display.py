from contextlib import nullcontext
import ctypes
from ctypes import wintypes
import sys
import unittest
from unittest.mock import Mock, patch

from openrivals import display
from openrivals.prepare_runtime import RuntimeSetupError


@unittest.skipUnless(sys.platform == "win32", "Native Windows window-management checks")
class DisplayTests(unittest.TestCase):
    def test_only_the_owned_visible_game_render_window_can_be_changed(self):
        api = Mock()
        process = Mock(pid=73)
        process.poll.return_value = None
        api.IsWindowVisible.return_value = True

        def owner(window, pid):
            pid._obj.value = 73 if window == 222 else 99
            return 1

        def class_name(window, name, length):
            name.value = "ACEonline_R"
            return len(name.value)

        def enumerate_windows(callback, unused):
            callback(111, 0)
            callback(222, 0)
            return True

        api.GetWindowThreadProcessId.side_effect = owner
        api.GetClassNameW.side_effect = class_name
        api.EnumWindows.side_effect = enumerate_windows
        with patch.object(display, "_user32", return_value=api), \
                patch.object(display, "_physical_pixels", return_value=nullcontext()), \
                patch.object(display, "_set_borderless") as configure:
            display.apply_borderless(process, (2560, 1440))
        configure.assert_called_once_with(api, 222, (2560, 1440))
        api.GetClassNameW.assert_called_once()

    def test_missing_window_and_exited_client_are_explicit_failures_without_window_changes(self):
        process = Mock(pid=73)
        process.poll.return_value = None
        api = Mock()
        api.EnumWindows.return_value = True
        with patch.object(display, "_user32", return_value=api), \
                patch.object(display, "_physical_pixels", side_effect=lambda api: nullcontext()), \
                patch.object(display, "_set_borderless") as configure, \
                patch.object(display.time, "monotonic", side_effect=[0, 31, 32]):
            with self.assertRaisesRegex(RuntimeSetupError, "Timed out"):
                display.apply_borderless(process, (1920, 1080))
            process.poll.return_value = 0
            with self.assertRaisesRegex(RuntimeSetupError, "exited"):
                display.apply_borderless(process, (1920, 1080))
        configure.assert_not_called()

    def test_native_borderless_frame_and_desktop_bounds_without_showing_a_window(self):
        api = display._user32()
        api.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        api.CreateWindowExW.restype = wintypes.HWND
        api.DestroyWindow.argtypes = [wintypes.HWND]
        api.DestroyWindow.restype = wintypes.BOOL
        size = display.desktop_size()
        with display._physical_pixels(api):
            window = api.CreateWindowExW(
                0, "Static", "OpenRivals hidden display test", display.OVERLAPPED_WINDOW,
                0, 0, 320, 200, None, None, None, None,
            )
            self.assertTrue(window)
            try:
                self.assertFalse(api.IsWindowVisible(window))
                display._set_borderless(api, window, size)
                rectangle = wintypes.RECT()
                self.assertTrue(api.GetWindowRect(window, ctypes.byref(rectangle)))
                self.assertEqual((rectangle.left, rectangle.top, rectangle.right, rectangle.bottom), (0, 0, *size))
                get_style = getattr(api, "GetWindowLongPtrW", None) or api.GetWindowLongW
                self.assertFalse(get_style(window, -16) & display.OVERLAPPED_WINDOW)
                self.assertTrue(get_style(window, -16) & display.POPUP)
                self.assertFalse(api.IsWindowVisible(window))
            finally:
                self.assertTrue(api.DestroyWindow(window))
