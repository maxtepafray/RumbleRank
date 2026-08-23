#!/usr/bin/env python3
"""Enough of D-Bus to put an icon in the system tray, and nothing more.

The tray on a modern Linux desktop is not a window: it is a D-Bus service the
panel talks to. On KDE under Wayland — where the old XEmbed tray does not exist
at all — the only way in is StatusNotifierItem, which means speaking D-Bus.

Every normal way of doing that is a dependency this project does not have: no
PyGObject, no Qt, no pystray, no python-dbus. So this is the wire protocol
itself, over the session bus's unix socket, which the standard library can open
perfectly well. It is a few hundred lines because D-Bus is a binary protocol
with alignment rules, not because anything here is clever.

What is deliberately missing: fd passing, the big-endian byte order (we always
send little and refuse anything else), object manager, properties change
signals, and every authentication mechanism except EXTERNAL — which is the one
that works, because talking to your own session bus over a unix socket is
already proof of who you are.

Types are written as D-Bus signatures throughout: "s" string, "o" object path,
"g" signature, "b" boolean, "y" byte, "i"/"u" int32/uint32, "x"/"t" int64/
uint64, "d" double, "v" variant, "a" array, "(...)" struct, "a{kv}" dict.
"""

from __future__ import annotations

import os
import socket
import struct
import threading
from typing import Any, Callable

#: Message types, from the specification.
METHOD_CALL = 1
METHOD_RETURN = 2
ERROR = 3
SIGNAL = 4

#: Header field codes.
FIELD_PATH = 1
FIELD_INTERFACE = 2
FIELD_MEMBER = 3
FIELD_ERROR_NAME = 4
FIELD_REPLY_SERIAL = 5
FIELD_DESTINATION = 6
FIELD_SENDER = 7
FIELD_SIGNATURE = 8

NO_REPLY_EXPECTED = 0x1

#: How much of a message we are willing to believe in. The session bus's own
#: limit is 128MB; nothing this program exchanges is over a few kilobytes, and
#: a length field that says otherwise is a reason to hang up.
MAX_MESSAGE = 4 * 1024 * 1024


class DBusError(Exception):
    """Either the bus said no, or the connection went away."""


class Variant:
    """A value that travels with its own type.

    D-Bus has no way to guess: a variant holding the string "Active" and one
    holding the byte 65 are different on the wire, and the sender decides.
    """

    __slots__ = ("signature", "value")

    def __init__(self, signature: str, value: Any) -> None:
        self.signature = signature
        self.value = value

    def __repr__(self) -> str:  # pragma: no cover - debugging only
        return f"Variant({self.signature!r}, {self.value!r})"

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Variant)
            and other.signature == self.signature
            and other.value == self.value
        )


# --------------------------------------------------------------- signatures


def split_signature(signature: str) -> list[str]:
    """"a(ii)s" -> ["a(ii)", "s"]. One complete type per entry."""
    out = []
    rest = signature
    while rest:
        taken = _one_type(rest)
        out.append(taken)
        rest = rest[len(taken) :]
    return out


def _one_type(signature: str) -> str:
    """The first complete type in a signature, however deeply nested."""
    if not signature:
        raise DBusError("empty signature")
    head = signature[0]
    if head == "a":
        if len(signature) < 2:
            raise DBusError("array of nothing")
        return "a" + _one_type(signature[1:])
    if head in "({":
        closing = ")" if head == "(" else "}"
        depth = 0
        for index, char in enumerate(signature):
            if char in "({":
                depth += 1
            elif char in ")}":
                depth -= 1
                if depth == 0:
                    if char != closing:
                        raise DBusError(f"mismatched brackets in {signature!r}")
                    return signature[: index + 1]
        raise DBusError(f"unclosed bracket in {signature!r}")
    return head


#: How many bytes each type must start on. Everything in D-Bus is aligned to
#: its own width, which is why marshalling is not simply concatenation.
_ALIGN = {
    "y": 1, "b": 4, "n": 2, "q": 2, "i": 4, "u": 4,
    "x": 8, "t": 8, "d": 8, "s": 4, "o": 4, "g": 1, "v": 1,
}


def alignment(signature: str) -> int:
    head = signature[0]
    if head == "a":
        return 4  # the length prefix
    if head in "({":
        return 8
    return _ALIGN.get(head, 1)


