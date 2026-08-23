#!/usr/bin/env python3
"""Tests for the hand-written D-Bus client and the tray it carries.

Round-tripping a value through our own marshaller and back proves only that it
is self-consistent: a symmetric mistake passes every time. So the marshalling
tests here check bytes against the layout the specification describes, counted
by hand, and the connection tests run against a real bus socket when there is
one to run against.

    python3 scripts/test_dbus.py
"""

from __future__ import annotations

import os
import struct
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rumble_rank import dbus as D  # noqa: E402
from rumble_rank import tray as T  # noqa: E402

WIN = os.name == "nt"
FAILURES = 0


def ok(name: str, cond: bool, extra: object = None) -> None:
    global FAILURES
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + ("" if cond or extra is None else f"  -> {extra!r}"))
    if not cond:
        FAILURES += 1


# --- signatures ----------------------------------------------------------------

ok("a flat signature splits", D.split_signature("sib") == ["s", "i", "b"])
ok("a struct stays whole", D.split_signature("(ii)s") == ["(ii)", "s"])
ok("an array takes its element", D.split_signature("a(iiay)") == ["a(iiay)"])
ok("a dict is one type", D.split_signature("a{sv}i") == ["a{sv}", "i"])
ok("nesting survives", D.split_signature("(ia{sv}av)") == ["(ia{sv}av)"])
ok("an empty signature is nothing", D.split_signature("") == [])
for bad in ("a", "(ii", "a{sv", "(ii}"):
    try:
        D.split_signature(bad)
        ok(f"{bad!r} is refused", False, "accepted")
    except D.DBusError:
        ok(f"{bad!r} is refused", True)

# --- alignment, which is the whole difficulty of the format --------------------

ok("bytes need no alignment", D.alignment("y") == 1)
ok("ints align to four", D.alignment("i") == 4)
ok("doubles align to eight", D.alignment("d") == 8)
ok("structs align to eight", D.alignment("(yy)") == 8)
ok("arrays align to their length prefix", D.alignment("ay") == 4)
ok("a signature aligns to one", D.alignment("g") == 1)

# --- marshalling, checked against bytes counted by hand -------------------------

# A string is a uint32 length, the bytes, and a terminating NUL that is NOT
# counted in the length. Getting that NUL wrong is the classic error.
ok("a string is length, bytes, NUL",
   D.marshal("s", ["abc"]) == struct.pack("<I", 3) + b"abc\0",
   D.marshal("s", ["abc"]))
ok("an empty string is still four bytes and a NUL",
   D.marshal("s", [""]) == struct.pack("<I", 0) + b"\0")
# A signature counts its length in a single byte instead.
ok("a signature has a byte length", D.marshal("g", ["a{sv}"]) == b"\x05a{sv}\0")
ok("a boolean is a whole uint32", D.marshal("b", [True]) == struct.pack("<I", 1))
ok("a byte is one byte", D.marshal("y", [0x42]) == b"\x42")

# "yi": the byte sits at 0, then three bytes of padding, then the int at 4.
ok("an int is padded out to its own alignment",
   D.marshal("yi", [1, 2]) == b"\x01\0\0\0" + struct.pack("<i", 2),
   D.marshal("yi", [1, 2]))
# A struct starts on an 8 boundary even when what precedes it is one byte.
ok("a struct is pushed to an eight boundary",
   D.marshal("y(yy)", [1, (2, 3)]) == b"\x01" + b"\0" * 7 + b"\x02\x03",
   D.marshal("y(yy)", [1, (2, 3)]))
# An array's length counts the elements only, measured after the padding that
# gets to the first one — the boundary that desynchronises a bus if misplaced.
packed = D.marshal("ay", [[1, 2, 3]])
ok("an array counts only its contents", packed == struct.pack("<I", 3) + b"\x01\x02\x03", packed)
empty = D.marshal("a(ii)", [[]])
ok("an empty array of structs is a zero length and its padding",
   empty == struct.pack("<I", 0) + b"\0" * 4, empty)
