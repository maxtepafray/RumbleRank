#!/usr/bin/env python3
"""The system tray icon, spoken directly to the panel over D-Bus.

Two objects live here, because that is what a tray icon actually is:

  /StatusNotifierItem   org.kde.StatusNotifierItem — the icon, its tooltip,
                        and what a click means.
  /MenuBar              com.canonical.dbusmenu — the right-click menu, which
                        is a separate protocol the panel fetches on demand.

The icon is drawn here rather than shipped as a file: a tray icon has to be
handed over as raw ARGB pixels anyway, so a .png on disk would only be a file to
lose. It is three ascending bars — the ranking, more or less — with a red dot
added while something is recording.

The panel is not asked to poll. When the recording state changes, the item
emits NewToolTip and NewIcon and the menu emits LayoutUpdated, and the panel
comes back for the new values.
"""

from __future__ import annotations

import struct
import threading
import time
import webbrowser

from . import dbus
from .dbus import DBusError, Message, Variant

ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"
ITEM_INTERFACE = "org.kde.StatusNotifierItem"
MENU_INTERFACE = "com.canonical.dbusmenu"
WATCHER = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
PROPERTIES = "org.freedesktop.DBus.Properties"
INTROSPECTABLE = "org.freedesktop.DBus.Introspectable"

#: Menu item ids. Fixed, because the panel refers back to them in Event().
ID_ROOT = 0
ID_STATUS = 1
ID_OPEN = 3
ID_RECORDINGS = 4
ID_QUIT = 6

#: The accent green from the app, and the red of a recording light.
ACCENT = (0xC8, 0xF7, 0x4B)
RECORD_RED = (0xFF, 0x4B, 0x4B)


def draw_icon(size: int, recording: bool) -> bytes:
    """The icon as ARGB32, network byte order, as the tray protocol wants it.

    Big-endian is not a mistake here: the rest of D-Bus is little-endian on this
    machine, but the pixel array in the spec is defined as network order, and a
    panel handed the other one shows a photographic negative.
    """
    pixels = bytearray()
    bars = [(0.18, 0.45), (0.42, 0.68), (0.66, 0.92)]  # x span, height fraction
    for y in range(size):
        for x in range(size):
            colour = None
            for index, (left, height) in enumerate(bars):
                x0, x1 = left * size, (left + 0.16) * size
                top = size - height * size
                if x0 <= x < x1 and y >= top:
                    # The tallest bar is the bright one; the others are dimmed
                    # so the shape reads at 22 pixels instead of turning into a
                    # green smear.
                    shade = 1.0 if index == 2 else 0.55 + 0.15 * index
                    colour = tuple(int(channel * shade) for channel in ACCENT)
            if recording:
                radius = size * 0.19
                cx, cy = size - radius - 1, radius + 1
                if (x - cx) ** 2 + (y - cy) ** 2 <= radius**2:
                    colour = RECORD_RED
            if colour is None:
                pixels += b"\0\0\0\0"
            else:
                pixels += bytes([0xFF, colour[0], colour[1], colour[2]])
    return bytes(pixels)


def argb_to_bgra(pixels: bytes) -> bytes:
    """The same icon, in the byte order a Windows bitmap wants.

    draw_icon produces ARGB in network order because that is what the tray
    protocol asks for on Linux. A Windows DIB is a little-endian 0xAARRGGBB
    DWORD, which laid out in bytes is B, G, R, A. Getting this backwards does
    not fail — it draws the icon in the wrong colours, which is why it lives
    here, where it can be tested without a Windows machine to test it on.
    """
    out = bytearray(len(pixels))
    for i in range(0, len(pixels), 4):
        a, r, g, b = pixels[i], pixels[i + 1], pixels[i + 2], pixels[i + 3]
        out[i], out[i + 1], out[i + 2], out[i + 3] = b, g, r, a
    return bytes(out)


def png_bytes(pixels: bytes, size: int) -> bytes:
    """The icon as a PNG, written by hand out of zlib and four chunks.

    A tray icon has to be handed over as pixels on D-Bus, but a panel that
    prefers a *named* icon looks for a file in the theme — so the same drawing
    has to exist both ways. PNG is simple enough to emit directly: a header, a
    zlib stream of filtered scanlines, and an end marker.
    """
    import binascii
    import zlib

    def chunk(kind: bytes, payload: bytes) -> bytes:
        body = kind + payload
        return (struct.pack(">I", len(payload)) + body
                + struct.pack(">I", binascii.crc32(body) & 0xFFFFFFFF))

    rows = bytearray()
    for y in range(size):
        rows.append(0)  # filter type 0: this row stands alone
        start = y * size * 4
        for x in range(size):
            a, r, g, b = pixels[start + x * 4 : start + x * 4 + 4]
            rows += bytes((r, g, b, a))  # ARGB in, RGBA out
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
            + chunk(b"IEND", b""))


