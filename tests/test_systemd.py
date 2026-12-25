import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _paths  # noqa: F401
from nonsteamapps import systemd

STAND_IN = """#!{python}
import json, os, sys
with open(os.environ["CALLS"], "a", encoding="utf-8") as handle:
    bus = [os.environ.get(name) for name in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")]
    handle.write(json.dumps([os.path.basename(sys.argv[0]), sys.argv[1:], *bus, os.getsid(0) == os.getpid()]) + "\\n")
sys.stderr.write(os.environ.get("SAYS", ""))
sys.exit(int(os.environ.get("ENDS", "0")))
"""


class SystemdTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = tmp
        self.runtime = self.folder / "run" / str(os.getuid())
        (self.runtime / "systemd").mkdir(parents=True)
        for name in ("systemctl", "systemd-run"):
            (self.folder / name).write_text(STAND_IN.format(python=sys.executable), encoding="utf-8")
            (self.folder / name).chmod(0o755)
        environ = {"PATH": str(self.folder), "CALLS": str(self.folder / "calls"), "XDG_RUNTIME_DIR": str(self.runtime / "nested_plasma"),
                   "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/dbus-nested"}
        for patch in (mock.patch.dict(os.environ, environ, clear=True), mock.patch.object(systemd, "RUNTIME", self.folder / "run")):
            self.enterContext(patch)

    def listen(self):
        manager = socket.socket(socket.AF_UNIX)
        self.addCleanup(manager.close)
        manager.bind(str(self.runtime / "systemd" / "private"))

    def calls(self):
        return [json.loads(line) for line in (self.folder / "calls").read_text(encoding="utf-8").splitlines()]

    def test_a_desktop_inside_steam_reaches_the_users_own_manager(self):
        self.listen()
        self.assertTrue(systemd.succeeds("is-active", "steam.service"))
        self.assertEqual([call[:4] for call in self.calls()],
                         [["systemctl", ["--user", "is-active", "steam.service"], str(self.runtime), f"unix:path={self.runtime / 'bus'}"]])

    def test_without_that_manager_and_in_a_session_of_its_own_nothing_changes(self):
        systemd.systemctl("daemon-reload")
        self.listen()
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.runtime)}):
            systemd.systemctl("daemon-reload")
        self.assertEqual([call[2:4] for call in self.calls()], [[str(self.runtime / "nested_plasma"), "unix:path=/tmp/dbus-nested"],
                                                               [str(self.runtime), "unix:path=/tmp/dbus-nested"]])

    def test_a_terminal_that_ends_stops_no_command_of_systemds_halfway(self):
        systemd.systemctl("stop", "steam.service")
        systemd.run_apart("a.service", ["true"])
        self.assertEqual([call[-1] for call in self.calls()], [True, True])

    def test_a_service_of_its_own_gets_the_command_and_the_folders_of_the_data(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/data/settings"}):
            self.assertEqual(systemd.run_apart("nonsteamapps-library.service", ["/bin/nonsteamapps", "steam", "add", "--yes"]), "")
        self.assertEqual(self.calls()[0][:2], ["systemd-run", ["--user", "--collect", "--quiet", "--unit=nonsteamapps-library.service",
                                                               "--setenv=XDG_CONFIG_HOME=/data/settings", "--", "/bin/nonsteamapps", "steam", "add", "--yes"]])

    def test_a_unit_starts_once_that_service_has_ended_whichever_way(self):
        self.assertEqual(systemd.run_apart("a.service", ["true"], "steam.service"), "")
        self.assertEqual(self.calls()[0][1], ["--user", "--collect", "--quiet", "--unit=a.service",
                                              "--property=ExecStopPost=systemctl --user start --no-block steam.service", "--", "true"])

    def test_why_it_could_not_start_is_told(self):
        with mock.patch.dict(os.environ, {"ENDS": "1", "SAYS": "Failed to connect to user scope bus\n"}):
            self.assertEqual(systemd.run_apart("a.service", ["true"]), "Failed to connect to user scope bus")
        with mock.patch.dict(os.environ, {"ENDS": "3"}):
            self.assertEqual(systemd.run_apart("a.service", ["true"]), "exit status 3")
        with mock.patch.dict(os.environ, {"PATH": str(self.folder / "nothing")}):
            self.assertIn("No such file", systemd.run_apart("a.service", ["true"]))