def _padding(length: int, to: int) -> bytes:
    return b"\0" * (-length % to)


# --------------------------------------------------------------- marshalling


def marshal(signature: str, values: list | tuple) -> bytes:
    """Values as bytes, in the order the signature describes."""
    out = bytearray()
    for kind, value in zip(split_signature(signature), values):
        _marshal_one(out, kind, value)
    return bytes(out)


def _marshal_one(out: bytearray, kind: str, value: Any) -> None:
    head = kind[0]
    out += _padding(len(out), alignment(kind))
    if head == "y":
        out += bytes([int(value) & 0xFF])
    elif head == "b":
        out += struct.pack("<I", 1 if value else 0)
    elif head == "n":
        out += struct.pack("<h", int(value))
    elif head == "q":
        out += struct.pack("<H", int(value))
    elif head == "i":
        out += struct.pack("<i", int(value))
    elif head == "u":
        out += struct.pack("<I", int(value))
    elif head == "x":
        out += struct.pack("<q", int(value))
    elif head == "t":
        out += struct.pack("<Q", int(value))
    elif head == "d":
        out += struct.pack("<d", float(value))
    elif head in "so":
        data = str(value).encode("utf-8")
        out += struct.pack("<I", len(data)) + data + b"\0"
    elif head == "g":
        data = str(value).encode("utf-8")
        out += bytes([len(data)]) + data + b"\0"
    elif head == "v":
        if not isinstance(value, Variant):
            raise DBusError(f"a variant needs its own signature, got {value!r}")
        _marshal_one(out, "g", value.signature)
        _marshal_one(out, value.signature, value.value)
    elif head == "a":
        _marshal_array(out, kind[1:], value)
    elif head == "(":
        inner = split_signature(kind[1:-1])
        if len(inner) != len(value):
            raise DBusError(f"struct {kind} wants {len(inner)} values, got {len(value)}")
        for member_kind, member in zip(inner, value):
            _marshal_one(out, member_kind, member)
    elif head == "{":
        key_kind, value_kind = split_signature(kind[1:-1])
        _marshal_one(out, key_kind, value[0])
        _marshal_one(out, value_kind, value[1])
    else:
        raise DBusError(f"cannot marshal {kind!r}")


def _marshal_array(out: bytearray, element: str, value: Any) -> None:
    """An array is its byte length, then its elements — and the length is of
    the elements alone, measured after the padding that precedes the first one.
    Getting that boundary wrong is the classic way to desynchronise a bus."""
    items = list(value.items()) if isinstance(value, dict) else list(value or [])
    out += struct.pack("<I", 0)
    length_at = len(out) - 4
    out += _padding(len(out), alignment(element))
    starts_at = len(out)
    for item in items:
        _marshal_one(out, element, item)
    out[length_at : length_at + 4] = struct.pack("<I", len(out) - starts_at)


# ------------------------------------------------------------- unmarshalling


def unmarshal(signature: str, data: bytes, offset: int = 0) -> tuple[list, int]:
    """Values read out of `data`, and where reading stopped."""
    values = []
    for kind in split_signature(signature):
        value, offset = _unmarshal_one(kind, data, offset)
        values.append(value)
    return values, offset


def _need(data: bytes, offset: int, count: int) -> None:
    if offset + count > len(data):
        raise DBusError("message ended in the middle of a value")