#: What the icon is called once it is in the theme. Two names, because a named
#: icon cannot change with the state the way a handed-over pixmap can.
ICON_NAME = "rumble-rank"
ICON_NAME_RECORDING = "rumble-rank-recording"


def icon_name_for(recording: bool) -> str:
    return ICON_NAME_RECORDING if recording else ICON_NAME


def install_icon(root=None, sizes=(22, 32, 48)) -> bool:
    """Put both icons in the user's theme. False if nothing could be written.

    Some panels read the pixmaps handed over on D-Bus; others ignore them and
    look up a name in the icon theme. Doing both is the only way to be a tray
    icon on every desktop rather than most of them.

    The caller must not name an icon this did not write: a panel that cannot
    find the name shows a gap, and does not go looking for the pixmap it was
    also given.
    """
    from pathlib import Path

    base = Path(root) if root else Path.home() / ".local/share/icons/hicolor"
    written = 0
    for size in sizes:
        for recording in (False, True):
            target = (base / f"{size}x{size}" / "apps"
                      / f"{icon_name_for(recording)}.png")
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(png_bytes(draw_icon(size, recording), size))
                written += 1
            except OSError:
                continue
    return written > 0


def icon_pixmaps(recording: bool, sizes=(22, 44)) -> list:
    """The icon at a few sizes, for the panel to choose between."""
    return [(size, size, list(draw_icon(size, recording))) for size in sizes]


def status_line(recordings: list | None, tracking: dict | None) -> str:
    """One line saying what the server is doing, for tooltip and menu alike."""
    count = len(recordings or [])
    if not count:
        return "Not recording"
    if count == 1:
        title = (recordings[0].get("title") or "").strip()
        name = title if len(title) <= 48 else title[:47] + "…"
        return f"Recording {name}" if name else "Recording 1 stream"
    return f"Recording {count} streams"


def menu_items(status: str) -> list[tuple[int, dict]]:
    """The menu, as ids and properties. Separators are items too."""
    return [
        (ID_STATUS, {"label": status, "enabled": False}),
        (2, {"type": "separator"}),
        (ID_OPEN, {"label": "Open Rank a Stream"}),
        (ID_RECORDINGS, {"label": "Open Recordings"}),
        (5, {"type": "separator"}),
        (ID_QUIT, {"label": "Quit Rumble Rank"}),
    ]


def _properties(item: dict) -> dict:
    """Menu item properties as D-Bus variants, defaults left unsaid."""
    out = {}
    for key, value in item.items():
        if isinstance(value, bool):
            out[key] = Variant("b", value)
        else:
            out[key] = Variant("s", str(value))
    return out


ITEM_XML = """<node>
 <interface name="org.kde.StatusNotifierItem">
  <property name="Category" type="s" access="read"/>
  <property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="IconName" type="s" access="read"/>
  <property name="IconPixmap" type="a(iiay)" access="read"/>
  <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
  <property name="ItemIsMenu" type="b" access="read"/>
  <property name="Menu" type="o" access="read"/>
  <method name="Activate"><arg name="x" type="i" direction="in"/>
   <arg name="y" type="i" direction="in"/></method>
  <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/>
   <arg name="y" type="i" direction="in"/></method>
  <method name="ContextMenu"><arg name="x" type="i" direction="in"/>
   <arg name="y" type="i" direction="in"/></method>
  <method name="Scroll"><arg name="delta" type="i" direction="in"/>
   <arg name="orientation" type="s" direction="in"/></method>
  <signal name="NewIcon"/><signal name="NewToolTip"/>
  <signal name="NewStatus"><arg name="status" type="s"/></signal>
 </interface>
</node>"""

