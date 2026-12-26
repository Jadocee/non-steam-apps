"""Stand in for a desktop's global menu, so that an Electron app draws no menu bar in its window.

On X11, Electron moves an app's menu into the desktop's global menu, and draws no menu bar in the window,
when a program owns ``com.canonical.AppMenu.Registrar`` on the session bus and libdbusmenu loads. Its
keyboard shortcuts keep working. Bitwarden has no setting that hides its menu bar, and shows it again
whenever its window is shown; Signal shows its bar unless told otherwise, and Element's hidden bar opens on
a lone Alt release, which Element's own Alt shortcuts can leave unpaired. So in Game Mode NonSteamApps owns
that name while one of them runs. It answers the two calls an app makes, ``RegisterWindow`` and
``UnregisterWindow``, and shows nothing.

This speaks just enough of the D-Bus wire protocol, with the standard library, to own the name.
"""

from __future__ import annotations

import os
import re
import select
import socket
import struct
import urllib.parse
from typing import Dict, List, Mapping, NamedTuple, Optional

from .beside import ended

REGISTRAR = "com.canonical.AppMenu.Registrar"
BUS = "org.freedesktop.DBus"
BUS_PATH = "/org/freedesktop/DBus"
PROPERTIES = "org.freedesktop.DBus.Properties"
METHOD_CALL, METHOD_RETURN, ERROR, SIGNAL = 1, 2, 3, 4
NO_REPLY_EXPECTED, NO_AUTO_START = 1, 2
DO_NOT_QUEUE = 4
PRIMARY_OWNER = 1
PATH, INTERFACE, MEMBER, ERROR_NAME, REPLY_SERIAL, DESTINATION, SENDER, SIGNATURE, UNIX_FDS = range(1, 10)
FIELD_TYPES = {PATH: "o", INTERFACE: "s", MEMBER: "s", ERROR_NAME: "s", REPLY_SERIAL: "u", DESTINATION: "s", SENDER: "s", SIGNATURE: "g",
               UNIX_FDS: "u"}
ANSWERED = ("RegisterWindow", "UnregisterWindow")
MAX_MESSAGE = 1 << 20
MAX_FDS = 16
SYSTEM_BUS = "/run/dbus/system_bus_socket"
UNREADABLE = (struct.error, ValueError, IndexError)


class Message(NamedTuple):
    kind: int
    flags: int
    serial: int
    fields: Dict[int, object]
    body: bytes


class Writer:
    """Marshals D-Bus values, little-endian, aligned from the start of what it writes."""

    def __init__(self) -> None:
        self.data = bytearray()

    def pad(self, size: int) -> None:
        self.data += bytes(-len(self.data) % size)

    def byte(self, value: int) -> "Writer":
        self.data.append(value)
        return self

    def uint32(self, value: int) -> "Writer":
        self.pad(4)
        self.data += struct.pack("<I", value)
        return self

    def string(self, value: str) -> "Writer":
        encoded = value.encode()
        self.uint32(len(encoded))
        self.data += encoded + b"\0"
        return self

    def signature(self, value: str) -> "Writer":
        encoded = value.encode()
        self.byte(len(encoded))
        self.data += encoded + b"\0"
        return self

    def value(self, kind: str, value) -> "Writer":
        if kind == "u":
            return self.uint32(value)
        if kind == "g":
            return self.signature(value)
        if kind == "as":
            inner = Writer()
            for each in value:
                inner.string(each)
            self.uint32(len(inner.data))
            self.data += inner.data
            return self
        return self.string(value)


class Reader:
    """Reads D-Bus values from a message body, aligned from its start; what runs past the body raises one of
    :data:`UNREADABLE`."""

    def __init__(self, data: bytes) -> None:
        self.data, self.offset = data, 0

    def align(self, size: int) -> None:
        self.offset += -self.offset % size

    def _unpack(self, kind: str, size: int) -> int:
        self.align(size)
        (value,) = struct.unpack_from("<" + kind, self.data, self.offset)
        self.offset += size
        return value

    def byte(self) -> int:
        return self._unpack("B", 1)

    def uint16(self) -> int:
        return self._unpack("H", 2)

    def uint32(self) -> int:
        return self._unpack("I", 4)

    def uint64(self) -> int:
        return self._unpack("Q", 8)

    def byte_array(self) -> bytes:
        length = self.uint32()
        if self.offset + length > len(self.data):
            raise struct.error("a byte array runs past the message")
        value = self.data[self.offset:self.offset + length]
        self.offset += length
        return bytes(value)

    def string(self) -> str:
        length = self.uint32()
        if self.offset + length >= len(self.data):
            raise struct.error("a string runs past the message")
        value = self.data[self.offset:self.offset + length].decode("utf-8", "replace")
        self.offset += length + 1
        return value

    def strings(self) -> List[str]:
        """An array of strings (``as``), whose first element needs no padding after the array's length."""
        end = self.uint32()
        end += self.offset
        found = []
        while self.offset < end:
            found.append(self.string())
        return found

    def signature(self) -> str:
        length = self.byte()
        value = self.data[self.offset:self.offset + length].decode("ascii", "replace")
        self.offset += length + 1
        return value


