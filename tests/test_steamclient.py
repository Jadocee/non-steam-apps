import contextlib
import io
import os
import re
import subprocess
import unittest
from unittest import mock

import _paths  # noqa: F401
from nonsteamapps import steamclient, ui

OVERLAY_32 = "/home/deck/.local/share/Steam/ubuntu12_32/gameoverlayrenderer.so"
OVERLAY_64 = "/home/deck/.local/share/Steam/ubuntu12_64/gameoverlayrenderer.so"
RUNTIME = "/home/deck/.local/share/Steam/ubuntu12_32/steam-runtime/usr/lib/x86_64-linux-gnu"
COMMANDS = {"steam": "/usr/bin/steam", "systemd-run": "/usr/bin/systemd-run"}
XDG_DESKTOP_PORTAL_SCOPE = re.compile(r"^app-(?:[A-Za-z0-9]+-)?(.+?)(?:-[A-Za-z0-9]*)(?:\.scope|\.slice)$")


class SteamEnvironmentTests(unittest.TestCase):
    def test_steams_overlay_and_runtime_paths_are_removed(self):
        environ = {
            "LD_PRELOAD": f"{OVERLAY_32}:{OVERLAY_64} /usr/lib/mangohud/libMangoHud.so",
            "LD_LIBRARY_PATH": RUNTIME,
            "SYSTEM_LD_LIBRARY_PATH": "",
            "PATH": "/home/deck/.local/share/Steam/ubuntu12_32/steam-runtime/usr/bin:/usr/bin",
            "SYSTEM_PATH": "/usr/local/bin:/usr/bin",
        }
        self.assertTrue(steamclient.leave_steam_environment(environ))
        self.assertEqual(
            environ,
            {
                "LD_PRELOAD": "/usr/lib/mangohud/libMangoHud.so",
                "SYSTEM_LD_LIBRARY_PATH": "",
                "PATH": "/usr/local/bin:/usr/bin",
                "SYSTEM_PATH": "/usr/local/bin:/usr/bin",
            },
        )

    def test_a_proton_prefix_from_steam_is_dropped(self):
        environ = {"STEAM_COMPAT_DATA_PATH": "/home/deck/.local/share/Steam/steamapps/compatdata/1245620", "PATH": "/usr/bin"}
        self.assertTrue(steamclient.leave_steam_environment(environ))
        self.assertEqual(environ, {"PATH": "/usr/bin"})

    def test_the_systems_own_library_path_comes_back(self):
        environ = {"LD_PRELOAD": OVERLAY_64, "LD_LIBRARY_PATH": f"{RUNTIME}:/opt/lib", "SYSTEM_LD_LIBRARY_PATH": "/opt/lib"}
        self.assertTrue(steamclient.leave_steam_environment(environ))
        self.assertEqual(environ, {"LD_LIBRARY_PATH": "/opt/lib", "SYSTEM_LD_LIBRARY_PATH": "/opt/lib"})

    def test_outside_steam_nothing_changes(self):
        environ = {"LD_LIBRARY_PATH": "/opt/lib", "PATH": "/usr/bin"}
        self.assertFalse(steamclient.leave_steam_environment(environ))
        self.assertEqual(environ, {"LD_LIBRARY_PATH": "/opt/lib", "PATH": "/usr/bin"})


