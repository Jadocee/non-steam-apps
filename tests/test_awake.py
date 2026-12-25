import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _fakes
from nonsteamapps import appmenu, awake


class PowerManagement(_fakes.BusService):
    """KDE's power management, or one that takes no request."""

    def __init__(self, address, takes=True):
        super().__init__(address, awake.SERVICE)
        self.takes, self.asked = takes, []

    def answer(self, call):
        reader = appmenu.Reader(call.body)
        self.asked.append((call.fields[appmenu.PATH], call.fields[appmenu.MEMBER], reader.string(), reader.string(), call.fields[appmenu.SENDER]))
        self.reply(call, "u", bytes(appmenu.Writer().uint32(1).data)) if self.takes else self.refuse(call)


class AwakeTests(unittest.TestCase):
    def setUp(self):
        self.address = _fakes.bus(self, Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": f"unix:path={self.address}"}))

    def serve(self, **options):
        service = PowerManagement(self.address, **options)
        service.start()
        self.addCleanup(service.stop)
        return service

    def names(self):
        connection = appmenu.Connection(self.address)
        self.addCleanup(connection.close)
        return appmenu.Reader(connection.bus("ListNames").body).strings()

    def test_the_request_lasts_as_long_as_the_work(self):
        service = self.serve()
        with awake.awake("Installing apps"):
            path, member, program, why, client = service.asked[0]
            self.assertEqual((path, member, program, why), (awake.PATH, "Inhibit", "NonSteamApps", "Installing apps"))
            self.assertIn(client, self.names())
        self.assertNotIn(client, self.names())

    def test_the_work_goes_on_where_no_request_is_taken(self):
        ran = []
        with awake.awake("Installing apps"):
            ran.append("no power management")
        self.serve(takes=False)
        with awake.awake("Installing apps"):
            ran.append("refused")
        with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/nowhere"}), awake.awake("Installing apps"):
            ran.append("no bus")
        self.assertEqual(len(ran), 3)


if __name__ == "__main__":
    unittest.main()