ok("...and reads back as empty", D.unmarshal("a(ii)", empty)[0] == [[]])
# A variant carries its signature inline, then the value aligned as itself.
ok("a variant is a signature then the value",
   D.marshal("v", [D.Variant("y", 7)]) == b"\x01y\0\x07",
   D.marshal("v", [D.Variant("y", 7)]))

# --- round trips, over the shapes the tray actually sends ------------------------

CASES = [
    ("s", ["hello"]),
    ("y", [255]),
    ("b", [False]),
    ("nqiuxtd", [-2, 3, -4, 5, -6, 7, 1.5]),
    ("o", ["/StatusNotifierItem"]),
    ("v", [D.Variant("as", ["a", "b"])]),
    ("a{sv}", [{"label": D.Variant("s", "Quit"), "enabled": D.Variant("b", False)}]),
    ("a(iiay)", [[(2, 2, [0, 1, 2, 3] * 4)]]),
    ("(sa(iiay)ss)", [("", [], "Rumble Rank", "Recording 2 streams")]),
    ("u(ia{sv}av)", [3, (0, {"children-display": D.Variant("s", "submenu")},
                         [D.Variant("(ia{sv}av)", (1, {"label": D.Variant("s", "Quit")}, []))])]),
    ("a(ia{sv})", [[(1, {"label": D.Variant("s", "Open")})]]),
    ("ai", [[]]),
]
for signature, values in CASES:
    raw = D.marshal(signature, values)
    back, consumed = D.unmarshal(signature, raw)
    ok(f"{signature} survives the trip", back == values, [values, back])
    ok(f"...{signature} is read to the end", consumed == len(raw), [consumed, len(raw)])

# A value at a non-zero offset must still align correctly, which is what
# happens to every message body sitting behind a header.
# Three bytes of something, then the int — which the reader has to skip to
# offset 4 to find, exactly as it does behind a message header.
prefixed = b"\0" * 4 + D.marshal("i", [9])
ok("reading at an offset realigns", D.unmarshal("i", prefixed, 3)[0] == [9])
ok("...and reports where it stopped", D.unmarshal("i", prefixed, 3)[1] == 8)

# --- messages -------------------------------------------------------------------

call = D.Message(
    D.METHOD_CALL, path="/StatusNotifierItem", interface="org.freedesktop.DBus.Properties",
    member="Get", destination="org.kde.StatusNotifierWatcher", signature="ss",
    body=["org.kde.StatusNotifierItem", "IconPixmap"], serial=7,
)
raw = call.to_bytes()
ok("a message starts with the endianness byte", raw[0:1] == b"l")
ok("...says it is a method call", raw[1] == D.METHOD_CALL)
ok("...is protocol version one", raw[3] == 1)
ok("...and the header ends on an eight boundary",
   (len(raw) - struct.unpack_from("<I", raw, 4)[0]) % 8 == 0)

head, rest = raw[:16], raw[16:]
back = D.Message.from_bytes(head, rest)
for field in ("path", "interface", "member", "destination", "signature", "serial"):
    ok(f"a message keeps its {field}", getattr(back, field) == getattr(call, field),
       [getattr(back, field), getattr(call, field)])
ok("a message keeps its body", back.body == call.body, back.body)

no_body = D.Message(D.SIGNAL, path="/x", interface="i.f", member="NewIcon")
round_tripped = D.Message.from_bytes(no_body.to_bytes()[:16], no_body.to_bytes()[16:])
ok("a signal with no body round-trips", round_tripped.member == "NewIcon")
ok("...and has an empty body", round_tripped.body == [])

big_endian = bytearray(raw)
big_endian[0] = ord("B")
try:
    D.Message.from_bytes(bytes(big_endian[:16]), bytes(big_endian[16:]))
    ok("a big-endian message is refused, not misread", False, "accepted")
except D.DBusError:
    ok("a big-endian message is refused, not misread", True)