class SteamStartTests(unittest.TestCase):
    def start(self, commands=COMMANDS, probe=0):
        outcome = probe if isinstance(probe, BaseException) else subprocess.CompletedProcess([], probe)
        with mock.patch("nonsteamapps.steamclient.shutil.which", side_effect=commands.get), \
                mock.patch("nonsteamapps.steamclient.subprocess.run", side_effect=[outcome]) as run, \
                mock.patch("nonsteamapps.steamclient.subprocess.Popen") as popen, \
                mock.patch("nonsteamapps.steamclient.systemd.succeeds", return_value=False), \
                mock.patch("nonsteamapps.steamclient.ui.log"):
            steamclient.start()
        popen.assert_called_once()
        return run, popen.call_args

    def test_steam_starts_in_its_own_unit_which_portals_identify_as_steam(self):
        run, call = self.start()
        self.assertEqual(run.call_args.args[0], ["/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--", "true"])
        args = call.args[0]
        unit = args[4].partition("--unit=")[2]
        self.assertEqual(
            args[:4] + args[5:],
            ["/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--slice=app.slice", "--", "/usr/bin/steam", "-silent"],
        )
        self.assertRegex(unit, r"^app-steam-[0-9a-f]{32}\.scope$")
        self.assertEqual(XDG_DESKTOP_PORTAL_SCOPE.match(unit).group(1), "steam")
        self.assertEqual(XDG_DESKTOP_PORTAL_SCOPE.match("app-org.kde.konsole-2a1d6e0f.scope").group(1), "org.kde.konsole")
        self.assertTrue(call.kwargs["start_new_session"])

    def test_without_a_user_service_manager_steam_starts_directly(self):
        for commands, probe in (
            ({"steam": "/usr/bin/steam"}, 0),
            (COMMANDS, 1),
            (COMMANDS, subprocess.TimeoutExpired("systemd-run", steamclient.UNIT_TIMEOUT)),
            (COMMANDS, OSError("systemd-run")),
        ):
            with self.subTest(commands=sorted(commands), probe=probe):
                _, call = self.start(commands, probe)
                self.assertEqual(call.args[0], ["/usr/bin/steam", "-silent"])

    def test_each_start_gets_a_unit_of_its_own(self):
        units = set()
        for _ in range(2):
            _, call = self.start()
            units.add(call.args[0][4])
        self.assertEqual(len(units), 2)


class Desk:
    """A Steam client in a unit of the user's service manager, both stand-ins on a clock of their own.

    Steam closes ``closes`` seconds after it is told to; where it ran in one of SteamOS's services, that service starts the next
    client ``gap`` seconds later. What is left of it in its unit goes ``leftovers`` seconds after it closed.
    """

    PROGRAM, SHELL = 900, 800

    def __init__(self, unit="", age=3600, closes=2.0, gap=0.0, leftovers=0.0, autostart=True, program_unit="session-3.scope", parents=None):
        self.now, self.unit, self.leftovers = 1000.0, unit, leftovers
        self.born, self.closes, self.gap = {100: self.now - age}, closes, gap
        self.ends = {}
        self.autostart = autostart
        self.program_unit = program_unit
        self.tree = {self.PROGRAM: self.SHELL, self.SHELL: 1, 100: 1, **(parents or {})}
        self.calls, self.started_programs = [], []

    def sleep(self, seconds):
        self.now += seconds

    def alive(self, pid):
        return pid in self.born and self.born[pid] <= self.now < self.ends.get(pid, float("inf"))

    def detach(self, args):
        self.started_programs.append(list(args))
        if list(args)[-1] == "-shutdown":
            for pid in [pid for pid in self.born if self.alive(pid)]:
                self.ends[pid] = self.now + self.closes
                if self.unit in steamclient.SERVICES:
                    self.born[pid + 100] = self.ends[pid] + self.gap

    def systemctl(self, *args):
        self.calls.append(list(args))
        if args[0] == "is-active":
            return self.autostart and self.unit == args[-1] and self.now < max(self.ends.values(), default=float("inf")) + self.leftovers
        return self.autostart

    def program(self):
        return self.PROGRAM

    @contextlib.contextmanager
    def __call__(self, answer=True, environ=None):
        self.errors, self.questions = io.StringIO(), []

        def confirm(question, default=False, unattended=None):
            self.questions.append(question)
            return answer

        with contextlib.ExitStack() as stack:
            for patch in (
                mock.patch.multiple("nonsteamapps.proctree", named=lambda name: [pid for pid in self.born if self.alive(pid)],
                                    started=lambda pid: str(self.born[pid]) if self.alive(pid) else None, parents=lambda: self.tree,
                                    age=lambda pid: self.now - self.born[pid] if self.alive(pid) else 0.0,
                                    unit=lambda pid: self.program_unit if pid == self.PROGRAM else self.unit),
                mock.patch("nonsteamapps.steamclient.os.getpid", return_value=self.PROGRAM),
                mock.patch.multiple("nonsteamapps.steamclient.time", sleep=self.sleep, monotonic=lambda: self.now),
                mock.patch("nonsteamapps.steamclient.systemd.succeeds", side_effect=self.systemctl),
                mock.patch("nonsteamapps.steamclient.command", return_value="/usr/bin/steam"),
                mock.patch("nonsteamapps.steamclient._systemd_run", return_value=None),
                mock.patch("nonsteamapps.steamclient._detach", side_effect=self.detach),
                mock.patch("nonsteamapps.ui.confirm", side_effect=confirm),
                mock.patch.dict(os.environ, environ or {}, clear=True),
                contextlib.redirect_stderr(self.errors),
            ):
                stack.enter_context(patch)
            yield self


