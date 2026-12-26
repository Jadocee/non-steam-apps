import contextlib
import io
import os
import re
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _paths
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
    client ``gap`` seconds later, unless systemd was told to stop it. What is left of it in its unit goes ``leftovers`` seconds
    after it closed. Without ``stops``, systemd stops nothing; with ``skips``, it takes a start on and runs nothing.
    """

    PROGRAM, SHELL = 900, 800

    def __init__(self, unit="", age=3600, closes=2.0, gap=0.0, leftovers=0.0, autostart=True, program_unit="session-3.scope", parents=None,
                 stops=True, skips=False):
        self.now, self.unit, self.leftovers = 1000.0, unit, leftovers
        self.born, self.closes, self.gap = {100: self.now - age}, closes, gap
        self.ends = {}
        self.autostart, self.stops, self.skips = autostart, stops, skips
        self.program_unit = program_unit
        self.tree = {self.PROGRAM: self.SHELL, self.SHELL: 1, 100: 1, **(parents or {})}
        self.calls, self.started_programs, self.services = [], [], []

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
        if args[0] == "stop" and self.stops:
            self.now += self.closes
            self.ends.update({pid: self.now for pid in self.born if self.alive(pid)})
        elif args[0] == "start" and self.autostart and not self.skips:
            self.born[max(self.born) + 1] = self.now
            self.unit, self.leftovers = args[-1], float("inf")
        return self.stops if args[0] == "stop" else self.autostart

    def run_apart(self, unit, command, then=""):
        self.services.append((unit, list(command), then))
        return "" if self.stops else "Failed to connect to bus"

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
                mock.patch.multiple("nonsteamapps.steamclient.systemd", succeeds=self.systemctl, run_apart=self.run_apart),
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
                self.assertIn(["start", steamclient.AUTOSTART], desk.calls)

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

    def test_on_a_desktop_that_the_autostart_leaves_out_steam_starts_in_a_unit_of_its_own_unless_game_mode_took_its_place(self):
        for unit, opened in (("app-steam-0123.scope", [self.OPEN]), ("", [self.OPEN]), (steamclient.AUTOSTART, [])):
            with self.subTest(unit), Desk(unit, skips=True)() as desk:
                with steamclient.closed("nonsteamapps update"):
                    pass
                self.assertEqual(desk.started_programs, [self.CLOSE, *opened])

    def test_a_steam_that_systemd_starts_again_is_not_waited_for_nor_started_twice(self):
        for gap in (0.0, 0.05, 1.0, 3.0):
            with self.subTest(gap=gap), Desk("steam-launcher.service", gap=gap)() as desk:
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

    def test_a_steam_that_starts_itself_afresh_in_that_minute_is_the_one_closed_a_minute_later(self):
        with Desk("steam-launcher.service", age=20)() as desk:
            again = desk.now + 11
            desk.ends[100], desk.born[150], desk.tree[150] = again - 1, again, 1
            with steamclient.closed("nonsteamapps update"):
                self.assertFalse(desk.alive(150))
            self.assertAlmostEqual(desk.ends[150] - desk.closes - again, steamclient.SHORT_SESSION, delta=0.1)
            self.assertEqual(desk.started_programs, [self.CLOSE])

    def test_a_steam_that_ended_while_the_question_was_open_is_neither_closed_nor_started(self):
        for unit in (*steamclient.SERVICES, steamclient.AUTOSTART):
            with self.subTest(unit), Desk(unit)() as desk:
                def answered(*args, **options):
                    desk.ends[100] = desk.now
                    return True

                with mock.patch("nonsteamapps.ui.confirm", side_effect=answered), steamclient.closed("nonsteamapps update"):
                    pass
                self.assertEqual((desk.started_programs, desk.calls), ([], []))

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
                steamclient.settle("nonsteamapps remove youtube")
            self.assertEqual(desk.started_programs, [])
            self.assertIn("a game that runs in it closes too", desk.questions[0])

    def test_a_terminal_that_closes_meanwhile_leaves_the_work_to_its_end(self):
        before = signal.getsignal(signal.SIGHUP)
        with Desk(steamclient.AUTOSTART)() as desk:
            with steamclient.closed("nonsteamapps update"):
                signal.raise_signal(signal.SIGHUP)
            self.assertEqual(desk.calls[-1][0], "start")
        self.assertEqual(signal.getsignal(signal.SIGHUP), before)

    def test_ctrl_c_waits_until_steam_has_started_again(self):
        before = signal.getsignal(signal.SIGINT)
        for unit in (steamclient.AUTOSTART, steamclient.FRAME_SERVICE):
            for moment in ("as it closes", "in the block", "as it starts"):
                with self.subTest(unit=unit, moment=moment), Desk(unit)() as desk:
                    pressed, done = [], []

                    def press(when, real):
                        def pressing(*args, **kwargs):
                            if moment == when and not pressed:
                                pressed.append(when)
                                signal.raise_signal(signal.SIGINT)
                            return real(*args, **kwargs)
                        return pressing

                    with mock.patch("nonsteamapps.steamclient.command", side_effect=press("as it closes", lambda: "/usr/bin/steam")), \
                            mock.patch("nonsteamapps.steamclient._count_afresh", side_effect=press("as it closes", lambda: None)), \
                            mock.patch("nonsteamapps.steamclient.start", side_effect=press("as it starts", steamclient.start)), \
                            self.assertRaises(KeyboardInterrupt), steamclient.closed("nonsteamapps update"):
                        press("in the block", lambda: None)()
                        self.assertFalse(steamclient.running())
                        done.append(True)
                    self.assertEqual((pressed, done, desk.calls[-1][0]), ([moment], [True], "start"))
                    self.assertEqual(signal.getsignal(signal.SIGINT), before)

    def test_ctrl_c_at_the_question_leaves_steam_alone(self):
        with Desk()() as desk, mock.patch("nonsteamapps.ui.confirm", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            with steamclient.closed("nonsteamapps update"):
                self.fail("the block ran")
        self.assertEqual((desk.started_programs, desk.calls), ([], []))


class SteamFrameTests(unittest.TestCase):
    """A Steam Frame's Steam, in the service that shows its headset, stays away only while the library is written."""

    STOP, START = ["stop", steamclient.FRAME_SERVICE], ["start", "--no-block", steamclient.FRAME_SERVICE]
    INSIDE = (
        ("a terminal on the headset's desktop", {"program_unit": steamclient.FRAME_SERVICE}, {"XDG_CURRENT_DESKTOP": "KDE"}),
        ("a terminal that came from the library as a Flatpak", {}, {"XDG_CURRENT_DESKTOP": "gamescope"}),
    )

    def setUp(self):
        frame = _paths.on_device("steam-frame")
        frame.__enter__()
        self.addCleanup(frame.__exit__, None, None, None)

    def test_its_service_is_stopped_and_started_and_no_other_steam_is(self):
        for restart in (True, False):
            with self.subTest(restart=restart), Desk(steamclient.FRAME_SERVICE)() as desk:
                with steamclient.closed("nonsteamapps update", restart=restart):
                    self.assertFalse(steamclient.running())
                    self.assertEqual(desk.calls, [self.STOP])
                self.assertEqual((desk.calls, desk.started_programs), ([self.STOP, self.START], []))
                self.assertTrue(steamclient.running())

    def test_it_starts_again_even_where_the_work_fails(self):
        with Desk(steamclient.FRAME_SERVICE)() as desk, self.assertRaises(OSError):
            with steamclient.closed("nonsteamapps update"):
                raise OSError("the disk is full")
        self.assertEqual(desk.calls, [self.STOP, self.START])

    def test_where_systemd_does_not_stop_it_steam_is_asked_to_close(self):
        with Desk(steamclient.FRAME_SERVICE, stops=False)() as desk:
            with steamclient.closed("nonsteamapps update"):
                pass
            self.assertEqual((desk.started_programs, desk.calls), ([SteamClosedTests.CLOSE], [self.STOP, self.START]))

    def test_the_steam_command_never_starts_it(self):
        for unit in (steamclient.FRAME_SERVICE, steamclient.AUTOSTART, "app-steam-0123.scope"):
            with self.subTest(unit), Desk(unit, autostart=False)() as desk:
                with steamclient.closed("nonsteamapps update"):
                    pass
                self.assertNotIn(SteamClosedTests.OPEN, desk.started_programs)
                self.assertIn("restart the headset", desk.errors.getvalue())

    def test_inside_steam_a_service_does_the_work_from_its_start(self):
        for name, options, environ in self.INSIDE:
            with self.subTest(name), Desk(steamclient.FRAME_SERVICE, **options)(environ={**environ, "HOME": "/home/steamos"}) as desk:
                steamclient.refuse_inside("nonsteamapps remove youtube")
                self.assertTrue(steamclient.hands_over())
                with self.assertRaises(steamclient.HandedOver), steamclient.closed("~/.local/share/nonsteamapps/bin/nonsteamapps remove youtube"):
                    self.fail("the block ran")
                self.assertEqual(desk.services, [
                    (steamclient.LIBRARY_SERVICE, ["/home/steamos/.local/share/nonsteamapps/bin/nonsteamapps", "remove", "youtube", "--yes"],
                     steamclient.FRAME_SERVICE)
                ])
                self.assertEqual((desk.calls, desk.started_programs), ([], []))
                self.assertIn("this window and a game that runs in it close too", desk.questions[0])

    def test_a_second_command_meanwhile_is_told_that_the_first_is_still_at_work(self):
        name, options, environ = self.INSIDE[0]
        at_work = mock.patch.multiple(steamclient.systemd, run_apart=lambda *args: f"Unit {steamclient.LIBRARY_SERVICE} was already loaded",
                                      succeeds=lambda *args: args == ("is-active", "--quiet", steamclient.LIBRARY_SERVICE))
        with Desk(steamclient.FRAME_SERVICE, **options)(environ=environ), at_work, \
                self.assertRaisesRegex(ui.Abort, "^An earlier command is still at work, .* run: nonsteamapps steam add$"):
            steamclient.settle("nonsteamapps steam add")

    def test_steam_starts_again_in_its_own_unit_however_that_service_ends(self):
        for unit, then in ((steamclient.AUTOSTART, steamclient.AUTOSTART), ("app-steam-0123.scope", ""), ("", "")):
            with self.subTest(unit), Desk(unit, parents={Desk.SHELL: 100})(environ={"XDG_CURRENT_DESKTOP": "KDE"}) as desk:
                with self.assertRaises(steamclient.HandedOver):
                    steamclient.settle("nonsteamapps steam add")
                self.assertEqual([service[2] for service in desk.services], [then])

    def test_the_count_of_steamvrs_failed_starts_is_at_zero_as_its_steam_stops_and_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            count = Path(tmp) / str(os.getuid()) / steamclient.FAILED_STARTS
            count.parent.mkdir()
            for unit, left in ((steamclient.FRAME_SERVICE, ["", ""]), (steamclient.AUTOSTART, ["frog:glasses:frog:glasses:"] * 2)):
                with self.subTest(unit), Desk(unit)() as desk, mock.patch.object(steamclient.systemd, "RUNTIME", Path(tmp)):
                    seen, systemctl = [], desk.systemctl

                    def succeeds(*args):
                        if args[0] in ("stop", "start"):
                            seen.append(count.read_text())
                            count.write_text("frog:glasses:" * 2)
                        return systemctl(*args)

                    count.write_text("frog:glasses:" * 2)
                    with mock.patch.object(steamclient.systemd, "succeeds", succeeds), steamclient.closed("nonsteamapps update"):
                        pass
                    self.assertEqual(seen, left if unit == steamclient.FRAME_SERVICE else left[:1])
            count.unlink()
            with Desk(steamclient.FRAME_SERVICE)(), mock.patch.object(steamclient.systemd, "RUNTIME", Path(tmp)), steamclient.closed("nonsteamapps update"):
                pass
            self.assertFalse(count.exists())

    def test_a_headset_this_version_does_not_know_is_handled_by_the_service_its_steam_runs_in(self):
        name, options, environ = self.INSIDE[0]
        with _paths.on_device("arm64-pc"):
            with Desk(steamclient.FRAME_SERVICE, **options)(environ=environ) as desk:
                steamclient.refuse_inside("nonsteamapps steam add")
                with self.assertRaises(steamclient.HandedOver):
                    steamclient.settle("nonsteamapps steam add")
                self.assertEqual(len(desk.services), 1)
            with Desk(steamclient.AUTOSTART, autostart=False)() as desk:
                with steamclient.closed("nonsteamapps update"):
                    pass
                self.assertNotIn(SteamClosedTests.OPEN, desk.started_programs)
                self.assertIn("Steam could not be started again; restart the device", desk.errors.getvalue())

    def test_that_service_is_not_inside_steam(self):
        with Desk(steamclient.FRAME_SERVICE, program_unit=steamclient.LIBRARY_SERVICE)(environ={"XDG_CURRENT_DESKTOP": "gamescope"}) as desk:
            self.assertTrue(steamclient.handed_over())
            with steamclient.closed("nonsteamapps steam add"):
                pass
            self.assertEqual((desk.calls, desk.services), ([self.STOP, self.START], []))

    def test_a_no_hands_nothing_over_and_ssh_is_named_where_nothing_can(self):
        name, options, environ = self.INSIDE[0]
        with Desk(steamclient.FRAME_SERVICE, **options)(answer=False, environ=environ) as desk:
            with self.assertRaisesRegex(ui.Abort, "Steam was left running"):
                steamclient.settle("nonsteamapps steam add")
            self.assertEqual(desk.services, [])
        with Desk(steamclient.FRAME_SERVICE, stops=False, **options)(environ=environ) as desk:
            with self.assertRaisesRegex(ui.Abort, r"\(Failed to connect to bus\)\. Connect over SSH, then run: nonsteamapps steam add$"):
                steamclient.settle("nonsteamapps steam add")
            self.assertNotIn(self.STOP, desk.calls)