# A truncated message must raise rather than return something half-read.
try:
    D.unmarshal("s", struct.pack("<I", 40) + b"short")
    ok("a truncated string is refused", False, "accepted")
except D.DBusError:
    ok("a truncated string is refused", True)
try:
    D.unmarshal("ay", struct.pack("<I", 1 << 30))
    ok("an absurd array length is refused", False, "accepted")
except D.DBusError:
    ok("an absurd array length is refused", True)

# --- the address -----------------------------------------------------------------

if WIN:
    # No session bus exists here, and asking must answer rather than raise:
    # tray.py is imported on Windows too, by wintray.py, for the icon it draws.
    ok("there is no session bus on Windows", D.session_address() is None)
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/run/user/1000/bus"
    ok("...even when something sets the variable", D.session_address() is None)
    os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)

was = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/run/user/1000/bus"
if not WIN:
    ok("a plain unix path is found", D.session_address() == "/run/user/1000/bus")
os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/tmp/bus,guid=abc"
if not WIN:
    ok("...ignoring what follows it", D.session_address() == "/tmp/bus")
os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:abstract=/tmp/dbus-x,guid=abc"
if not WIN:
    ok("an abstract socket keeps its leading NUL", D.session_address() == "\0/tmp/dbus-x")
os.environ["DBUS_SESSION_BUS_ADDRESS"] = "tcp:host=localhost,port=1"
ok("a bus we cannot speak to is no address", D.session_address() is None)
if was is None:
    os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
else:
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = was

# --- the tray's own answers -------------------------------------------------------

ok("nothing recording says so", T.status_line([], None) == "Not recording")
ok("one stream is named", T.status_line([{"title": "Wheel Spin"}], None) == "Recording Wheel Spin")
ok("...and a long name is cut", len(T.status_line([{"title": "x" * 90}], None)) < 60)
ok("an untitled stream still counts",
   T.status_line([{"video_id": 1}], None) == "Recording 1 stream")
ok("several are counted", T.status_line([{}, {}, {}], None) == "Recording 3 streams")

pixels = T.draw_icon(22, recording=False)
ok("the icon is ARGB32 at the size asked for", len(pixels) == 22 * 22 * 4, len(pixels))
ok("...and has something drawn on it", any(pixels[i] for i in range(0, len(pixels), 4)))
ok("...with transparency left transparent", pixels[0:4] == b"\0\0\0\0", pixels[0:4])
lit = T.draw_icon(22, recording=True)
ok("recording changes the icon", lit != pixels)
ok("...to something with red in it",
   any(lit[i + 1] > 200 and lit[i + 2] < 120 for i in range(0, len(lit), 4)))
# The Windows tray wants the same picture with its bytes the other way round.
# This cannot be tested on Windows from here, so it is tested here instead.
one = bytes([0xFF, 0x11, 0x22, 0x33])
ok("argb becomes bgra", T.argb_to_bgra(one) == bytes([0x33, 0x22, 0x11, 0xFF]),
   T.argb_to_bgra(one))
ok("...and back again", T.argb_to_bgra(T.argb_to_bgra(one)) == one)
ok("...over a whole icon", len(T.argb_to_bgra(T.draw_icon(16, False))) == 16 * 16 * 4)
ok("transparent stays transparent", T.argb_to_bgra(b"\0\0\0\0") == b"\0\0\0\0")
# The accent green must still be green after the swap, not blue: R and B
# crossing over silently is the whole failure mode.
green = T.argb_to_bgra(bytes([0xFF, *T.ACCENT]))
ok("the accent survives as itself",
   (green[2], green[1], green[0]) == T.ACCENT, list(green))
ok("...with alpha last", green[3] == 0xFF)

# The same drawing has to exist as a file too, because a panel that reads only
# named icons will not look at the pixmaps it was handed.
png = T.png_bytes(T.draw_icon(22, False), 22)
ok("a png starts with the png signature", png[:8] == b"\x89PNG\r\n\x1a\n", png[:8])
ok("...declares its size in the header",
   struct.unpack(">II", png[16:24]) == (22, 22), struct.unpack(">II", png[16:24]))