def _unmarshal_one(kind: str, data: bytes, offset: int) -> tuple[Any, int]:
    head = kind[0]
    offset += -offset % alignment(kind)
    if head == "y":
        _need(data, offset, 1)
        return data[offset], offset + 1
    if head == "b":
        _need(data, offset, 4)
        return bool(struct.unpack_from("<I", data, offset)[0]), offset + 4
    if head in "nq":
        _need(data, offset, 2)
        fmt = "<h" if head == "n" else "<H"
        return struct.unpack_from(fmt, data, offset)[0], offset + 2
    if head in "iu":
        _need(data, offset, 4)
        fmt = "<i" if head == "i" else "<I"
        return struct.unpack_from(fmt, data, offset)[0], offset + 4
    if head in "xt":
        _need(data, offset, 8)
        fmt = "<q" if head == "x" else "<Q"
        return struct.unpack_from(fmt, data, offset)[0], offset + 8
    if head == "d":
        _need(data, offset, 8)
        return struct.unpack_from("<d", data, offset)[0], offset + 8
    if head in "so":
        _need(data, offset, 4)
        length = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        _need(data, offset, length + 1)
        return data[offset : offset + length].decode("utf-8", "replace"), offset + length + 1
    if head == "g":
        _need(data, offset, 1)
        length = data[offset]
        offset += 1
        _need(data, offset, length + 1)
        return data[offset : offset + length].decode("utf-8", "replace"), offset + length + 1
    if head == "v":
        inner, offset = _unmarshal_one("g", data, offset)
        value, offset = _unmarshal_one(inner, data, offset) if inner else (None, offset)
        return Variant(inner, value), offset
    if head == "a":
        element = kind[1:]
        _need(data, offset, 4)
        length = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        if length > MAX_MESSAGE:
            raise DBusError("array claims to be enormous")
        offset += -offset % alignment(element)
        ends_at = offset + length
        _need(data, ends_at, 0)
        items = []
        while offset < ends_at:
            item, offset = _unmarshal_one(element, data, offset)
            items.append(item)
        if element.startswith("{"):
            return dict(items), ends_at
        return items, ends_at
    if head == "(":
        out = []
        for member_kind in split_signature(kind[1:-1]):
            value, offset = _unmarshal_one(member_kind, data, offset)
            out.append(value)
        return tuple(out), offset
    if head == "{":
        key_kind, value_kind = split_signature(kind[1:-1])
        key, offset = _unmarshal_one(key_kind, data, offset)
        value, offset = _unmarshal_one(value_kind, data, offset)
        return (key, value), offset
    raise DBusError(f"cannot read {kind!r}")


# -------------------------------------------------------------- the messages


class Message:
    """One D-Bus message, in whichever direction."""

    def __init__(
        self,
        kind: int,
        *,
        path: str = "",
        interface: str = "",
        member: str = "",
        destination: str = "",
        sender: str = "",
        signature: str = "",
        body: list | tuple = (),
        serial: int = 0,
        reply_serial: int = 0,
        error_name: str = "",
        flags: int = 0,
    ) -> None:
        self.kind = kind
        self.path = path
        self.interface = interface
        self.member = member
        self.destination = destination
        self.sender = sender
        self.signature = signature
        self.body = list(body)
        self.serial = serial
        self.reply_serial = reply_serial
        self.error_name = error_name
        self.flags = flags

    def to_bytes(self) -> bytes:
        body = marshal(self.signature, self.body) if self.signature else b""
        fields: list[tuple[int, Variant]] = []
        if self.path:
            fields.append((FIELD_PATH, Variant("o", self.path)))
        if self.interface:
            fields.append((FIELD_INTERFACE, Variant("s", self.interface)))
        if self.member:
            fields.append((FIELD_MEMBER, Variant("s", self.member)))
        if self.error_name:
            fields.append((FIELD_ERROR_NAME, Variant("s", self.error_name)))
        if self.reply_serial:
            fields.append((FIELD_REPLY_SERIAL, Variant("u", self.reply_serial)))
        if self.destination:
            fields.append((FIELD_DESTINATION, Variant("s", self.destination)))
        if self.signature:
            fields.append((FIELD_SIGNATURE, Variant("g", self.signature)))

        head = bytearray(struct.pack("<BBBBII", ord("l"), self.kind, self.flags, 1,
                                     len(body), self.serial))
        _marshal_array(head, "(yv)", fields)
        head += _padding(len(head), 8)
        return bytes(head) + body

    @classmethod
    def from_bytes(cls, head: bytes, rest: bytes) -> "Message":
        endian, kind, flags, _version, body_length, serial = struct.unpack_from(
            "<BBBBII", head, 0
        )
        if endian != ord("l"):
            # Every bus in practice is little-endian and so is every machine
            # this runs on; a big-endian message means something is very wrong.
            raise DBusError("big-endian messages are not supported")
        fields, _ = unmarshal("a(yv)", head + rest, 12)
        found = {code: variant.value for code, variant in fields[0]}
        body_at = len(head) + len(rest) - body_length
        message = cls(
            kind,
            path=found.get(FIELD_PATH, ""),
            interface=found.get(FIELD_INTERFACE, ""),
            member=found.get(FIELD_MEMBER, ""),
            destination=found.get(FIELD_DESTINATION, ""),
            sender=found.get(FIELD_SENDER, ""),
            signature=found.get(FIELD_SIGNATURE, ""),
            serial=serial,
            reply_serial=found.get(FIELD_REPLY_SERIAL, 0),
            error_name=found.get(FIELD_ERROR_NAME, ""),
            flags=flags,
        )
        if message.signature and body_length:
            message.body, _ = unmarshal(message.signature, head + rest, body_at)
        return message