def encode(kind: int, serial: int, fields: Mapping[int, object], body: bytes = b"", flags: int = 0) -> bytes:
    """A message whose ``body`` was marshalled from an 8-byte boundary, as a :class:`Writer` does."""
    writer = Writer()
    writer.data += bytes((ord("l"), kind, flags, 1))
    writer.uint32(len(body)).uint32(serial).uint32(0)
    for code, value in fields.items():
        writer.pad(8)
        writer.byte(code).signature(FIELD_TYPES[code]).value(FIELD_TYPES[code], value)
    struct.pack_into("<I", writer.data, 12, len(writer.data) - 16)
    writer.pad(8)
    return bytes(writer.data) + body


def decode(data: bytes) -> Optional[Message]:
    """The first whole message in ``data``, or ``None`` while it is still arriving; its length is :func:`size`."""
    total = size(data)
    if total is None or len(data) < total:
        return None
    _, serial, fields_length = struct.unpack_from("<III", data, 4)
    end = 16 + fields_length
    fields: Dict[int, object] = {}
    offset = 16
    while offset < end:
        offset += -offset % 8
        code, length = data[offset], data[offset + 1]
        kind = data[offset + 2:offset + 2 + length].decode("ascii", "replace")
        offset += length + 3
        if kind in ("s", "o"):
            offset += -offset % 4
            (length,) = struct.unpack_from("<I", data, offset)
            value: object = data[offset + 4:offset + 4 + length].decode("utf-8", "replace")
            offset += length + 5
        elif kind == "u":
            offset += -offset % 4
            (value,) = struct.unpack_from("<I", data, offset)
            offset += 4
        elif kind == "g":
            length = data[offset]
            value = data[offset + 1:offset + 1 + length].decode("ascii", "replace")
            offset += length + 2
        else:
            break
        fields[code] = value
    return Message(data[1], data[2], serial, fields, bytes(data[end + (-end % 8):total]))


def size(data: bytes) -> Optional[int]:
    """The length of the message at the start of ``data``, once its fixed header has arrived."""
    if len(data) < 16:
        return None
    if data[0] != ord("l"):
        raise ValueError("not a little-endian D-Bus message")
    body_length, _, fields_length = struct.unpack_from("<III", data, 4)
    end = 16 + fields_length
    total = end + (-end % 8) + body_length
    if total > MAX_MESSAGE:
        raise ValueError("a D-Bus message too large for a stand-in")
    return total


def uint32(message: Message) -> int:
    """The first value of a reply whose body starts with a ``u``."""
    return struct.unpack_from("<I", message.body)[0]


def _socket(address: str) -> Optional[str]:
    """The socket a D-Bus address names: a path, or an abstract name that starts with a NUL."""
    for entry in address.split(";"):
        transport, _, parameters = entry.partition(":")
        if transport != "unix":
            continue
        options = dict(part.partition("=")[::2] for part in parameters.split(","))
        if options.get("path"):
            return urllib.parse.unquote(options["path"])
        if options.get("abstract"):
            return "\0" + urllib.parse.unquote(options["abstract"])
    return None


def session_bus(environ: Mapping[str, str]) -> Optional[str]:
    """The session bus's socket: a path, or an abstract name that starts with a NUL."""
    found = _socket(environ.get("DBUS_SESSION_BUS_ADDRESS", ""))
    if found:
        return found
    runtime = environ.get("XDG_RUNTIME_DIR")
    return os.path.join(runtime, "bus") if runtime else None


def system_bus(environ: Mapping[str, str]) -> str:
    """The system bus's socket, where logind is."""
    return _socket(environ.get("DBUS_SYSTEM_BUS_ADDRESS", "")) or SYSTEM_BUS