ok("...says 8-bit RGBA", png[24] == 8 and png[25] == 6, [png[24], png[25]])
# IEND is a zero length, the name, and its checksum: twelve bytes, not eight.
ok("...and ends with IEND", png[-12:] == b"\x00\x00\x00\x00IEND\xaeB`\x82", png[-12:])
# Every chunk carries a CRC, and a viewer will reject the file if one is wrong.
import binascii  # noqa: E402


def chunks(data):
    at = 8
    while at < len(data):
        length = struct.unpack(">I", data[at : at + 4])[0]
        kind = data[at + 4 : at + 8]
        body = data[at + 4 : at + 8 + length]
        crc = struct.unpack(">I", data[at + 8 + length : at + 12 + length])[0]
        yield kind, crc == (binascii.crc32(body) & 0xFFFFFFFF)
        at += 12 + length


seen = list(chunks(png))
ok("every chunk's checksum is right", all(good for _, good in seen), seen)
ok("...and they are the four expected",
   [k for k, _ in seen] == [b"IHDR", b"IDAT", b"IEND"], [k for k, _ in seen])
ok("the recording icon is a different file",
   T.png_bytes(T.draw_icon(22, True), 22) != png)

import tempfile  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

theme = _Path(tempfile.mkdtemp(prefix="rr-icons-"))
ok("icons install", T.install_icon(theme) is True)
installed = sorted(q.name for q in theme.glob("*/apps/*.png"))
ok("...both states, at every size", len(installed) == 6, installed)
ok("...named as the item claims",
   {T.icon_name_for(False) + ".png", T.icon_name_for(True) + ".png"} == set(installed),
   installed)