class InsideSteamTests(unittest.TestCase):
    def test_a_program_that_runs_inside_steam_does_not_close_it(self):
        inside = (
            ("a terminal from the library, in Game Mode", {}, {"XDG_CURRENT_DESKTOP": "gamescope"}),
            ("a desktop Steam shows", {"parents": {Desk.SHELL: 100}}, {"XDG_CURRENT_DESKTOP": "KDE", "GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}),
            ("a process in Steam's own service", {"program_unit": "steam-launcher.service"}, {"XDG_CURRENT_DESKTOP": "KDE"}),
        )
        for name, options, environ in inside:
            with self.subTest(name), Desk("steam-launcher.service", **options)(environ=environ) as desk:
                with self.assertRaisesRegex(ui.Abort, "^This terminal runs inside Steam.* Switch to Desktop.* run: nonsteamapps update$"):
                    steamclient.settle("nonsteamapps update")
                self.assertEqual((desk.questions, desk.started_programs), ([], []))

    def test_a_desktop_of_its_own_and_ssh_may_close_steam(self):
        for environ in ({}, {"XDG_CURRENT_DESKTOP": "KDE", "GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}):
            with self.subTest(environ), Desk(steamclient.AUTOSTART)(environ=environ):
                self.assertTrue(steamclient.settle("nonsteamapps update"))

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


class AgreedTests(unittest.TestCase):
    """A question before the downloads whether Steam may close at the end."""

    def test_it_is_asked_only_while_steam_runs(self):
        with Desk()(answer=True) as desk:
            self.assertIs(steamclient.may_close(), True)
            self.assertEqual(desk.questions, ["Steam must close at the end to update its library, and a game that runs in it closes too. May it close then?"])
            self.assertIs(steamclient.may_close("once the apps are installed, and again once Eden-NX2 is built,"), True)
            self.assertIn("Steam must close once the apps are installed, and again once Eden-NX2 is built, to update its library", desk.questions[1])
        with Desk()(answer=False):
            self.assertIs(steamclient.may_close(), False)
        desk = Desk()
        desk.born.clear()
        with desk():
            self.assertIsNone(steamclient.may_close())
            self.assertEqual(desk.questions, [])

    def test_a_yes_closes_steam_without_asking_again_unless_a_game_runs_by_then(self):
        for game, asked in ((False, 0), (True, 1)):
            with self.subTest(game=game), Desk()(answer=True) as desk, mock.patch("nonsteamapps.steamclient.game_running", return_value=game):
                with steamclient.closed("nonsteamapps install", agreed=True):
                    self.assertFalse(steamclient.running())
                self.assertEqual(len(desk.questions), asked)

    def test_a_no_leaves_steam_running_without_asking_again(self):
        with Desk()(answer=True) as desk:
            with self.assertRaisesRegex(ui.Abort, "Steam was left running.* run: nonsteamapps steam add$"):
                steamclient.settle("nonsteamapps steam add", agreed=False)
            self.assertEqual((desk.questions, desk.started_programs), ([], []))

    def test_a_game_is_known_by_steams_own_process_above_it(self):
        lines = {7: ["/home/deck/.local/share/Steam/ubuntu12_32/reaper", "SteamLaunch", "AppId=620", "--", "portal2"], 8: ["reaper", "--other"]}
        for pids, above, wanted in (([], 1, False), ([8], 1, False), ([7, 8], 1, True), ([7, 8], 7, False)):
            processes = mock.patch.multiple("nonsteamapps.proctree", named=lambda name: pids if name == "reaper" else [],
                                            command_line=lines.get, parents=lambda: {os.getpid(): above})
            with self.subTest(pids=pids, above=above), processes:
                self.assertEqual(steamclient.game_running(), wanted)


class SteamStopTests(unittest.TestCase):
    def test_without_a_terminal_steam_is_closed_only_when_told_to(self):
        with mock.patch("nonsteamapps.steamclient.clients", return_value={4242: "1"}), \
                mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=False), \
                mock.patch("nonsteamapps.ui.open", side_effect=OSError("no terminal"), create=True), \
                mock.patch("nonsteamapps.steamclient._detach") as detach, \
                mock.patch.object(steamclient.ui, "assume_yes", False):
            with self.assertRaises(steamclient.ui.Abort) as raised:
                steamclient.settle("nonsteamapps update")
        self.assertIn("Steam was left running", str(raised.exception))
        detach.assert_not_called()
        with mock.patch("nonsteamapps.steamclient.clients", return_value={4242: "1"}), \
                mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=False), \
                mock.patch("nonsteamapps.steamclient.command", return_value="/usr/bin/steam"), \
                mock.patch("nonsteamapps.steamclient._detach") as detach, \
                mock.patch("nonsteamapps.proctree.started", side_effect=["1", None]), \
                mock.patch("nonsteamapps.proctree.unit", return_value=""), \
                mock.patch("nonsteamapps.steamclient.ui.log"), \
                mock.patch.object(steamclient.ui, "assume_yes", True):
            self.assertTrue(steamclient.settle("nonsteamapps update"))
            self.assertEqual(steamclient.stop("nonsteamapps update"), "")
        detach.assert_called_once_with(["/usr/bin/steam", "-shutdown"])