# ------------------------------------------------------------- the connection


def session_address() -> str | None:
    """Where the session bus is listening, as the environment describes it."""
    if os.name == "nt":
        # There is no session bus on Windows, and the guess below would call
        # os.getuid, which does not exist there. The tray on that platform is
        # somebody else's problem entirely — see wintray.py.
        return None
    address = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    if address:
        for part in address.split(";"):
            if part.startswith("unix:"):
                for piece in part[len("unix:") :].split(","):
                    if piece.startswith("path="):
                        return piece[len("path=") :]
                    if piece.startswith("abstract="):
                        return "\0" + piece[len("abstract=") :]
        return None
    # The usual place, when a service is started without the variable set.
    guess = f"/run/user/{os.getuid()}/bus"
    return guess if os.path.exists(guess) else None


class Connection:
    """A session bus connection: calls out, and serves objects back.

    One reader thread owns the socket's incoming side. Calls made from other
    threads park on an Event until the reader hands them their reply, which is
    what lets the tray answer the panel's questions while a menu click is still
    being handled.
    """

    def __init__(self, address: str | None = None) -> None:
        self.address = address or session_address()
        if not self.address:
            raise DBusError("no session bus to connect to")
        self.name: str | None = None
        self._sock: socket.socket | None = None
        self._serial = 0
        self._send_lock = threading.Lock()
        self._replies: dict[int, list] = {}
        self._reply_lock = threading.Lock()
        self._handlers: dict[str, Callable[[Message], Any]] = {}
        self._reader: threading.Thread | None = None
        self._closed = threading.Event()

    # -- setting up ---------------------------------------------------------

    def connect(self) -> "Connection":
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(self.address)
        self._sock = sock
        self._authenticate()
        self._reader = threading.Thread(target=self._read_loop, name="dbus", daemon=True)
        self._reader.start()
        self.name = self.call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus",
            "org.freedesktop.DBus", "Hello",
        )[0]
        return self

    def _authenticate(self) -> None:
        """EXTERNAL only: the kernel already told the bus who opened the socket.

        The leading NUL byte is not politeness, it is part of the protocol.
        """
        assert self._sock is not None
        self._sock.sendall(b"\0")
        credential = str(os.getuid()).encode("ascii").hex().encode("ascii")
        self._sock.sendall(b"AUTH EXTERNAL " + credential + b"\r\n")
        reply = self._read_line()
        if not reply.startswith(b"OK"):
            raise DBusError(f"the bus refused us: {reply!r}")
        self._sock.sendall(b"BEGIN\r\n")

    def _read_line(self) -> bytes:
        assert self._sock is not None
        out = bytearray()
        while not out.endswith(b"\r\n"):
            chunk = self._sock.recv(1)
            if not chunk:
                raise DBusError("the bus hung up during authentication")
            out += chunk
            if len(out) > 4096:
                raise DBusError("authentication line too long")
        return bytes(out).strip()

    # -- talking ------------------------------------------------------------

    def _next_serial(self) -> int:
        self._serial += 1
        return self._serial

    def send(self, message: Message) -> int:
        if self._sock is None:
            raise DBusError("not connected")
        with self._send_lock:
            message.serial = message.serial or self._next_serial()
            try:
                self._sock.sendall(message.to_bytes())
            except OSError as failure:
                raise DBusError(f"could not send: {failure}") from failure
            return message.serial

    def call(
        self,
        destination: str,
        path: str,
        interface: str,
        member: str,
        signature: str = "",
        body: list | tuple = (),
        *,
        timeout: float = 10.0,
    ) -> list:
        message = Message(
            METHOD_CALL, path=path, interface=interface, member=member,
            destination=destination, signature=signature, body=body,
        )
        waiter = threading.Event()
        with self._reply_lock:
            serial = self._next_serial()
            message.serial = serial
            self._replies[serial] = [waiter, None]
        self.send(message)
        if not waiter.wait(timeout):
            with self._reply_lock:
                self._replies.pop(serial, None)
            raise DBusError(f"{interface}.{member} did not answer")
        with self._reply_lock:
            reply = self._replies.pop(serial)[1]
        if reply is None:
            raise DBusError(f"{interface}.{member}: connection closed")
        if reply.kind == ERROR:
            detail = reply.body[0] if reply.body else ""
            raise DBusError(f"{reply.error_name}: {detail}")
        return reply.body

    def emit(
        self, path: str, interface: str, member: str,
        signature: str = "", body: list | tuple = (),
    ) -> None:
        self.send(Message(
            SIGNAL, path=path, interface=interface, member=member,
            signature=signature, body=body,
        ))

    # -- being talked to ----------------------------------------------------

    def export(self, path: str, handler: Callable[[Message], Any]) -> None:
        """Answer calls to `path`.

        The handler returns `(signature, body)` to reply with, or None for an
        empty reply. Raising DBusError turns into a D-Bus error reply, which is
        what a panel expects when it asks for something that does not exist.
        """
        self._handlers[path] = handler

    def _read_loop(self) -> None:
        try:
            while not self._closed.is_set():
                message = self._receive()
                if message is None:
                    break
                self._dispatch(message)
        except (DBusError, OSError):
            pass
        finally:
            # Nobody is coming: wake everyone still waiting for a reply.
            with self._reply_lock:
                waiting = list(self._replies.values())
                self._replies.clear()
            for entry in waiting:
                entry[1] = None
                entry[0].set()
            self._closed.set()

    def _receive(self) -> Message | None:
        head = self._recv_exactly(16)
        if head is None:
            return None
        body_length, _serial = struct.unpack_from("<II", head, 4)
        fields_length = struct.unpack_from("<I", head, 12)[0]
        if body_length > MAX_MESSAGE or fields_length > MAX_MESSAGE:
            raise DBusError("message claims to be enormous")
        want = fields_length + (-fields_length % 8) + body_length
        rest = self._recv_exactly(want) if want else b""
        if rest is None:
            return None
        return Message.from_bytes(head, rest)

    def _recv_exactly(self, count: int) -> bytes | None:
        assert self._sock is not None
        out = bytearray()
        while len(out) < count:
            chunk = self._sock.recv(count - len(out))
            if not chunk:
                return None
            out += chunk
        return bytes(out)

    def _dispatch(self, message: Message) -> None:
        if message.kind in (METHOD_RETURN, ERROR):
            with self._reply_lock:
                entry = self._replies.get(message.reply_serial)
                if entry:
                    entry[1] = message
            if entry:
                entry[0].set()
            return
        if message.kind != METHOD_CALL:
            return
        handler = self._handlers.get(message.path)
        if handler is None:
            self._reply_error(message, "org.freedesktop.DBus.Error.UnknownObject",
                              f"no object at {message.path}")
            return
        try:
            answer = handler(message)
        except DBusError as refused:
            self._reply_error(message, "org.freedesktop.DBus.Error.Failed", str(refused))
            return
        except Exception as broken:  # a bug here must not take the bus down
            self._reply_error(message, "org.freedesktop.DBus.Error.Failed", repr(broken))
            return
        if message.flags & NO_REPLY_EXPECTED:
            return
        signature, body = answer if answer else ("", ())
        self.send(Message(
            METHOD_RETURN, destination=message.sender, reply_serial=message.serial,
            signature=signature, body=body,
        ))

    def _reply_error(self, message: Message, name: str, detail: str) -> None:
        if message.flags & NO_REPLY_EXPECTED:
            return
        try:
            self.send(Message(
                ERROR, destination=message.sender, reply_serial=message.serial,
                error_name=name, signature="s", body=[detail],
            ))
        except DBusError:
            pass

    # -- names --------------------------------------------------------------

    def request_name(self, name: str, flags: int = 0) -> int:
        return self.call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus",
            "org.freedesktop.DBus", "RequestName", "su", (name, flags),
        )[0]

    def name_has_owner(self, name: str) -> bool:
        return bool(self.call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus",
            "org.freedesktop.DBus", "NameHasOwner", "s", (name,),
        )[0])

    def close(self) -> None:
        self._closed.set()
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