ok("...and each is a real png",
   all(q.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" for q in theme.glob("*/apps/*.png")))
# A theme that cannot be written must not leave the item naming a missing icon.
ok("an unwritable theme installs nothing", T.install_icon("/proc/nope/icons") is False)

sizes = {(w, h) for w, h, _ in T.icon_pixmaps(False)}
ok("the icon is offered at more than one size", len(sizes) > 1, sizes)
ok("...and each is the length its dimensions claim",
   all(len(data) == w * h * 4 for w, h, data in T.icon_pixmaps(False)))


class FakeConnection:
    """Records what would have gone out, so the tray can be driven offline."""

    def __init__(self) -> None:
        self.name = ":1.99"
        self.signals: list[tuple] = []
        self.calls: list[tuple] = []
        self.exported: dict[str, object] = {}
        self.owners = {"org.kde.StatusNotifierWatcher": True}

    def connect(self):
        return self

    def name_has_owner(self, name):
        return self.owners.get(name, False)

    def export(self, path, handler):
        self.exported[path] = handler

    def request_name(self, name, flags=0):
        self.calls.append(("RequestName", name))
        return 1

    def call(self, dest, path, iface, member, sig="", body=(), timeout=10.0):
        self.calls.append((member, tuple(body)))
        return []

    def emit(self, path, iface, member, sig="", body=()):
        self.signals.append((path, member))

    def close(self):
        pass


def message(path, interface, member, body=(), signature=""):
    return D.Message(D.METHOD_CALL, path=path, interface=interface, member=member,
                     body=list(body), signature=signature, sender=":1.1", serial=1)


state = {"recordings": []}
opened: list[str] = []
quit_called: list[bool] = []
fake = FakeConnection()
icon = T.Tray("http://localhost:8800/", status=lambda: state, on_quit=lambda: quit_called.append(True),
              connection=fake, open_url=opened.append)
ok("the tray starts when there is a tray to join", icon.start(every=3600) is True, icon.failed)
ok("...registering itself with the watcher",
   any(c[0] == "RegisterStatusNotifierItem" for c in fake.calls), fake.calls)
ok("...under a name of its own",
   any(c[0] == "RequestName" and "StatusNotifierItem" in c[1] for c in fake.calls))
ok("...and exporting both objects",
   set(fake.exported) == {T.ITEM_PATH, T.MENU_PATH}, list(fake.exported))
icon.stop()

# What the panel asks for first: every property at once.
reply = icon.handle_item(message(T.ITEM_PATH, T.PROPERTIES, "GetAll", ("org.kde.StatusNotifierItem",)))
props = reply[1][0]
ok("GetAll answers with a dict of variants", reply[0] == "a{sv}" and isinstance(props, dict))
for name in ("Category", "Id", "Status", "IconPixmap", "ToolTip", "Menu", "ItemIsMenu"):
    ok(f"...including {name}", name in props, sorted(props))
ok("the menu is pointed at by object path", props["Menu"] == D.Variant("o", T.MENU_PATH))
ok("a left click activates rather than opening the menu", props["ItemIsMenu"].value is False)
ok("the icon is always offered as pixels", len(props["IconPixmap"].value) > 0)
ok("...and is only named when the name was really installed",
   bool(props["IconName"].value) == icon.named, [props["IconName"].value, icon.named])
icon.named = False
ok("an uninstalled theme claims no name",
   icon.item_properties()["IconName"].value == "")
icon.named = True
ok("...and an installed one names the state it is in",
   icon.item_properties()["IconName"].value == T.icon_name_for(icon.recording))
# Everything in that dict has to survive marshalling, or the panel sees nothing.
ok("...and all of it marshals", len(D.marshal("a{sv}", [props])) > 0)

one = icon.handle_item(message(T.ITEM_PATH, T.PROPERTIES, "Get",
                               ("org.kde.StatusNotifierItem", "Status")))
ok("a single property comes back as a variant", one == ("v", [D.Variant("s", "Active")]), one)
try:
    icon.handle_item(message(T.ITEM_PATH, T.PROPERTIES, "Get", ("x", "Nonsense")))
    ok("an unknown property is an error, not a guess", False, "accepted")
except D.DBusError:
    ok("an unknown property is an error, not a guess", True)

icon.handle_item(message(T.ITEM_PATH, T.ITEM_INTERFACE, "Activate", (0, 0)))
ok("clicking the icon opens the app", opened == ["http://localhost:8800/"], opened)

layout = icon.handle_menu(message(T.MENU_PATH, T.MENU_INTERFACE, "GetLayout", (0, -1, [])))
ok("the menu answers with a revision and a layout", layout[0] == "u(ia{sv}av)", layout[0])
root = layout[1][1]
ok("...rooted at id zero", root[0] == T.ID_ROOT)
ok("...declaring itself a submenu", root[1]["children-display"] == D.Variant("s", "submenu"))
labels = [child.value[1].get("label") for child in root[2]]
ok("...with a Quit item", D.Variant("s", "Quit Rumble Rank") in labels, labels)
ok("...and the status line first",
   root[2][0].value[1]["label"] == D.Variant("s", "Not recording"), labels)
ok("the status line is not clickable", root[2][0].value[1]["enabled"] == D.Variant("b", False))
ok("the whole layout marshals", len(D.marshal("(ia{sv}av)", [root])) > 0)

opened.clear()
icon.handle_menu(message(T.MENU_PATH, T.MENU_INTERFACE, "Event",
                         (T.ID_RECORDINGS, "clicked", D.Variant("s", ""), 0)))
ok("the Recordings item opens that tab",
   opened == ["http://localhost:8800/?tab=recordings"], opened)
opened.clear()
icon.handle_menu(message(T.MENU_PATH, T.MENU_INTERFACE, "Event",
                         (T.ID_QUIT, "clicked", D.Variant("s", ""), 0)))
ok("the Quit item quits", quit_called == [True])
# Hovering is not clicking.
icon.handle_menu(message(T.MENU_PATH, T.MENU_INTERFACE, "Event",
                         (T.ID_QUIT, "hovered", D.Variant("s", ""), 0)))
ok("hovering an item does nothing", quit_called == [True])

# The state changing has to reach the panel, or the tooltip lies until restart.
before = icon.revision
state["recordings"] = [{"title": "Wheel Spin Saturdays"}]
ok("a change is noticed", icon.refresh() is True)
ok("...the line follows it", icon.line == "Recording Wheel Spin Saturdays", icon.line)
ok("...the revision moves", icon.revision > before)
ok("...and the panel is told", {s[1] for s in fake.signals} >= {"NewToolTip", "NewIcon",
                                                               "LayoutUpdated"}, fake.signals)
fake.signals.clear()
ok("an unchanged state says nothing", icon.refresh() is False)
ok("...and sends no signals", fake.signals == [], fake.signals)
ok("the icon now shows as recording", icon.recording is True)
ok("...and the menu says so too",
   icon.handle_menu(message(T.MENU_PATH, T.MENU_INTERFACE, "GetLayout", (0, -1, [])))[1][1][2][0]
   .value[1]["label"].value.startswith("Recording"))


def explodes():
    raise RuntimeError("the recorder is having a bad day")


broken = T.Tray("http://x/", status=explodes, connection=FakeConnection())
broken.refresh()
ok("a broken status does not take the tray down", broken.line == "Not recording")

# A desktop with no tray is a fact, not a failure.
bare = FakeConnection()
bare.owners = {}
nowhere = T.Tray("http://x/", connection=bare)
ok("no watcher means no tray", nowhere.start() is False)
ok("...and it says why", "no system tray" in (nowhere.failed or ""), nowhere.failed)

# --- against the real bus, when there is one ---------------------------------------

if WIN:
    print("\n(Windows: no session bus, and no tray here — see wintray.py)")
elif not D.session_address():
    print("\n(no session bus - skipping the live tests)")
else:
    try:
        live = D.Connection().connect()
    except (D.DBusError, OSError) as failure:
        print(f"\n(could not reach the session bus: {failure} — skipping the live tests)")
        live = None
    if live:
        ok("the bus gives us a name", bool(live.name) and live.name.startswith(":"), live.name)
        ok("the bus knows itself",
           live.name_has_owner("org.freedesktop.DBus"))
        ok("...and does not know a name nobody owns",
           live.name_has_owner("com.example.NothingAtAll") is False)
        names = live.call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                          "org.freedesktop.DBus", "ListNames")[0]
        ok("an array of strings comes back whole",
           isinstance(names, list) and "org.freedesktop.DBus" in names, len(names))
        variant = live.call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                            "org.freedesktop.DBus.Properties", "Get", "ss",
                            ("org.freedesktop.DBus", "Features"))[0]
        ok("a variant comes back typed", isinstance(variant, D.Variant), variant)
        # An error from the bus has to arrive as an exception, not as silence.
        try:
            live.call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                      "org.freedesktop.DBus", "NoSuchMethodAtAll")
            ok("a refused call raises", False, "returned")
        except D.DBusError as refused:
            ok("a refused call raises", "Unknown" in str(refused) or "not" in str(refused).lower(),
               str(refused)[:80])
        # Calls from several threads at once must not cross their replies.
        answers: list = []
        def ask(index):
            try:
                answers.append(live.call(
                    "org.freedesktop.DBus", "/org/freedesktop/DBus",
                    "org.freedesktop.DBus", "GetNameOwner", "s", ("org.freedesktop.DBus",))[0])
            except D.DBusError:
                answers.append(None)
        threads = [threading.Thread(target=ask, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        ok("eight concurrent calls all get their own answer",
           len(answers) == 8 and all(a == "org.freedesktop.DBus" for a in answers), answers)
        live.close()
        ok("closing twice is not a crash", live.close() is None)

print()
print("FAILED" if FAILURES else "all passed")
sys.exit(1 if FAILURES else 0)