class Connection:
    """An authenticated connection to a bus, through which messages are sent and read.

    With ``unix_fds``, it also takes the file descriptors that messages carry, such as a logind lock, which
    :meth:`take_fds` hands over.
    """

    def __init__(self, address: str, timeout: float = 2.0, unix_fds: bool = False) -> None:
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(timeout)
        self.serial = 0
        self.buffer = b""
        self.pending: List[Message] = []
        self.unix_fds = unix_fds
        self.fds: List[int] = []
        try:
            self.socket.connect(address)
            self._authenticate()
            self.bus("Hello")
        except BaseException:
            self.socket.close()
            raise

    def _line(self) -> bytes:
        line = b""
        while not line.endswith(b"\r\n") and len(line) < 512:
            chunk = self.socket.recv(1)
            if not chunk:
                break
            line += chunk
        return line

    def _authenticate(self) -> None:
        self.socket.sendall(b"\0AUTH EXTERNAL " + str(os.getuid()).encode().hex().encode() + b"\r\n")
        line = self._line()
        if not line.startswith(b"OK "):
            raise OSError(f"the bus refused to authenticate: {line.strip()!r}")
        if self.unix_fds:
            self.socket.sendall(b"NEGOTIATE_UNIX_FD\r\n")
            line = self._line()
            if not line.startswith(b"AGREE_UNIX_FD"):
                raise OSError(f"the bus does not pass file descriptors: {line.strip()!r}")
        self.socket.sendall(b"BEGIN\r\n")

    def take_fds(self) -> List[int]:
        """The file descriptors received so far, which the caller now owns and closes."""
        found, self.fds = self.fds, []
        return found

    def close(self) -> None:
        for fd in self.take_fds():
            os.close(fd)
        self.socket.close()

    def send(self, kind: int, fields: Mapping[int, object], body: bytes = b"", flags: int = 0) -> int:
        self.serial += 1
        self.socket.sendall(encode(kind, self.serial, fields, body, flags))
        return self.serial

    def wait(self, app: int, timeout: Optional[float] = None) -> bool:
        """Wait until a message has come, the pidfd ``app`` says the app has ended, or ``timeout``; return whether one has."""
        return bool(self.pending) or self.socket in select.select([self.socket, app], [], [], timeout)[0]

    def messages(self) -> List[Message]:
        """The messages that arrived while :meth:`call` waited for a reply, else the whole ones one read of the bus brings."""
        if self.pending:
            found, self.pending = self.pending, []
            return found
        return self._read()

    def _read(self) -> List[Message]:
        if self.unix_fds:
            chunk, ancillary, _, _ = self.socket.recvmsg(65536, socket.CMSG_SPACE(MAX_FDS * 4), socket.MSG_CMSG_CLOEXEC)
            for level, kind, data in ancillary:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    self.fds.extend(struct.unpack(f"{len(data) // 4}i", data[:len(data) // 4 * 4]))
        else:
            chunk = self.socket.recv(65536)
        if not chunk:
            raise ConnectionResetError("the bus closed the connection")
        self.buffer += chunk
        found = []
        while True:
            message = decode(self.buffer)
            if message is None:
                return found
            self.buffer = self.buffer[size(self.buffer):]
            found.append(message)

    def call(self, destination: str, path: str, interface: str, member: str, signature: str = "", *values: object,
             flags: int = 0) -> Message:
        """Call a method with ``values`` of ``signature`` and wait for its reply, keeping what else arrives meanwhile for
        :meth:`messages`.

        An error reply raises :class:`OSError`.
        """
        fields = {PATH: path, INTERFACE: interface, MEMBER: member, DESTINATION: destination}
        if signature:
            fields[SIGNATURE] = signature
        body = Writer()
        for kind, value in zip(re.findall("as|.", signature), values, strict=True):
            body.value(kind, value)
        serial = self.send(METHOD_CALL, fields, bytes(body.data), flags)
        while True:
            reply = None
            for message in self._read():
                if reply is None and message.fields.get(REPLY_SERIAL) == serial:
                    reply = message
                else:
                    self.pending.append(message)
            if reply is None:
                continue
            if reply.kind == ERROR:
                raise OSError(f"{member} failed: {reply.fields.get(ERROR_NAME)}")
            return reply

    def bus(self, member: str, signature: str = "", *values: object) -> Message:
        return self.call(BUS, BUS_PATH, BUS, member, signature, *values)

    def read_property(self, destination: str, path: str, interface: str, name: str, signature: str) -> Optional[Reader]:
        """A reader at the value of a property, or ``None`` where it is not of ``signature``; a program that does not run is
        not started for it."""
        reader = Reader(self.call(destination, path, PROPERTIES, "Get", "ss", interface, name, flags=NO_AUTO_START).body)
        return reader if reader.signature() == signature else None


def answer(connection: Connection, message: Message) -> None:
    """Reply to a call to the stand-in: an empty reply to the calls apps make, and an error to anything else."""
    if message.kind != METHOD_CALL or message.flags & NO_REPLY_EXPECTED or SENDER not in message.fields:
        return
    fields: Dict[int, object] = {REPLY_SERIAL: message.serial, DESTINATION: message.fields[SENDER]}
    if message.fields.get(MEMBER) in ANSWERED:
        connection.send(METHOD_RETURN, fields)
        return
    fields.update({ERROR_NAME: "org.freedesktop.DBus.Error.UnknownMethod", SIGNATURE: "s"})
    connection.send(ERROR, fields, bytes(Writer().string("NonSteamApps only stands in for the global menu").data))


def stand_in(app: int, ready: int, environ: Mapping[str, str] = os.environ) -> bool:
    """Own the registrar's name until the pidfd ``app`` says the app has ended, and write to the pipe ``ready`` once it does;
    return ``False`` at once, with the pipe closed, when there is no bus or another program owns it."""
    address = session_bus(environ)
    with os.fdopen(ready, "wb", 0) as told:
        if not address:
            return False
        try:
            connection = Connection(address)
        except (OSError, *UNREADABLE):
            return False
        try:
            if uint32(connection.bus("RequestName", "su", REGISTRAR, DO_NOT_QUEUE)) != PRIMARY_OWNER:
                return False
            told.write(b"1")
            while not ended(app):
                if connection.wait(app):
                    for message in connection.messages():
                        answer(connection, message)
            return True
        except (OSError, *UNREADABLE):
            return False
        finally:
            connection.close()