class SteamClosedTests(unittest.TestCase):
    CLOSE, OPEN = ["/usr/bin/steam", "-shutdown"], ["/usr/bin/steam", "-silent"]

    def test_in_desktop_mode_steam_starts_again_in_the_unit_that_ends_with_the_desktop(self):
        for unit in (steamclient.AUTOSTART, "app-steam@0123456789abcdef.service", "app-steam-0123456789abcdef.scope"):
            with self.subTest(unit), Desk(unit)({"XDG_CURRENT_DESKTOP": "KDE"}) as desk:
                with steamclient.closed("nonsteamapps update"):
                    self.assertFalse(steamclient.running())
                self.assertEqual(desk.started_programs, [self.CLOSE])
                self.assertEqual(desk.calls[-1], ["start", "--no-block", steamclient.AUTOSTART])

    def test_the_unit_starts_again_only_once_what_is_left_in_it_has_ended(self):
        with Desk(steamclient.AUTOSTART, leftovers=4.0)() as desk:
            with steamclient.closed("nonsteamapps update"):
                closed = desk.now
            self.assertEqual(desk.calls[-1][0], "start")
            self.assertAlmostEqual(desk.now - closed, 4.0, delta=0.6)
        with Desk(steamclient.AUTOSTART, leftovers=3600)() as desk:
            with steamclient.closed("nonsteamapps update"):
                pass
            self.assertNotIn("start", [call[0] for call in desk.calls])
            self.assertEqual(desk.started_programs, [self.CLOSE, self.OPEN])

    def test_where_steam_has_no_autostart_it_starts_in_a_unit_of_its_own(self):
        with Desk("app-steam-0123.scope", autostart=False)() as desk:
            with steamclient.closed("nonsteamapps update"):
                pass
            self.assertEqual(desk.started_programs, [self.CLOSE, self.OPEN])

    def test_a_steam_that_systemd_starts_again_is_not_waited_for_nor_started_twice(self):
        for unit in steamclient.SERVICES:
            for gap in (0.0, 0.05, 1.0, 3.0):
                with self.subTest(unit=unit, gap=gap), Desk(unit, gap=gap)() as desk:
                    before = desk.now
                    with steamclient.closed("nonsteamapps update"):
                        self.assertAlmostEqual(desk.now - before, desk.closes, delta=0.2)
                    self.assertEqual((desk.started_programs, desk.calls), ([self.CLOSE], []))

    def test_a_service_of_steams_that_has_only_just_started_is_closed_once_a_minute_has_passed(self):
        with Desk("steam-launcher.service", age=20)() as desk:
            before = desk.now
            with steamclient.closed("nonsteamapps update"):
                self.assertAlmostEqual(desk.now - before, 40 + desk.closes, delta=0.2)
            self.assertIn("it closes in 40 seconds", desk.errors.getvalue())
        with Desk(steamclient.AUTOSTART, age=20)() as desk:
            before = desk.now
            with steamclient.closed("nonsteamapps update"):
                self.assertAlmostEqual(desk.now - before, desk.closes, delta=0.2)

    def test_left_closed_when_asked(self):
        with Desk(steamclient.AUTOSTART)() as desk:
            with steamclient.closed("nonsteamapps update", restart=False):
                pass
            self.assertEqual((desk.started_programs, desk.calls), ([self.CLOSE], []))

    def test_a_steam_that_does_not_run_is_neither_closed_nor_started(self):
        desk = Desk()
        desk.born.clear()
        with desk():
            with steamclient.closed("nonsteamapps update"):
                pass
            self.assertEqual((desk.started_programs, desk.calls, desk.questions), ([], [], []))

    def test_a_steam_that_does_not_close_leaves_the_library_alone(self):
        with Desk(closes=3600)(), self.assertRaisesRegex(ui.Abort, "did not close within 90 seconds.* run: nonsteamapps steam add youtube"):
            with steamclient.closed("nonsteamapps steam add youtube"):
                self.fail("the block ran")

    def test_a_no_leaves_steam_running_and_names_the_command_for_later(self):
        with Desk()(answer=False) as desk:
            with self.assertRaisesRegex(ui.Abort, "Steam was left running.* run: nonsteamapps remove youtube$"):
                steamclient.stop("nonsteamapps remove youtube")
            self.assertEqual(desk.started_programs, [])
            self.assertIn("a game that runs in it closes too", desk.questions[0])


