import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _fakes
from _fakes import ALPHA, BETA
from nonsteamapps import presence

LOCALCONFIG = '"UserLocalConfigStore"\n{\n\t"friends"\n\t{\n\t\t"VoiceReceiveVolume"\t\t"0"\n\t\t"PersonaStateDesired"\t\t"%s"\n\t}\n}\n'


class SettingTests(unittest.TestCase):
    def test_every_app_by_default_none_when_off_or_only_those_listed(self):
        for value in (None, "all", " ALL ", "1", "yes"):
            self.assertTrue(presence.applies(value, "youtube"), value)
        for value in ("", "off", "0", "no", "none"):
            self.assertFalse(presence.applies(value, "youtube"), value)
        self.assertTrue(presence.applies("eden, EdenNX2 kytyps5", "edennx2"))
        self.assertFalse(presence.applies("eden edennx2 kytyps5", "youtube"))

    def test_the_status_chosen_last_comes_from_localconfig(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "localconfig.vdf"
            self.assertIsNone(presence.desired_state(path))
            for written, read in (("7", 7), ("3", 3), ("1", 1), ("x", None)):
                path.write_text(LOCALCONFIG % written)
                self.assertEqual(presence.desired_state(path), read)
            path.write_text('"userlocalconfigstore" { "Friends" { "personastatedesired" "0" } }')
            self.assertEqual(presence.desired_state(path), 0)
            path.write_text('"UserLocalConfigStore" { "friends" { } }')
            self.assertIsNone(presence.desired_state(path))
            path.write_text('"UserLocalConfigStore" {')
            self.assertIsNone(presence.desired_state(path))
        self.assertEqual([presence.status_name(state) for state in (presence.AWAY, presence.ONLINE, None, 4)], ["away", "online", "online", "online"])


class PresenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.tmp / "state"
        self.localconfig = self.tmp / "localconfig.vdf"
        self.steam = _fakes.FakeSteam(self.tmp)
        self.enterContext(mock.patch.dict(os.environ, {**self.steam.env, "HOME": str(self.tmp)}))
        self.pipe = self.tmp / ".steam" / "steam.pipe"
        self.pipe.parent.mkdir()
        os.mkfifo(self.pipe)
        self.steam_reads = os.open(self.pipe, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(lambda: os.close(self.steam_reads))
        self.keeper = presence.Presence(self.state, ALPHA, self.localconfig, self.steam.command)
        self.apps = []

    def tearDown(self):
        for app in self.apps:
            app.kill()
            app.wait()

    def app(self, seconds="30"):
        process = subprocess.Popen(["sleep", seconds])
        self.apps.append(process)
        return process

    def end(self, process):
        process.kill()
        process.wait()

    def record(self):
        return json.loads((self.state / f"presence-{ALPHA}.json").read_text())

    def a_minute_later(self):
        record = self.record()
        record["restored"] -= presence.RECENT
        (self.state / f"presence-{ALPHA}.json").write_text(json.dumps(record))

    def test_the_first_app_hides_the_account_and_the_last_one_to_close_brings_it_back(self):
        first, second = self.app(), self.app()
        invisible, message = self.keeper.hide(first.pid)
        self.assertTrue(invisible)
        self.assertIn("making the Steam account invisible", message)
        self.assertEqual(self.keeper.hide(second.pid), (False, None))
        self.assertEqual([app["pid"] for app in self.record()["apps"]], [first.pid, second.pid])
        self.end(first)
        self.assertIsNone(self.keeper.release(first.pid))
        self.assertEqual(self.steam.statuses(timeout=0), [])
        self.assertEqual(self.keeper.release(second.pid), "set the Steam account back to online")
        self.assertEqual(self.steam.calls(), [["-ifrunning", "steam://friends/status/online"]])
        self.assertEqual({key: value for key, value in self.record().items() if key != "restored"}, {"previous": None, "changed": False})

    def test_apps_that_end_at_once_bring_the_status_back_once_and_leave_it_on_record(self):
        self.localconfig.write_text(LOCALCONFIG % "3")
        running = [self.app(), self.app()]
        for app in running:
            self.keeper.hide(app.pid)
        for app in running:
            self.end(app)
        self.assertEqual([self.keeper.release(app.pid) for app in running], ["set the Steam account back to away", None])
        self.localconfig.write_text(LOCALCONFIG % "7")
        self.assertTrue(self.keeper.hide(self.app().pid)[0])

    def test_an_app_started_just_after_the_status_came_back_uses_it_rather_than_localconfig(self):
        self.localconfig.write_text(LOCALCONFIG % "3")
        app = self.app()
        self.assertTrue(self.keeper.hide(app.pid)[0])
        self.assertEqual(self.keeper.release(app.pid), "set the Steam account back to away")
        self.localconfig.write_text(LOCALCONFIG % "7")
        again = self.app()
        self.assertTrue(self.keeper.hide(again.pid)[0])
        self.assertEqual(self.record()["previous"], 3)
        self.keeper.release(again.pid)
        self.a_minute_later()
        later = self.app()
        self.assertEqual(self.keeper.hide(later.pid), (False, "the Steam account is already invisible or offline, so friends cannot see the app"))

    def test_an_account_already_invisible_or_offline_is_left_alone_and_away_comes_back_as_away(self):
        for state in ("7", "0"):
            self.localconfig.write_text(LOCALCONFIG % state)
            app = self.app()
            self.assertEqual(self.keeper.hide(app.pid), (False, "the Steam account is already invisible or offline, so friends cannot see the app"))
            self.assertIsNone(self.keeper.release(app.pid))
        self.assertEqual(self.steam.calls(), [])
        self.localconfig.write_text(LOCALCONFIG % "3")
        app = self.app()
        self.assertTrue(self.keeper.hide(app.pid)[0])
        self.assertEqual(self.keeper.release(app.pid), "set the Steam account back to away")

    def test_after_apps_ended_without_a_word_the_status_they_replaced_still_comes_back(self):
        self.localconfig.write_text(LOCALCONFIG % "3")
        lost = self.app()
        self.assertTrue(self.keeper.hide(lost.pid)[0])
        self.end(lost)
        self.localconfig.write_text(LOCALCONFIG % "7")
        later = self.app()
        self.assertTrue(self.keeper.hide(later.pid)[0])
        self.assertEqual([app["pid"] for app in self.record()["apps"]], [later.pid])
        self.assertEqual(self.keeper.release(later.pid), "set the Steam account back to away")

    def test_a_status_the_account_chose_after_apps_ended_without_a_word_is_the_one_replaced_and_brought_back(self):
        self.localconfig.write_text(LOCALCONFIG % "1")
        for chosen, hides, brought_back in (("3", True, "set the Steam account back to away"), ("0", False, None)):
            with self.subTest(chosen=chosen):
                lost = self.app()
                self.assertTrue(self.keeper.hide(lost.pid)[0])
                self.end(lost)
                self.localconfig.write_text(LOCALCONFIG % chosen)
                later = self.app()
                self.assertEqual(self.keeper.hide(later.pid)[0], hides)
                self.assertEqual(self.keeper.release(later.pid), brought_back)
                (self.state / f"presence-{ALPHA}.json").unlink(missing_ok=True)

    def test_a_status_that_could_not_be_set_back_as_steam_closed_too_comes_back_with_the_next_app(self):
        self.localconfig.write_text(LOCALCONFIG % "3")
        app = self.app()
        self.assertTrue(self.keeper.hide(app.pid)[0])
        os.close(self.steam_reads)
        self.assertEqual(self.keeper.release(app.pid), "could not set the Steam account back to away")
        self.assertEqual(self.steam.calls(), [])
        self.steam_reads = os.open(self.pipe, os.O_RDONLY | os.O_NONBLOCK)
        self.a_minute_later()
        self.localconfig.write_text(LOCALCONFIG % "7")
        later = self.app()
        self.assertTrue(self.keeper.hide(later.pid)[0])
        self.assertEqual(self.keeper.release(later.pid), "set the Steam account back to away")

    def test_what_3_4_0_kept_in_one_file_counts_for_the_next_account_to_start_an_app(self):
        app = self.app()
        self.state.mkdir()
        running = {"previous": 3, "changed": True, "apps": [{"pid": app.pid, "start": presence.started(app.pid)}]}
        (self.state / "presence.json").write_text(json.dumps(running))
        later = self.app()
        self.assertEqual(self.keeper.hide(later.pid), (False, None))
        self.assertFalse((self.state / "presence.json").exists())
        self.end(app)
        self.assertEqual(self.keeper.release(later.pid), "set the Steam account back to away")

    def test_the_status_of_one_account_is_never_given_to_another(self):
        self.localconfig.write_text(LOCALCONFIG % "3")
        chosen = self.tmp / "other.vdf"
        chosen.write_text(LOCALCONFIG % "7")
        other = presence.Presence(self.state, BETA, chosen, self.steam.command)
        for ended_well in (False, True):
            with self.subTest(ended_well=ended_well):
                first, second = self.app(), self.app()
                self.keeper.hide(first.pid)
                if ended_well:
                    self.keeper.release(first.pid)
                else:
                    self.end(first)
                self.assertIn("already invisible", other.hide(second.pid)[1] or "")
                self.assertIsNone(other.release(second.pid))

    def test_without_the_steam_command_nothing_is_changed(self):
        keeper = presence.Presence(self.state, ALPHA, None)
        app = self.app()
        with mock.patch("nonsteamapps.presence.steamclient.command", return_value=None):
            self.assertEqual(keeper.hide(app.pid), (False, "the steam command was not found, so friends see the app"))
            self.assertIsNone(keeper.release(app.pid))
            self.assertFalse(keeper.send("online"))
