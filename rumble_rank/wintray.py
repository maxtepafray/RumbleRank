#!/usr/bin/env python3
"""The system tray icon on Windows, through Shell_NotifyIcon.

Nothing here is shared with the Linux tray but the icon it draws. On KDE the
tray is a D-Bus service the panel queries; on Windows it is a *window* — the
shell delivers mouse events to a window procedure, and a program with no
windows cannot have a tray icon at all. So this creates one that is never
shown, and runs a message loop on its own thread to service it.

Three details that are easy to get wrong and fatal when you do:

- The window procedure is handed to Windows as a raw function pointer. If the
  ctypes callback object is garbage collected the shell calls into freed memory
  and the process dies, so it is kept alive deliberately.
- `TrackPopupMenu` needs the owning window brought to the foreground first, or
  the menu will not dismiss when you click away from it — the single most
  reported tray bug in existence.
- The window and its message loop must live on the same thread. Creating a
  window on one thread and pumping messages on another silently delivers
  nothing.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import webbrowser
from ctypes import wintypes

from .tray import (
    ID_OPEN, ID_QUIT, ID_RECORDINGS, ID_STATUS,
    argb_to_bgra, draw_icon, status_line,
)

#: Our own message, delivered by the shell when the icon is clicked.
WM_TRAYICON = 0x0400 + 1  # WM_APP + 1
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_CLOSE = 0x0010
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_TASKBAR_RESTART = None  # registered at runtime; the shell can be restarted

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x01, 0x02, 0x04
NIF_INFO = 0x10
CS_HREDRAW, CS_VREDRAW = 0x0002, 0x0001
IDI_APPLICATION = 32512
MF_STRING, MF_SEPARATOR, MF_GRAYED = 0x0000, 0x0800, 0x0001
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x0002, 0x0100
IMAGE_ICON = 1
LR_DEFAULTCOLOR = 0

#: The tooltip field is a fixed 128 wide characters including the terminator.
TIP_LIMIT = 127


LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSEX(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class NOTIFYICONDATA(ctypes.Structure):
    """Laid out exactly as the shell expects; cbSize is how it knows the version."""

    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hWnd", wintypes.HWND), ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD), ("pt", POINT),
    ]


_BOUND = None


def _dlls():
    """The libraries, with every signature declared.

    Declaring argtypes is not tidiness. ctypes defaults an undeclared argument
    to a C int, and a handle on 64-bit Windows does not fit in one — so the
    first call with a real HINSTANCE raises "int too long to convert", and the
    tray never appears. Everything that takes or returns a handle is spelt out.
    """
    global _BOUND
    if _BOUND is not None:
        return _BOUND
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEX)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                    wintypes.WPARAM, wintypes.LPARAM]
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND,
                                   wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT

    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT,
                                   ctypes.c_void_p, wintypes.LPCWSTR]
    user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                      ctypes.c_void_p]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
    user32.CreateIconIndirect.restype = wintypes.HICON
    user32.DestroyIcon.argtypes = [wintypes.HICON]

    gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(BITMAPINFO),
                                       wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                       wintypes.HANDLE, wintypes.DWORD]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.UINT,
                                   wintypes.UINT, ctypes.c_void_p]
    gdi32.CreateBitmap.restype = wintypes.HBITMAP
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]

    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD,
                                          ctypes.POINTER(NOTIFYICONDATA)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    _BOUND = (user32, gdi32, shell32, kernel32)
    return _BOUND


def make_icon(size: int, recording: bool):
    """An HICON drawn from our own pixels, or None if Windows would not make one."""
    user32, gdi32, _shell32, _kernel32 = _dlls()

    header = BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    header.biWidth = size
    # Negative, so the rows are read top-down in the order we drew them.
    header.biHeight = -size
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = 0  # BI_RGB
    info = BITMAPINFO()
    info.bmiHeader = header

    bits = ctypes.c_void_p()
    colour = gdi32.CreateDIBSection(None, ctypes.byref(info), 0,
                                    ctypes.byref(bits), None, 0)
    if not colour or not bits:
        return None
    payload = argb_to_bgra(draw_icon(size, recording))
    ctypes.memmove(bits, payload, len(payload))

    # A 32-bit icon still needs a mask bitmap, even though the alpha channel is
    # what actually decides transparency. An empty one is correct.
    mask = gdi32.CreateBitmap(size, size, 1, 1, None)
    try:
        details = ICONINFO()
        details.fIcon = True
        details.hbmMask = mask
        details.hbmColor = colour
        return user32.CreateIconIndirect(ctypes.byref(details)) or None
    finally:
        gdi32.DeleteObject(mask)
        gdi32.DeleteObject(colour)


#: Where Windows 11 remembers which tray icons are allowed on the taskbar.
NOTIFY_SETTINGS = r"Control Panel\NotifyIconSettings"


def promote_icon(executable: str | None = None) -> bool:
    """Ask to sit on the taskbar rather than in the overflow behind the chevron.

    Windows 11 hides every tray icon it has not seen before, which means a
    background app's first run looks exactly like a background app that failed
    to start. This sets the flag that says otherwise.

    The subkey is named by an undocumented hash of the executable path, so
    rather than trying to reproduce it, this finds the entry Windows itself
    created when the icon was first added and matches it by the path recorded
    inside. Nothing is created here: no icon shown, nothing to promote, and
    this does nothing at all.

    One honest limitation: when Rumble Rank runs from a plain Python, the path
    recorded is pythonw.exe, which another Python tray program would share. It
    matches the first such entry, which is ours in every case that matters and
    is at worst a promotion someone else wanted anyway.
    """
    import winreg

    wanted = (executable or sys.executable).lower()
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, NOTIFY_SETTINGS, 0,
                              winreg.KEY_READ)
    except OSError:
        return False
    with root:
        index = 0
        while True:
            try:
                name = winreg.EnumKey(root, index)
            except OSError:
                return False
            index += 1
            try:
                with winreg.OpenKey(root, name, 0,
                                    winreg.KEY_READ | winreg.KEY_WRITE) as entry:
                    path, _ = winreg.QueryValueEx(entry, "ExecutablePath")
                    if str(path).lower() != wanted:
                        continue
                    promoted, _ = _read_dword(entry, "IsPromoted")
                    if promoted == 1:
                        return True  # already allowed; leave it alone
                    winreg.SetValueEx(entry, "IsPromoted", 0, winreg.REG_DWORD, 1)
                    return True
            except OSError:
                continue


def _read_dword(key, name):
    import winreg

    try:
        return winreg.QueryValueEx(key, name)
    except OSError:
        return (None, None)


class WinTray:
    """The tray icon, and the hidden window that receives its clicks."""

    CLASS_NAME = "RumbleRankTray"

    def __init__(self, url: str, *, status=None, on_quit=None, open_url=None,
                 promote: bool = True) -> None:
        self.url = url
        #: Ask to be visible rather than hidden behind the overflow chevron.
        self.promote = promote
        self._status = status or (lambda: {})
        self._on_quit = on_quit or (lambda: None)
        self._open = open_url or self._open_browser
        self.line = "Not recording"
        self.recording = False
        self.failed: str | None = None
        self.hwnd = None
        self._icon = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        # Held deliberately: Windows keeps a raw pointer to this and calling a
        # collected callback is an access violation, not an exception.
        self._wndproc = WNDPROC(self._on_message)
        self._data: NOTIFYICONDATA | None = None

    # -- the window -----------------------------------------------------------

    def _register(self) -> bool:
        user32, _gdi32, _shell32, kernel32 = _dlls()
        instance = kernel32.GetModuleHandleW(None)
        cls = WNDCLASSEX()
        cls.cbSize = ctypes.sizeof(WNDCLASSEX)
        cls.style = CS_HREDRAW | CS_VREDRAW
        cls.lpfnWndProc = self._wndproc
        cls.hInstance = instance
        cls.lpszClassName = self.CLASS_NAME
        if not user32.RegisterClassExW(ctypes.byref(cls)):
            # 1410 is "class already exists", which is fine on a second start
            # within one process.
            if ctypes.get_last_error() != 1410:
                self.failed = f"could not register a window class ({ctypes.get_last_error()})"
                return False
        self.hwnd = user32.CreateWindowExW(
            0, self.CLASS_NAME, "Rumble Rank", 0, 0, 0, 0, 0, None, None, instance, None
        )
        if not self.hwnd:
            self.failed = f"could not create a window ({ctypes.get_last_error()})"
            return False
        return True

    def _notify(self, action: int) -> bool:
        _user32, _gdi32, shell32, _kernel32 = _dlls()
        data = NOTIFYICONDATA()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATA)
        data.hWnd = self.hwnd
        data.uID = 1
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage = WM_TRAYICON
        data.hIcon = self._icon or 0
        data.szTip = f"Rumble Rank — {self.line}"[:TIP_LIMIT]
        self._data = data
        return bool(shell32.Shell_NotifyIconW(action, ctypes.byref(data)))

    # -- what a click means ---------------------------------------------------

    def _on_message(self, hwnd, message, wparam, lparam):
        user32, _gdi32, _shell32, _kernel32 = _dlls()
        if message == WM_TRAYICON:
            event = lparam & 0xFFFF
            if event == WM_LBUTTONUP:
                self._open(self.url)
            elif event == WM_RBUTTONUP:
                self._show_menu()
            return 0
        if message == WM_COMMAND:
            self._chose(wparam & 0xFFFF)
            return 0
        if WM_TASKBAR_RESTART and message == WM_TASKBAR_RESTART:
            # Explorer was restarted and every tray icon went with it.
            self._notify(NIM_ADD)
            return 0
        if message in (WM_DESTROY, WM_CLOSE):
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _show_menu(self) -> None:
        user32, _gdi32, _shell32, _kernel32 = _dlls()
        user32.CreatePopupMenu.restype = wintypes.HMENU
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, ID_STATUS, self.line)
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, ID_OPEN, "Open Rank a Stream")
            user32.AppendMenuW(menu, MF_STRING, ID_RECORDINGS, "Open Recordings")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "Quit Rumble Rank")
            where = POINT()
            user32.GetCursorPos(ctypes.byref(where))
            # Without this the menu will not close when you click elsewhere.
            user32.SetForegroundWindow(self.hwnd)
            chosen = user32.TrackPopupMenu(
                menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, where.x, where.y, 0, self.hwnd, None
            )
            user32.PostMessageW(self.hwnd, 0, 0, 0)
            if chosen:
                self._chose(chosen)
        finally:
            user32.DestroyMenu(menu)

    def _chose(self, item: int) -> None:
        if item == ID_OPEN:
            self._open(self.url)
        elif item == ID_RECORDINGS:
            self._open(f"{self.url}?tab=recordings")
        elif item == ID_QUIT:
            self._on_quit()

    @staticmethod
    def _open_browser(url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    # -- keeping up to date ---------------------------------------------------

    def refresh(self) -> bool:
        try:
            state = self._status() or {}
        except Exception:
            state = {}
        line = status_line(state.get("recordings"), state.get("tracking"))
        recording = bool(state.get("recordings"))
        if line == self.line and recording == self.recording:
            return False
        self.line = line
        if recording != self.recording:
            self.recording = recording
            new_icon = make_icon(16, recording)
            if new_icon:
                _user32, _gdi32, _shell32, _kernel32 = _dlls()
                old = self._icon
                self._icon = new_icon
                if old:
                    ctypes.WinDLL("user32").DestroyIcon(old)
        if self.hwnd:
            self._notify(NIM_MODIFY)
        return True

    # -- lifecycle ------------------------------------------------------------

    def start(self, *, every: float = 15.0) -> bool:
        global WM_TASKBAR_RESTART
        user32, _gdi32, _shell32, _kernel32 = _dlls()
        WM_TASKBAR_RESTART = user32.RegisterWindowMessageW("TaskbarCreated")

        self._thread = threading.Thread(target=self._run, name="wintray", daemon=True)
        self._thread.start()
        # The window must be made on the thread that pumps its messages, so the
        # caller waits here to be told whether that worked.
        if not self._ready.wait(10):
            self.failed = self.failed or "the tray thread did not start"
            return False
        if self.failed or not self.hwnd:
            self.failed = self.failed or "no window was created"
            return False
        threading.Thread(target=self._poll, args=(every,), name="wintray-poll",
                         daemon=True).start()
        return True

    def _run(self) -> None:
        user32, _gdi32, _shell32, _kernel32 = _dlls()
        try:
            if not self._register():
                return
            self._icon = make_icon(16, self.recording)
            self.refresh()
            if not self._notify(NIM_ADD):
                self.failed = f"the shell refused the icon ({ctypes.get_last_error()})"
                return
            # Only now does the settings entry exist to be promoted, and the
            # icon has to be re-added for the shell to act on it.
            if self.promote:
                try:
                    if promote_icon():
                        self._notify(NIM_DELETE)
                        self._notify(NIM_ADD)
                except OSError:
                    pass  # a locked-down profile is not a reason to have no icon
        except Exception as broken:
            # Whatever went wrong, the caller has to hear about it: without
            # this the thread dies, _ready is set anyway, and start() cheerfully
            # returns True while there is no icon anywhere.
            self.failed = f"{type(broken).__name__}: {broken}"
            return
        finally:
            self._ready.set()

        message = MSG()
        while not self._stop.is_set():
            got = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
            if got in (0, -1):
                break
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))

    def _poll(self, every: float) -> None:
        while not self._stop.wait(every):
            self.refresh()

    def stop(self) -> None:
        self._stop.set()
        user32, _gdi32, _shell32, _kernel32 = _dlls()
        if self.hwnd:
            self._notify(NIM_DELETE)
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
        if self._icon:
            user32.DestroyIcon(self._icon)
            self._icon = None