MENU_XML = """<node>
 <interface name="com.canonical.dbusmenu">
  <property name="Version" type="u" access="read"/>
  <property name="Status" type="s" access="read"/>
  <method name="GetLayout">
   <arg name="parentId" type="i" direction="in"/>
   <arg name="recursionDepth" type="i" direction="in"/>
   <arg name="propertyNames" type="as" direction="in"/>
   <arg name="revision" type="u" direction="out"/>
   <arg name="layout" type="(ia{sv}av)" direction="out"/></method>
  <method name="GetGroupProperties">
   <arg name="ids" type="ai" direction="in"/>
   <arg name="propertyNames" type="as" direction="in"/>
   <arg name="properties" type="a(ia{sv})" direction="out"/></method>
  <method name="Event">
   <arg name="id" type="i" direction="in"/><arg name="eventId" type="s" direction="in"/>
   <arg name="data" type="v" direction="in"/><arg name="timestamp" type="u" direction="in"/>
  </method>
  <method name="AboutToShow"><arg name="id" type="i" direction="in"/>
   <arg name="needUpdate" type="b" direction="out"/></method>
  <signal name="LayoutUpdated"><arg name="revision" type="u"/><arg name="parent" type="i"/></signal>
 </interface>
</node>"""


class Tray:
    """A tray icon, for as long as the panel wants to talk to us."""

    def __init__(
        self,
        url: str,
        *,
        status=None,
        on_quit=None,
        connection=None,
        open_url=None,
    ) -> None:
        self.url = url
        #: Called for the state to describe; returns the recorder's status dict.
        self._status = status or (lambda: {})
        self._on_quit = on_quit or (lambda: None)
        self._open = open_url or self._open_browser
        self.connection = connection
        self.revision = 1
        self.recording = False
        self.line = "Not recording"
        self.failed: str | None = None
        #: Set once the icons are really in the theme; until then the pixmaps
        #: are all we can honestly offer.
        self.named = False
        self._watch: threading.Thread | None = None
        self._stop = threading.Event()

    # -- what we tell the panel --------------------------------------------

    def item_properties(self) -> dict:
        return {
            "Category": Variant("s", "ApplicationStatus"),
            "Id": Variant("s", "rumble-rank"),
            "Title": Variant("s", "Rumble Rank"),
            "Status": Variant("s", "Active"),
            # Named when the theme really has it, because some panels read
            # only the name; pixmaps stay for the ones that read only those.
            # Claiming a name we did not install would get a blank space.
            "IconName": Variant("s", icon_name_for(self.recording) if self.named else ""),
            "IconPixmap": Variant("a(iiay)", icon_pixmaps(self.recording)),
            "OverlayIconName": Variant("s", ""),
            "AttentionIconName": Variant("s", ""),
            "ToolTip": Variant("(sa(iiay)ss)", ("", [], "Rumble Rank", self.line)),
            # False, so a left click means Activate rather than opening the
            # menu — the menu is still one right click away.
            "ItemIsMenu": Variant("b", False),
            "Menu": Variant("o", MENU_PATH),
            "WindowId": Variant("i", 0),
        }

    def menu_properties(self) -> dict:
        return {
            "Version": Variant("u", 3),
            "Status": Variant("s", "normal"),
            "TextDirection": Variant("s", "ltr"),
            "IconThemePath": Variant("as", []),
        }

    def layout(self) -> tuple:
        """The whole menu in one value, which is how dbusmenu hands it over."""
        children = [
            Variant("(ia{sv}av)", (item_id, _properties(item), []))
            for item_id, item in menu_items(self.line)
        ]
        return (ID_ROOT, {"children-display": Variant("s", "submenu")}, children)

    # -- being asked --------------------------------------------------------

    def handle_item(self, message: Message):
        if message.interface == INTROSPECTABLE:
            return ("s", [ITEM_XML])
        if message.interface == PROPERTIES:
            return self._property_reply(message, self.item_properties())
        if message.interface != ITEM_INTERFACE:
            raise DBusError(f"unknown interface {message.interface}")
        if message.member in ("Activate", "SecondaryActivate"):
            self._open(self.url)
            return None
        if message.member in ("ContextMenu", "Scroll"):
            return None
        raise DBusError(f"unknown method {message.member}")

    def handle_menu(self, message: Message):
        if message.interface == INTROSPECTABLE:
            return ("s", [MENU_XML])
        if message.interface == PROPERTIES:
            return self._property_reply(message, self.menu_properties())
        if message.interface != MENU_INTERFACE:
            raise DBusError(f"unknown interface {message.interface}")
        member = message.member
        if member == "GetLayout":
            return ("u(ia{sv}av)", [self.revision, self.layout()])
        if member == "GetGroupProperties":
            wanted = set(message.body[0] or []) if message.body else set()
            rows = [
                (item_id, _properties(item))
                for item_id, item in menu_items(self.line)
                if not wanted or item_id in wanted
            ]
            return ("a(ia{sv})", [rows])
        if member == "GetProperty":
            item_id, name = message.body[0], message.body[1]
            for candidate, item in menu_items(self.line):
                if candidate == item_id and name in item:
                    return ("v", [_properties(item)[name]])
            return ("v", [Variant("s", "")])
        if member == "Event":
            self._menu_event(message.body[0], message.body[1])
            return None
        if member == "EventGroup":
            for event in message.body[0] or []:
                self._menu_event(event[0], event[1])
            return ("ai", [[]])
        if member == "AboutToShow":
            # The line is rebuilt before the menu opens, so it is never stale
            # by the width of a poll interval.
            changed = self.refresh()
            return ("b", [changed])
        if member == "AboutToShowGroup":
            self.refresh()
            return ("aiai", [[], []])
        raise DBusError(f"unknown method {member}")

    def _property_reply(self, message: Message, table: dict):
        member = message.member
        if member == "GetAll":
            return ("a{sv}", [table])
        if member == "Get":
            name = message.body[1] if len(message.body) > 1 else ""
            if name not in table:
                raise DBusError(f"no property {name}")
            return ("v", [table[name]])
        if member == "Set":
            raise DBusError("nothing here is writable")
        raise DBusError(f"unknown properties method {member}")

    def _menu_event(self, item_id: int, event: str) -> None:
        if event != "clicked":
            return
        if item_id == ID_OPEN:
            self._open(self.url)
        elif item_id == ID_RECORDINGS:
            self._open(f"{self.url}?tab=recordings")
        elif item_id == ID_QUIT:
            self._on_quit()

    @staticmethod
    def _open_browser(url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception:
            pass  # no browser is not a reason to take the tray down

    # -- keeping up to date -------------------------------------------------

    def refresh(self) -> bool:
        """Re-read the recorder. True when the panel needs telling."""
        try:
            state = self._status() or {}
        except Exception:
            state = {}
        line = status_line(state.get("recordings"), state.get("tracking"))
        recording = bool(state.get("recordings"))
        if line == self.line and recording == self.recording:
            return False
        self.line = line
        self.recording = recording
        self.revision += 1
        if self.connection:
            try:
                self.connection.emit(ITEM_PATH, ITEM_INTERFACE, "NewToolTip")
                self.connection.emit(ITEM_PATH, ITEM_INTERFACE, "NewIcon")
                self.connection.emit(MENU_PATH, MENU_INTERFACE, "LayoutUpdated",
                                     "ui", (self.revision, ID_ROOT))
            except DBusError:
                pass
        return True

    # -- lifecycle ----------------------------------------------------------

    def start(self, *, every: float = 15.0) -> bool:
        """Connect, register with the panel, and keep the icon current.

        False when there is no tray to join — no session bus, or a desktop with
        no StatusNotifier watcher on it. That is not an error: the server runs
        perfectly well with no icon, and saying so beats refusing to start.
        """
        try:
            self.connection = self.connection or dbus.Connection().connect()
        except (DBusError, OSError) as failure:
            self.failed = f"no session bus ({failure})"
            return False
        try:
            if not self.connection.name_has_owner(WATCHER):
                self.failed = "this desktop has no system tray"
                return False
            self.named = install_icon()
            self.connection.export(ITEM_PATH, self.handle_item)
            self.connection.export(MENU_PATH, self.handle_menu)
            # A well-known name of our own, which is what the specification
            # asks an item to register under.
            self.connection.request_name(f"org.kde.StatusNotifierItem-{_pid()}-1")
            self.refresh()
            self.connection.call(WATCHER, WATCHER_PATH, WATCHER,
                                 "RegisterStatusNotifierItem", "s",
                                 (self.connection.name,))
        except DBusError as failure:
            self.failed = str(failure)
            return False
        self._watch = threading.Thread(
            target=self._poll, args=(every,), name="tray", daemon=True
        )
        self._watch.start()
        return True

    def _poll(self, every: float) -> None:
        while not self._stop.wait(every):
            self.refresh()

    def stop(self) -> None:
        self._stop.set()
        if self.connection:
            self.connection.close()


def _pid() -> int:
    import os

    return os.getpid()
