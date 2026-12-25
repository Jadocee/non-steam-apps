import os
import struct
import tempfile
import threading
import unittest
from pathlib import Path

import _fakes
from nonsteamapps import appmenu

MENU_PATH = "/com/canonical/menu/4200001"


class WireTests(unittest.TestCase):
    def test_a_message_reads_back_as_it_was_written(self):
        body = bytes(appmenu.Writer().uint32(0x4200001).string(MENU_PATH).data)
        fields = {appmenu.PATH: "/com/canonical/AppMenu/Registrar", appmenu.INTERFACE: appmenu.REGISTRAR, appmenu.MEMBER: "RegisterWindow",
                  appmenu.DESTINATION: appmenu.REGISTRAR, appmenu.SIGNATURE: "uo", appmenu.REPLY_SERIAL: 9}
        data = appmenu.encode(appmenu.METHOD_CALL, 7, fields, body, appmenu.NO_REPLY_EXPECTED)
        self.assertEqual(len(data) % 8, len(body) % 8)
        message = appmenu.decode(data + b"next")
        self.assertEqual((message.kind, message.flags, message.serial, message.fields, message.body),
                         (appmenu.METHOD_CALL, appmenu.NO_REPLY_EXPECTED, 7, fields, body))
        self.assertEqual(appmenu.size(data + b"next"), len(data))
        self.assertEqual(appmenu.uint32(message), 0x4200001)
        self.assertIsNone(appmenu.decode(data[:-1]))
        self.assertIsNone(appmenu.decode(data[:15]))

    def test_anything_else_is_refused(self):
        with self.assertRaises(ValueError):
            appmenu.size(b"GET / HTTP/1.1\r\n\r\n")
        with self.assertRaises(ValueError):
            appmenu.size(b"l\x01\x00\x01" + struct.pack("<III", appmenu.MAX_MESSAGE, 1, 0))

    def test_the_session_bus_is_found_from_its_address(self):
        cases = (
            ({"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus"}, "/run/user/1000/bus"),
            ({"DBUS_SESSION_BUS_ADDRESS": "tcp:host=localhost,port=1;unix:abstract=/tmp/dbus-a%2Cb,guid=1f"}, "\0/tmp/dbus-a,b"),
            ({"DBUS_SESSION_BUS_ADDRESS": "tcp:host=localhost,port=1", "XDG_RUNTIME_DIR": "/run/user/1001"}, "/run/user/1001/bus"),
            ({}, None),
        )
        for environ, expected in cases:
            with self.subTest(environ=environ):
                self.assertEqual(appmenu.session_bus(environ), expected)

    def test_without_a_bus_nothing_is_done(self):
        for environ in ({"DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent/bus"}, {}):
            reader, writer = os.pipe()
            self.assertFalse(appmenu.stand_in(-1, writer, environ))
            self.assertEqual(os.read(reader, 1), b"")
            os.close(reader)


class BusTests(unittest.TestCase):
    def setUp(self):
        address = _fakes.bus(self, Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.environ = {"DBUS_SESSION_BUS_ADDRESS": f"unix:path={address}"}
        self.client = appmenu.Connection(address)
        self.addCleanup(self.client.close)

    def owner(self):
        return self.client.bus("GetNameOwner", "s", appmenu.REGISTRAR)

    def let_go(self):
        try:
            return not self.owner()
        except OSError:
            return True

    def registrar(self, member, signature, *values):
        return self.client.call(appmenu.REGISTRAR, "/com/canonical/AppMenu/Registrar", appmenu.REGISTRAR, member, signature, *values)

    def test_the_stand_in_owns_the_name_answers_apps_and_lets_go_when_told(self):
        result = []
        app = _fakes.Pipe(self)
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        thread = threading.Thread(target=lambda: result.append(appmenu.stand_in(app.reader, writer, self.environ)))
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(app.end)
        self.assertEqual(os.read(reader, 1), b"1")
        self.assertEqual(self.owner().kind, appmenu.METHOD_RETURN)
        reply = self.registrar("RegisterWindow", "uo", 0x4200001, MENU_PATH)
        self.assertEqual((reply.kind, reply.body), (appmenu.METHOD_RETURN, b""))
        self.assertEqual(self.registrar("UnregisterWindow", "u", 0x4200001).kind, appmenu.METHOD_RETURN)
        with self.assertRaises(OSError):
            self.registrar("GetMenuForWindow", "u", 0x4200001)
        self.assertFalse(appmenu.stand_in(-1, os.open(os.devnull, os.O_WRONLY), self.environ))
        app.end()
        thread.join(10)
        self.assertEqual(result, [True])
        with self.assertRaises(OSError):
            self.owner()