class InsideSteamTests(unittest.TestCase):
    def test_a_program_that_runs_inside_steam_does_not_close_it(self):
        inside = (
            ("a terminal from the library, in Game Mode", {}, {"XDG_CURRENT_DESKTOP": "gamescope"}),
            ("a desktop Steam shows", {"parents": {Desk.SHELL: 100}}, {"XDG_CURRENT_DESKTOP": "KDE", "GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}),
            ("a process in Steam's own service", {"program_unit": "steam.service"}, {"XDG_CURRENT_DESKTOP": "KDE"}),
        )
        for name, options, environ in inside:
            with self.subTest(name), Desk("steam.service", **options)(environ=environ) as desk:
                with self.assertRaisesRegex(ui.Abort, "^This terminal runs inside Steam.* Switch to Desktop.* run: nonsteamapps update$"):
                    steamclient.stop("nonsteamapps update")
                self.assertEqual((desk.questions, desk.started_programs), ([], []))

    def test_a_desktop_of_its_own_and_ssh_may_close_steam(self):
        for environ in ({}, {"XDG_CURRENT_DESKTOP": "KDE", "GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}):
            with self.subTest(environ), Desk(steamclient.AUTOSTART)(environ=environ):
                self.assertEqual(steamclient.stop("nonsteamapps update"), steamclient.AUTOSTART)

    def test_inside_steam_only_counts_while_steam_runs(self):
        desk = Desk()
        desk.born.clear()
        with desk(environ={"XDG_CURRENT_DESKTOP": "gamescope"}):
            steamclient.refuse_inside("nonsteamapps update")

    def test_the_sessions_desktop_decides_whether_this_is_game_mode(self):
        for environ, wanted in (({"XDG_CURRENT_DESKTOP": "gamescope"}, True), ({"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}, True),
                                ({"XDG_CURRENT_DESKTOP": "KDE", "GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}, False),
                                ({"XDG_CURRENT_DESKTOP": "KDE"}, False), ({}, False)):
            with self.subTest(environ), mock.patch.dict(os.environ, environ, clear=True):
                self.assertEqual(steamclient.in_game_mode(), wanted)


class SteamStopTests(unittest.TestCase):
    def test_without_a_terminal_steam_is_closed_only_when_told_to(self):
        with mock.patch("nonsteamapps.steamclient.clients", return_value={4242: "1"}), \
                mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=False), \
                mock.patch("nonsteamapps.ui.open", side_effect=OSError("no terminal"), create=True), \
                mock.patch("nonsteamapps.steamclient._detach") as detach, \
                mock.patch.object(steamclient.ui, "assume_yes", False):
            with self.assertRaises(steamclient.ui.Abort) as raised:
                steamclient.stop("nonsteamapps update")
        self.assertIn("Steam was left running", str(raised.exception))
        detach.assert_not_called()
        with mock.patch("nonsteamapps.steamclient.clients", return_value={4242: "1"}), \
                mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=False), \
                mock.patch("nonsteamapps.steamclient.command", return_value="/usr/bin/steam"), \
                mock.patch("nonsteamapps.steamclient._detach") as detach, \
                mock.patch("nonsteamapps.proctree.started", return_value=None), \
                mock.patch("nonsteamapps.proctree.unit", return_value=""), \
                mock.patch("nonsteamapps.steamclient.ui.log"), \
                mock.patch.object(steamclient.ui, "assume_yes", True):
            self.assertEqual(steamclient.stop("nonsteamapps update"), "")
        detach.assert_called_once_with(["/usr/bin/steam", "-shutdown"])


if __name__ == "__main__":
    unittest.main()
