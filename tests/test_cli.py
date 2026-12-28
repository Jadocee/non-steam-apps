import contextlib
import dataclasses
import datetime
import errno
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import _fakes
import _paths
from _fakes import ALPHA, BETA
from nonsteamapps import (
    __version__, appmenu, apps, artwork, browser, cecwatch, cli, collection, compat, config, desktop, device, helium, launch, lichii, nx2, onpath,
    presence, remote, remotekeys, remotelog, resolution, selfupdate, sleepwatch, steam, ui, vdf, x11,
)
from nonsteamapps.builds import Build, BuildError

PSN_LOGIN = ("https://auth.api.sonyentertainmentnetwork.com/2.0/oauth/authorize?service_entity=urn:service-entity:psn&response_type=code"
             f"&client_id=c&redirect_uri={apps.PSN_SIGN_IN_ENDS}&scope=psn:clientapp referenceDataService:countryConfig.read&duid=d&")


class Exec(BaseException):
    """Raised instead of replacing the test process."""


def fake_exec(file, argv):
    raise Exec(argv)


ELD_SOUNDBAR = """monitor_present		1
eld_valid		1
monitor_name		Soundbar
sad_count		3
sad0_coding_type	[0x1] LPCM
sad0_channels		2
sad1_coding_type	[0x2] AC-3
sad1_channels		6
sad2_coding_type	[0x7] DTS
sad2_channels		6
"""


def setUpModule():
    global RELEASES
    folder = Path(unittest.enterModuleContext(tempfile.TemporaryDirectory()))
    RELEASES = _fakes.make_helium_archive(folder), _fakes.make_kyty_archive(folder), _fakes.make_lichii_appimage(folder)


class CliTestCase(unittest.TestCase):
    self_update = False

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.root = _fakes.make_steam(self.home)
        self.paths = _fakes.make_paths(self.home)
        self.fake = _fakes.FakeFlatpak(self.tmp, self.preinstalled())
        self.flatpak = cli.Flatpak(self.fake.command)
        self.wall = _fakes.FakeFirewall(self.tmp)
        self.helium_archive, self.kyty_archive, self.lichii_appimage = RELEASES
        self.steam_command = _fakes.FakeSteam(self.tmp)
        patches = [
            mock.patch.dict(os.environ, {**_fakes.environment(self.home, self.fake, wall=self.wall), **self.steam_command.env}, clear=True),
            mock.patch("nonsteamapps.steamclient.command", return_value=self.steam_command.command),
            mock.patch("nonsteamapps.steamclient.clients", return_value={}),
            mock.patch("nonsteamapps.cli._firewall", side_effect=self.wall.firewall),
            mock.patch("nonsteamapps.cli._polkit", side_effect=_fakes.fake_polkit),
            mock.patch("nonsteamapps.cli._account", side_effect=lambda: _fakes.fake_account(self.home)),
        ]
        if not self.self_update:
            patches.append(mock.patch("nonsteamapps.cli._update_program", return_value=[]))
        self.watch = mock.patch("nonsteamapps.x11.watch")
        patches.append(self.watch)
        patches.append(mock.patch("nonsteamapps.beside.start", side_effect=self.start_beside))
        patches.append(mock.patch("nonsteamapps.appmenu.stand_in"))
        patches.append(mock.patch("nonsteamapps.cecwatch.follow"))
        patches.append(mock.patch("nonsteamapps.sleepwatch.follow"))
        patches.append(mock.patch("nonsteamapps.desktop.plasma_running", return_value=False))
        self.interactive = mock.patch("nonsteamapps.ui.interactive", return_value=False)
        patches.append(self.interactive)
        self.branch = _fakes.NX2_COMMIT
        patches.append(mock.patch("nonsteamapps.nx2.remote_refs", side_effect=lambda repository, fetch=None: {"refs/heads/eden-nx2": self.branch}))
        patches.append(mock.patch.multiple("nonsteamapps.nx2", BUILD_SPACE=0, SDK_SPACE=0))
        patches.append(mock.patch("nonsteamapps.presence.Presence.send", return_value=True))
        self.units = self.tmp / "units"
        patches.append(mock.patch("nonsteamapps.remote.UNIT_DIRS", (self.units,)))
        self.system = self.tmp / "system"
        patches.append(mock.patch("nonsteamapps.flatpak.SYSTEM", self.system / "flatpak"))
        self.notice = mock.MagicMock()
        patches.append(mock.patch("nonsteamapps.notice.show", self.notice))
        patches.append(mock.patch.multiple("nonsteamapps.cli", APPLICATION_DIRS=(self.system / "applications",),
                                           ICON_THEMES=(self.system / "icons" / "breeze", self.system / "icons" / "hicolor")))
        self.downloads = {}
        patches.append(mock.patch("nonsteamapps.artwork.fetch", side_effect=self.download_icon))
        patches.append(mock.patch("nonsteamapps.helium.Runtime.latest", return_value=Build("0.0.0.1")))
        patches.append(mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("the tests reach no network")))
        patches.append(mock.patch("nonsteamapps.route.ready", return_value=True))
        self.reload_cecd = mock.MagicMock(return_value=True)
        patches.append(mock.patch("nonsteamapps.remote.reload_cecd", self.reload_cecd))
        self.systemd_calls = []
        self.pactl = mock.MagicMock(return_value=None)
        patches.append(mock.patch("nonsteamapps.hdmiaudio._pactl", self.pactl))
        patches.append(mock.patch("nonsteamapps.systemd.systemctl", side_effect=self.systemctl))
        for patch in patches:
            self.enterContext(patch)

    def start_beside(self, jobs, first, last):
        """Run the helper's jobs here, where the tests see what each is asked."""
        first()
        for job in jobs:
            job(None)

    def systemctl(self, *args):
        self.systemd_calls.append(list(args))
        if args[0] == "is-active":
            return subprocess.CompletedProcess(args, 3, "inactive\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    @contextlib.contextmanager
    def steam_in_game_mode(self):
        """Steam running, and this program in a terminal opened from its library in Game Mode."""
        with mock.patch("nonsteamapps.steamclient.clients", return_value={4242: "1"}), \
                mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=True):
            yield

    def download_icon(self, url):
        if url not in self.downloads:
            raise artwork.ArtworkError(f"could not download {url}: offline in tests")
        return self.downloads[url]

    def preinstalled(self):
        return {}

    def run_cli(self, *argv):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            main, argv = (launch.main, argv[1:]) if argv[:1] == ("launch",) else (cli.main, argv)
            status = main(list(argv), self.paths, self.flatpak)
        self.output, self.errors = output.getvalue(), errors.getvalue()
        return status

    def run_on_terminal(self, *argv, terminal=None):
        """Run the command with stderr on ``terminal``, a :class:`_fakes.Terminal` unless one is given; return its status and what the terminal was sent."""
        terminal = terminal or _fakes.Terminal()
        with mock.patch.dict(os.environ, {"TERM": "xterm"}), mock.patch.object(ui, "_COLOUR", False), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(terminal):
            status = cli.main(list(argv), self.paths, self.flatpak)
        return status, terminal.getvalue()

    @staticmethod
    def steps(text):
        """The step each progress bar drawn in ``text`` names, once for each time it changes."""
        steps = []
        for line in _fakes.bars(text):
            step = " · ".join(line.split("%  ", 1)[1].split(" · ")[:2])
            if not steps or steps[-1] != step:
                steps.append(step)
        return steps

    def install(self, *names):
        options = ("--yes", "--no-auto-update", "--helium-archive", str(self.helium_archive), "--kytyps5-archive", str(self.kyty_archive),
                   "--lichii-archive", str(self.lichii_appimage), "--skip-verify")
        self.assertEqual(self.run_cli("install", *names, *options), 0, self.errors)

    @contextlib.contextmanager
    def game_mode(self, height=None, size=None):
        """Game Mode on a screen of ``size``, or on one of which only the ``height`` can be read."""
        screen = {"screen_size": lambda: size} if size else {"screen_height": lambda: height}
        with mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=True), mock.patch.multiple("nonsteamapps.display", **screen):
            yield

    def entries(self, account):
        data = steam.shortcuts_path(self.root, account).read_bytes()
        return {entry.get("AppName"): entry for entry in vdf.loads_binary(data).get("shortcuts").values()}

    def customise(self, account=ALPHA):
        """Rename YouTube's shortcut, add a launch option, choose its hero and change its TV settings, as a user might."""
        path = steam.shortcuts_path(self.root, account)
        shortcuts = steam.ShortcutsFile.load(path)
        entry = shortcuts.find(str(self.paths.app_link("youtube")))[0]
        entry.set("AppName", "My Tube")
        entry.set("LaunchOptions", f"--steam-account {account} --debug-gpu")
        shortcuts.save()
        hero = steam.config_dir(self.root, account) / "grid" / f"{steam.to_unsigned32(entry.get('appid'))}_hero.jpg"
        hero.write_bytes(b"chosen in Steam")
        self.launch("youtube", "--steam-account", str(account))
        settings = apps.by_id("youtube").home(self.home) / f"config/VacuumTube-steam-{account}/config.json"
        settings.write_text(json.dumps({"disabled_tabs": [], "fullscreen": False, "volume": 80}))
        return hero, settings

    def launch(self, *argv):
        """Start an app; return the command it becomes and the stand-in for :func:`launch._redirect`, and keep its log in ``logged``."""
        with mock.patch("nonsteamapps.launch.os.execvp", side_effect=fake_exec), \
                mock.patch("nonsteamapps.launch.os.execv", side_effect=fake_exec), \
                mock.patch("nonsteamapps.launch._redirect") as redirect, \
                mock.patch.object(self.flatpak, "present", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(Exec) as raised:
                launch.main([*argv], self.paths, self.flatpak)
        self.logged = output.getvalue()
        return raised.exception.args[0], redirect


class InstallTests(CliTestCase):
    def test_the_backup_of_steams_shortcuts_is_the_file_from_before_the_install_however_many_apps_it_adds(self):
        self.install("youtube")
        path = steam.shortcuts_path(self.root, ALPHA)
        before = path.read_bytes()
        self.install("signal", "vlc")
        self.assertEqual(path.with_name(path.name + steam.BACKUP_SUFFIX).read_bytes(), before)

    def test_first_install_adds_every_app_for_every_account(self):
        self.install()
        self.assertEqual(
            [call[-1] for call in self.fake.calls("install")],
            ["rocks.shy.VacuumTube", "im.riot.Riot", "org.signal.Signal", "com.discordapp.Discord",
             "com.bitwarden.desktop", "org.jellyfin.JellyfinDesktop", "org.videolan.VLC", "org.localsend.localsend_app",
             "org.prismlauncher.PrismLauncher", "dev.eden_emu.eden", "io.github.streetpea.Chiaki4deck", "net.davidotek.pupgui2",
             "com.github.Matoking.protontricks", "org.winehq.Wine//stable", "com.usebottles.bottles", "org.kde.Platform//6.11", nx2.APP_ID],
        )
        record = config.Record.load(self.paths.record)
        self.assertEqual(sorted(record.apps), sorted(app.id for app in apps.APPS if not app.optional))
        self.assertEqual(
            [app.id for app in apps.APPS if record.owns_flatpak(app.id)],
            ["youtube", "element", "signal", "discord", "bitwarden", "jellyfin", "vlc", "localsend", "prism", "eden", "edennx2", "chiaki",
             "protonup", "protontricks", "winetricks", "bottles"],
        )
        self.assertLess(self.errors.index("==> Before you use the apps"), self.errors.index("==> Done"))
        self.assertIn("Signal keeps its database key unencrypted on disk", self.errors)
        self.assertIn("Discord keeps its sign-in unencrypted on disk", self.errors)
        self.assertEqual(launch._runtime(self.paths).current(), "0.0.0.1")
        for account in (ALPHA, BETA):
            entries = self.entries(account)
            self.assertEqual(sorted(entries), sorted(app.name for app in apps.APPS if not app.optional))
            self.assertEqual(sorted(collection.members(collection.storage_file(self.root, account), cli._collection_id())),
                             sorted(steam.to_unsigned32(entry.get("appid")) for entry in entries.values()))
            for app in (app for app in apps.APPS if not app.optional):
                entry = entries[app.name]
                self.assertEqual(entry.get("Exe"), f'"{self.paths.app_link(app.id)}"')
                self.assertEqual(entry.get("LaunchOptions"), f"--steam-account {account}")
                self.assertEqual(entry.get("AllowOverlay"), 0)
                appid = steam.to_unsigned32(entry.get("appid"))
                grid = steam.config_dir(self.root, account) / "grid"
                self.assertTrue((grid / f"{appid}p.png").is_file())
                self.assertTrue((grid / f"{appid}_hero.jpg").is_file())
        for app_id in record.apps:
            link = self.paths.app_link(app_id)
            self.assertEqual(link.resolve(), self.paths.launcher.resolve())
        self.assertTrue(self.paths.settings.is_file())

    def test_summary_lines_up_and_names_each_client_once(self):
        self.install("youtube", "localsend")
        self.assertIn("    Apps:      YouTube and LocalSend, in Steam ▸ Library ▸ Non-Steam\n", self.errors)
        self.assertIn("    Sign-ins:  separate for each Steam account\n", self.errors)
        self.assertNotIn("Before you use the apps", self.errors)

    def test_on_a_terminal_a_progress_bar_counts_the_install_beneath_its_messages(self):
        status, text = self.run_on_terminal("install", "youtube", "netflix", "--yes", "--no-auto-update", "--helium-archive", str(self.helium_archive),
                                            "--skip-verify")
        self.assertEqual(status, 0, text)
        self.assertEqual(self.steps(text), ["1 of 5 · Helium", "2 of 5 · YouTube", "3 of 5 · Netflix", "4 of 5 · TV remote, Desktop Mode and updates",
                                            "5 of 5 · Steam library"])
        self.assertIn("2 of 5 · YouTube · part 2 of 2, 50%, 1.0 MB/s", [line.split("%  ", 1)[1] for line in _fakes.bars(text)])
        self.assertEqual(self.fake.calls("install")[-1], ["install", "--user", "-y", "flathub", "rocks.shy.VacuumTube"])
        screen = _fakes.screen(text)
        self.assertIn(" ✓  Installed VacuumTube", screen)
        self.assertIn("    Apps:      YouTube and Netflix, in Steam ▸ Library ▸ Non-Steam", screen)
        self.assertNotIn("\r\033[2K", text[text.index("==> Done"):])
        self.assertEqual(screen[-1], "")

    def test_the_readme_says_how_many_questions_each_device_asks(self):
        readme = (_paths.ROOT / "README.md").read_text(encoding="utf-8")
        counts = re.search(r"(\d+) questions on a Steam Machine, (\d+) on a Steam Deck, (\d+) on a Steam Frame", readme)
        for name, count in (("steam-machine", counts[1]), ("steam-deck", counts[2]), ("steam-frame", counts[3])):
            asked, answers = self.answer([])
            with self.subTest(name), _paths.on_device(name), answers:
                self.assertEqual(self.run_cli("install"), 0, self.errors)
                self.assertEqual(len(asked), int(count))

    def test_apps_left_out_leave_the_progress_bars_count(self):
        with mock.patch("nonsteamapps.builds.net.fetch_text", side_effect=OSError("offline")):
            status, text = self.run_on_terminal("install", "localsend", "kytyps5", "--yes", "--no-auto-update")
        self.assertEqual(status, 1, text)
        self.assertEqual(self.steps(text), ["1 of 5 · KytyPS5", "1 of 4 · KytyPS5", "2 of 4 · LocalSend", "3 of 4 · TV remote, Desktop Mode and updates",
                                            "4 of 4 · Steam library"])
        self.assertIn("warning: KytyPS5 was not installed, so it is left out: could not read KytyPS5's releases from GitHub: offline", " ".join(" ".join(_fakes.screen(text)).split()))

    def test_rerunning_without_names_installs_every_app_and_puts_back_their_set_up(self):
        self.install("youtube")
        hero, settings = self.customise()
        self.install()
        self.assertEqual([call[-1] for call in self.fake.calls("install")],
                         [*[app.ref for app in apps.APPS if app.flatpak and not app.from_source], "org.kde.Platform//6.11", nx2.APP_ID])
        entries = self.entries(ALPHA)
        self.assertEqual(sorted(entries), sorted(app.name for app in apps.APPS if not app.optional))
        self.assertEqual(entries["YouTube"].get("LaunchOptions"), f"--steam-account {ALPHA}")
        self.assertEqual(hero.read_bytes(), (self.paths.artwork("youtube") / "hero.jpg").read_bytes())
        data = json.loads(settings.read_text())
        self.assertEqual((data["disabled_tabs"], data["fullscreen"], data["volume"]), (["shorts", "podcasts"], True, 80))
        self.assertIn("Put back YouTube's TV settings (1 data folder); sign-ins are kept", self.errors)

    def answer(self, wanted):
        """Answer each install question yes for the apps whose names are in ``wanted``; return the questions with their defaults."""
        asked = []

        def confirm(question, default=False, unattended=None):
            asked.append((question, default))
            return any(question.startswith((f"Install {name}", f"Set up {name}")) for name in wanted)

        return asked, mock.patch("nonsteamapps.ui.confirm", side_effect=confirm)

    def test_a_full_install_asks_about_each_app_and_installs_only_those_chosen(self):
        asked, answers = self.answer(["YouTube", "chiaki-ng"])
        with answers:
            self.assertEqual(self.run_cli("install", "--no-auto-update"), 0, self.errors)
        self.assertEqual(len(asked), 17)
        self.assertEqual([question.split("?")[0] for question, default in asked if not default], ["Install Recompia", "Install Longshot"])
        self.assertEqual(asked[0], ("Install YouTube (VacuumTube)? YouTube's TV interface with ad blocking, SponsorBlock, DeArrow and "
                                    "dislike counts.", True))
        self.assertEqual(asked[1], ("Install the chat apps: Element, Signal and Discord? Each is set up for a TV and a controller, with a sign-in "
                                    "of its own for each Steam account.", True))
        self.assertIn(("Install the game sites: ProtonDB, SteamDB, Nexus Mods, IsThereAnyDeal, GG.deals, OpenCritic and Steam Ladder? Each "
                       "runs full screen in Helium, with a profile of its own for each Steam account.", True), asked)
        self.assertTrue(any(question.startswith("Install the media players: Jellyfin and VLC? ") for question, _ in asked))
        self.assertTrue(any(question.startswith("Install the emulators: Eden, Lichii and KytyPS5? ") for question, _ in asked))
        self.assertIn(("Install Eden-NX2? " + apps.by_id("edennx2").summary + ". The build can take an hour.", True), asked)
        self.assertIn(("Install the streaming apps: Prime Video, HBO Max, Netflix and Disney+? Each runs full screen in Helium, "
                       "with a sign-in of its own for each Steam account.", True), asked)
        self.assertIn(("Install the Proton and Wine tools: ProtonUp-Qt, Protontricks, Winetricks and Bottles? ProtonUp-Qt installs GE-Proton "
                       "and other compatibility tools for Steam, Protontricks and Winetricks install Windows components into Proton's and "
                       "Wine's prefixes, and Bottles runs Windows programs and games in Wine environments of its own.", True), asked)
        self.assertEqual(asked[-1], ("Install the Proton apps: Proton Mail and Proton Calendar? Both run full screen in Helium and share one "
                                     "sign-in for each Steam account.", True))
        self.assertFalse(any(question.startswith(("Install Netflix", "Install Disney+", "Install Proton Calendar", "Install Protontricks",
                                                   "Install Winetricks", "Install Bottles", "Install Signal", "Install VLC", "Install Lichii",
                                                   "Install SteamDB", "Install GG.deals")) for question, _ in asked))
        self.assertIn("NonSteamApps asks 17 questions about its apps for this Steam Machine; Enter answers yes, but no for Recompia and Longshot", self.errors)
        self.assertIn("for this Steam Machine\n", self.errors)
        self.assertEqual(list(config.Record.load(self.paths.record).apps), ["youtube", "chiaki"])
        self.assertEqual(sorted(self.entries(ALPHA)), ["YouTube", "chiaki-ng"])
        self.assertEqual([call[-1] for call in self.fake.calls("install")][-2:], ["rocks.shy.VacuumTube", "io.github.streetpea.Chiaki4deck"])
        self.assertEqual(self.fake.calls("build-init"), [])

    def test_declining_every_app_changes_nothing(self):
        self.install("youtube")
        asked, answers = self.answer([])
        with answers:
            self.assertEqual(self.run_cli("install", "--no-auto-update"), 0)
        self.assertEqual(asked[0], ("Set up YouTube (VacuumTube) again? It stays installed either way, with its sign-ins and data.", True))
        self.assertIn(f"To update the apps, run: {self.paths.command} update", self.errors)
        self.assertEqual(sorted(self.entries(ALPHA)), ["YouTube"])

    def test_an_installed_app_left_out_keeps_its_own_settings(self):
        self.install("youtube", "localsend")
        settings = self.home / ".var/app/rocks.shy.VacuumTube/config/VacuumTube-steam-111/config.json"
        apps.by_id("youtube").profile.prepare(apps.by_id("youtube").home(self.home), ALPHA, lambda options: 0)
        changed = json.loads(settings.read_text())
        changed["fullscreen"] = False
        settings.write_text(json.dumps(changed))
        asked, answers = self.answer(["LocalSend"])
        with answers:
            self.assertEqual(self.run_cli("install", "--no-auto-update"), 0, self.errors)
        self.assertIn(("Set up LocalSend again? It stays installed either way, with its sign-ins and data.", True), asked)
        self.assertFalse(json.loads(settings.read_text())["fullscreen"])
        self.assertEqual(list(config.Record.load(self.paths.record).apps), ["youtube", "localsend"])
        self.assertEqual(sorted(self.entries(ALPHA)), ["LocalSend", "YouTube"])

    def test_the_streaming_apps_are_asked_about_together(self):
        self.install("netflix")
        asked, answers = self.answer(["the streaming apps"])
        with answers:
            self.assertEqual(self.run_cli("install", "--no-auto-update"), 0, self.errors)
        self.assertIn(("Install the streaming apps: Prime Video, HBO Max, Netflix and Disney+? Each runs full screen in Helium, "
                       "with a sign-in of its own for each Steam account. Netflix, already installed, is set up again.", True), asked)
        self.assertEqual(sorted(config.Record.load(self.paths.record).apps), ["disneyplus", "hbomax", "netflix", "primevideo"])
        asked, answers = self.answer([])
        with answers:
            self.assertEqual(self.run_cli("install", "--no-auto-update"), 0)
        self.assertIn(("Set up the streaming apps again: Prime Video, HBO Max, Netflix and Disney+? They stay installed either way, "
                       "with their sign-ins and data.", True), asked)
        self.assertEqual(sorted(self.entries(ALPHA)), ["Disney+", "HBO Max", "Netflix", "Prime Video"])

    def test_the_proton_and_wine_tools_are_asked_about_together(self):
        self.install("winetricks")
        asked, answers = self.answer(["the Proton and Wine tools"])
        with answers:
            self.assertEqual(self.run_cli("install", "--no-auto-update"), 0, self.errors)
        self.assertTrue(any(question.startswith("Install the Proton and Wine tools: ProtonUp-Qt, Protontricks, Winetricks and Bottles? ")
                            and question.endswith(" Winetricks, already installed, is set up again.") for question, _ in asked))
        self.assertEqual(sorted(config.Record.load(self.paths.record).apps), ["bottles", "protontricks", "protonup", "winetricks"])
        self.assertEqual(sorted(self.entries(ALPHA)), ["Bottles", "ProtonUp-Qt", "Protontricks", "Winetricks"])

    def test_on_a_steam_deck_eden_nx2_is_not_offered_and_naming_it_says_why(self):
        with _paths.on_device("steam-deck"):
            self.install()
        self.assertIn("for this Steam Deck", self.errors)
        self.assertEqual(list(config.Record.load(self.paths.record).apps), [app.id for app in apps.APPS if app.id != "edennx2" and not app.optional])
        self.assertEqual(self.fake.calls("build-init"), [])
        asked, answers = self.answer([])
        with _paths.on_device("steam-deck"), answers:
            self.assertEqual(self.run_cli("install", "--no-auto-update"), 0)
        self.assertEqual(len(asked), 16)
        self.assertFalse(any("Eden-NX2" in question for question, _ in asked))
        self.assertEqual([question.split("?")[0] for question, default in asked if not default], ["Install Recompia", "Install Longshot"])
        with _paths.on_device("steam-deck"):
            self.install("edennx2")
        self.assertIn(f"warning: Eden-NX2 needs more than a Steam Deck has, so the installer does not offer it here: {apps.by_id('edennx2').needs}",
                      self.errors)
        asked, answers = self.answer([])
        with _paths.on_device("steam-deck"), answers:
            self.assertEqual(self.run_cli("install", "--no-auto-update"), 0)
        self.assertIn(("Set up Eden-NX2 again? It stays installed either way, with its sign-ins and data.", True), asked)

    def test_unknown_app_is_rejected(self):
        self.assertEqual(self.run_cli("install", "kodi", "--yes"), 1)
        self.assertIn("unknown app 'kodi'", self.errors)

    def test_refuses_to_close_steam_in_game_mode(self):
        with self.steam_in_game_mode():
            self.assertEqual(self.run_cli("install", "youtube", "--yes", "--no-auto-update"), 1)
        self.assertEqual((config.Record.load(self.paths.record).apps, self.fake.apps()), ({}, {}))
        self.assertRegex(self.errors, r"^error: This terminal runs inside Steam.* Switch to Desktop Mode .*, then run: \S+ install youtube --yes --no-auto-update\n$")
        self.assertFalse(steam.shortcuts_path(self.root, ALPHA).exists())
        self.assertEqual(self.steam_command.calls(), [])
        with self.steam_in_game_mode():
            self.assertEqual(self.run_cli("install", "Prime Video", "--yes"), 1)
        self.assertTrue(self.errors.endswith(" install 'Prime Video' --yes\n"), self.errors)

    def test_update_timer_runs_the_launcher_weekly(self):
        timer, service = (self.paths.systemd / f"nonsteamapps-update.{kind}" for kind in ("timer", "service"))
        self.assertEqual(self.run_cli("install", "youtube", "--yes"), 0, self.errors)
        self.assertIn(f'ExecStart="{self.paths.launcher}" update --quiet --apps-only\n', service.read_text())
        self.assertIn(["enable", "--now", timer.name], self.systemd_calls)
        service.write_text("from an older NonSteamApps")
        reloads = self.systemd_calls.count(["daemon-reload"])
        self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertIn("update --quiet --apps-only", service.read_text())
        self.assertEqual(self.systemd_calls.count(["daemon-reload"]), reloads + 1)
        self.assertEqual(self.run_cli("install", "youtube", "--yes", "--no-auto-update"), 0, self.errors)
        self.assertIn(["disable", "--now", timer.name], self.systemd_calls)
        self.assertFalse(timer.exists())


class ExistingFlatpakTests(CliTestCase):
    def preinstalled(self):
        return {"im.riot.Riot": {"version": "1.12.33", "installation": "system"}}

    def test_uses_an_installed_app_and_never_uninstalls_it(self):
        self.install("element")
        self.assertEqual(self.fake.calls("install"), [])
        self.assertIn("Element Desktop 1.12.33 is installed, not by NonSteamApps (system-wide Flatpak), so it stays installed if the app is removed",
                      self.errors)
        self.assertFalse(config.Record.load(self.paths.record).owns_flatpak("element"))
        self.assertEqual(self.run_cli("list"), 0, self.errors)
        self.assertIn("Element Desktop 1.12.33 (system-wide Flatpak, installed another way)", self.output)
        self.assertEqual(self.run_cli("remove", "element", "--yes"), 0, self.errors)
        self.assertEqual(self.fake.calls("uninstall"), [])
        self.assertIn("Element Desktop stays installed: NonSteamApps did not install it", self.errors)
        self.assertEqual(self.entries(ALPHA), {})

    def test_the_uninstaller_names_it_among_what_stays(self):
        self.install("youtube", "element")
        with mock.patch.multiple("nonsteamapps.ui", confirm=mock.Mock(return_value=False), interactive=mock.Mock(return_value=True)):
            self.assertEqual(self.run_cli("uninstall"), 0, self.errors)
            asked = cli.ui.confirm.call_args_list[0].args[0]
        self.assertEqual(asked, "Remove all of NonSteamApps: its Steam shortcuts and YouTube (VacuumTube), "
                                "keeping Element (Element Desktop) installed? Answer no to choose apps to remove instead")

    def test_where_flatpak_cannot_list_its_apps_nonsteamapps_own_go_and_the_users_stay(self):
        self.install("vlc")
        for app_id in ("im.riot.Riot", "org.videolan.VLC"):
            (self.home / ".local/share/flatpak/app" / app_id / "current" / "active").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"FAKE_FLATPAK_FAIL": "list"}):
            self.install("element")
            self.assertEqual(self.run_cli("remove", "vlc", "--yes"), 0, self.errors)
        self.assertEqual(self.run_cli("remove", "element", "--yes"), 0, self.errors)
        self.assertEqual(list(self.fake.apps()), ["im.riot.Riot"])


class LaunchTests(CliTestCase):
    def test_an_app_steam_starts_hides_the_account_from_friends_as_the_setting_says(self):
        send = presence.Presence.send
        record = self.paths.state / f"presence-{ALPHA}.json"
        self.launch("youtube", "--steam-account", str(ALPHA))
        self.assertEqual(send.call_args_list, [mock.call("invisible")])
        self.assertEqual({key: value for key, value in json.loads(record.read_text()).items() if key != "apps"}, {"previous": None, "changed": True})
        self.launch("eden", "--steam-account", str(ALPHA))
        self.assertEqual(send.call_count, 1)
        record.unlink()
        (steam.config_dir(self.root, ALPHA) / "localconfig.vdf").write_text('"UserLocalConfigStore" { "friends" { "PersonaStateDesired" "7" } }')
        self.launch("youtube", "--steam-account", str(ALPHA))
        self.assertEqual((send.call_count, json.loads(record.read_text())["previous"]), (1, 7))
        record.unlink()
        self.launch("youtube")
        self.paths.settings.parent.mkdir(parents=True, exist_ok=True)
        self.paths.settings.write_text(f"{presence.SETTING}=off\n")
        self.launch("youtube", "--steam-account", str(ALPHA))
        self.paths.settings.write_text(f"{presence.SETTING}=eden kytyps5\n")
        self.launch("youtube", "--steam-account", str(ALPHA))
        self.assertFalse(record.exists())
        self.launch("eden", "--steam-account", str(ALPHA))
        self.assertTrue(record.exists())
        self.assertEqual(self.steam_command.calls(), [])

    def test_the_log_says_when_friends_see_the_app_as_steam_was_not_reached(self):
        with mock.patch("nonsteamapps.presence.Presence.send", return_value=False):
            self.launch("youtube", "--steam-account", str(ALPHA))
        self.assertIn("  could not reach Steam to make the account invisible; friends see the app\n", self.logged)

    def test_the_log_says_how_long_youtube_waited_for_the_network(self):
        for up, seconds, line in ((True, 3.2, "  waited 3 seconds for the network"),
                                  (False, 20.1, "  no network after 20 seconds; starting without one")):
            with self.subTest(up=up), mock.patch.multiple("nonsteamapps.route", ready=mock.DEFAULT, wait=mock.DEFAULT) as route:
                route["ready"].return_value, route["wait"].return_value = up, seconds
                self.launch("youtube", "--steam-account", str(ALPHA))
                self.assertIn(f"{line}\n", self.logged)

    def test_an_app_that_has_started_before_starts_on_a_full_disk(self):
        names = "youtube", "signal", "jellyfin", "eden", "lichii", "kytyps5", "chiaki", "netflix"
        self.enterContext(contextlib.chdir("."))
        self.install(*names)
        for name in names:
            with self.subTest(name):
                argv, _ = self.launch(name, "--steam-account", str(ALPHA))
                with _fakes.full_disk():
                    self.assertEqual(self.launch(name, "--steam-account", str(ALPHA))[0], argv)
                self.assertIn("  friends see the app, as its state could not be kept: ", self.logged)

    def test_each_account_gets_its_own_vacuumtube_folder(self):
        self.install("youtube")
        argv, redirect = self.launch("youtube", "--steam-account", str(BETA), "--", "--debug-gpu")
        folder = self.home / f".var/app/rocks.shy.VacuumTube/config/VacuumTube-steam-{BETA}"
        self.assertEqual(argv, [self.fake.command, "run", "rocks.shy.VacuumTube", "--fullscreen", f"--portable={folder}", "--debug-gpu"])
        self.assertTrue(folder.is_dir())
        redirect.assert_called_once_with(self.paths.log("youtube"))

    def test_chiaki_ng_starts_with_the_accounts_profile_and_stays_open_while_the_device_sleeps(self):
        self.install("chiaki")
        argv, _ = self.launch("chiaki", "--steam-account", str(BETA))
        self.assertEqual(argv, [self.fake.command, "run", "io.github.streetpea.Chiaki4deck", f"--profile=steam-{BETA}"])
        conf = self.home / f".var/app/io.github.streetpea.Chiaki4deck/config/Chiaki/Chiaki-steam-{BETA}.conf"
        lines = conf.read_text().splitlines()
        self.assertEqual(lines[0], "[settings]")
        for line in ("add_steam_shortcut_ask=false", "suspend_action=sleep", "bitrate_local_ps5=30000", "codec_local_ps5=h265_hdr",
                     "codec_remote_ps5=h265_hdr"):
            self.assertIn(line, lines)
        with mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=True):
            self.launch("chiaki", "--steam-account", str(BETA))
        sleepwatch.follow.assert_not_called()
        _fakes.set_setting(self.paths.settings, cli.PER_ACCOUNT, "0")
        argv, _ = self.launch("chiaki", "--steam-account", str(BETA))
        self.assertEqual(argv, [self.fake.command, "run", "io.github.streetpea.Chiaki4deck"])
        self.assertEqual((conf.parent / "Chiaki.conf").read_text(), conf.read_text())

    def test_a_change_made_in_chiaki_ng_stays_until_an_install_puts_the_recommended_settings_back_with_the_consoles_kept(self):
        self.install("chiaki")
        self.launch("chiaki", "--steam-account", str(BETA))
        conf = self.home / f".var/app/io.github.streetpea.Chiaki4deck/config/Chiaki/Chiaki-steam-{BETA}.conf"
        conf.write_text(conf.read_text().replace("resolution_local_ps5=1080p", "resolution_local_ps5=720p") + "\n[registered_hosts]\nsize=1\n")
        self.launch("chiaki", "--steam-account", str(BETA))
        self.assertEqual(self.run_cli("update", "--apps-only", "--yes"), 0, self.errors)
        self.assertIn("resolution_local_ps5=720p", conf.read_text().splitlines())
        self.install("chiaki")
        self.assertIn("Put back chiaki-ng's TV settings (1 data folder); sign-ins are kept", self.errors)
        self.assertEqual([line for line in conf.read_text().splitlines() if line.startswith(("resolution_local_ps5=", "size="))],
                         ["resolution_local_ps5=1080p", "size=1"])

    def test_vacuumtube_gets_the_steamos_theme_and_keeps_the_styles_turned_off(self):
        self.install("youtube")
        folder = self.home / f".var/app/rocks.shy.VacuumTube/config/VacuumTube-steam-{BETA}"
        source = self.paths.userstyles / "nonsteamapps-steamos.css"
        self.launch("youtube", "--steam-account", str(BETA))
        sheet = folder / "userstyles" / "nonsteamapps-steamos.css"
        self.assertEqual(sheet.read_bytes(), source.read_bytes())
        settings = json.loads((folder / "config.json").read_text())
        self.assertTrue(settings["userstyles"])
        settings["disabled_userstyles"] = ["nonsteamapps-steamos.css"]
        (folder / "config.json").write_text(json.dumps(settings))
        sheet.write_text("/* changed */")
        self.launch("youtube", "--steam-account", str(BETA))
        self.assertEqual(sheet.read_bytes(), source.read_bytes())
        self.assertEqual(json.loads((folder / "config.json").read_text())["disabled_userstyles"], ["nonsteamapps-steamos.css"])
        _fakes.set_setting(self.paths.settings, cli.PER_ACCOUNT, "0")
        self.launch("youtube", "--steam-account", str(BETA))
        self.assertTrue((self.home / ".var/app/rocks.shy.VacuumTube/config/VacuumTube/userstyles/nonsteamapps-steamos.css").is_file())
        self.launch("element", "--steam-account", str(BETA))
        self.assertFalse((self.home / ".var/app/im.riot.Riot/config/Element/userstyles").exists())

    def test_launch_outside_steam_uses_the_most_recent_account(self):
        argv, _ = self.launch("element")
        self.assertEqual(argv[-1], f"--profile=steam-{ALPHA}")

    def test_shared_data_when_separate_sign_ins_are_off(self):
        self.install("element")
        _fakes.set_setting(self.paths.settings, cli.PER_ACCOUNT, "0")
        argv, _ = self.launch("element", "--steam-account", str(BETA))
        self.assertEqual(argv[3:], ["--password-store=basic", "--storage-mode=allow-plaintext", "--enable-spatial-navigation"])
        argv, _ = self.launch("youtube", "--steam-account", str(BETA))
        self.assertEqual(argv[3:], ["--fullscreen"])
        self.assertTrue((self.home / ".var/app/rocks.shy.VacuumTube/config/VacuumTube/config.json").is_file())

    def test_jellyfin_profile_is_created_before_it_is_selected(self):
        argv, _ = self.launch("jellyfin", f"--steam-account={BETA}")
        self.assertEqual(self.fake.calls("run"), [["run", "org.jellyfin.JellyfinDesktop", "--create-profile", f"steam-{BETA}"]])
        self.assertEqual(argv[3:], ["--tv", "--fullscreen", f"--profile=steam-{BETA}"])
        self.launch("jellyfin", f"--steam-account={BETA}")
        self.assertEqual(len(self.fake.calls("run")), 1)

    def test_jellyfin_gets_tv_playback_the_sound_hdmi_offers_and_the_remotes_buttons_in_each_profile(self):
        asound = self.tmp / "asound"
        (asound / "card1").mkdir(parents=True)
        (asound / "card1" / "eld#0.0").write_text(ELD_SOUNDBAR)
        sink = {"index": 52, "name": "alsa_output.pci-0000_03_00.1.hdmi-stereo", "sample_specification": "s32le 2ch 48000Hz",
                "properties": {"alsa.card": "1", "device.profile.name": "hdmi-stereo"}, "formats": ["pcm"]}
        sinks = [sink]

        def pactl(args):
            if args[0] == "get-default-sink":
                return sink["name"] + "\n"
            if args[:3] == ["--format=json", "list", "sinks"]:
                return json.dumps(sinks)
            if args[0] == "set-sink-formats":
                sink["formats"] = [part.strip() for part in args[2].split(";")]
                return ""
            return None

        self.pactl.side_effect = pactl
        with mock.patch("nonsteamapps.hdmiaudio.ASOUND", asound):
            self.launch("jellyfin", f"--steam-account={BETA}")
        folder = apps.by_id("jellyfin").profile.account_folder(apps.by_id("jellyfin").home(self.home), BETA)
        conf = json.loads((folder / "jellyfin-desktop.conf").read_text())
        self.assertEqual(conf["version"], 7)
        self.assertEqual(conf["sections"]["audio"], {"devicetype": "spdif", "channels": "5.1,2.0", "passthrough.ac3": True,
                                                     "passthrough.dts": True, "passthrough.eac3": False, "passthrough.dts-hd": False,
                                                     "passthrough.truehd": False})
        self.assertEqual((conf["sections"]["subtitles"]["size"], conf["sections"]["video"]["hardwareDecoding"]), (42, "enabled"))
        self.assertEqual(sink["formats"], ["pcm", "ac3-iec61937", "dts-iec61937"])
        self.assertEqual(json.loads((folder / "inputmaps" / "nonsteamapps-tv-remote.json").read_text())["mapping"]["Red"], "cycle_subtitles")
        conf["sections"]["subtitles"]["size"] = 24
        (folder / "jellyfin-desktop.conf").write_text(json.dumps(conf))
        with mock.patch("nonsteamapps.hdmiaudio.ASOUND", asound):
            self.launch("jellyfin", f"--steam-account={BETA}")
        self.assertEqual(json.loads((folder / "jellyfin-desktop.conf").read_text())["sections"]["subtitles"]["size"], 24)
        self.install("jellyfin")
        self.assertEqual(json.loads((folder / "jellyfin-desktop.conf").read_text())["sections"]["subtitles"]["size"], 42)
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertEqual(sink["formats"], ["pcm"])
        self.assertIn("Put back the sound formats the HDMI output allowed before NonSteamApps set it up for Jellyfin", self.errors)

    def test_falls_back_to_shared_data_when_jellyfin_cannot_create_a_profile(self):
        with mock.patch.dict(os.environ, {"FAKE_FLATPAK_FAIL": "run"}):
            argv, _ = self.launch("jellyfin", "--steam-account", str(ALPHA))
        self.assertEqual(argv[3:], ["--tv", "--fullscreen"])

    def test_localsend_starts_dark_in_its_oled_colours_with_one_set_of_settings_for_every_account(self):
        argv, redirect = self.launch("localsend", "--steam-account", str(BETA))
        self.assertEqual(argv, [self.fake.command, "run", "org.localsend.localsend_app"])
        settings = self.home / ".var/app/org.localsend.localsend_app/data/org.localsend.localsend_app/shared_preferences.json"
        self.assertEqual(json.loads(settings.read_text())["flutter.ls_color"], "oled")
        self.assertEqual(json.loads(settings.read_text())["flutter.ls_whats_new"], "1.19.1")
        settings.write_text(json.dumps({"flutter.ls_theme": "light", "flutter.ls_color": "localsend"}))
        self.launch("localsend", "--steam-account", str(ALPHA))
        self.assertEqual(json.loads(settings.read_text()), {"flutter.ls_theme": "light", "flutter.ls_color": "localsend"})
        redirect.assert_called_once_with(self.paths.log("localsend"))
        self.install("localsend")
        settings.unlink()
        self.launch("localsend", "--steam-account", str(ALPHA))
        self.assertEqual(json.loads(settings.read_text())["flutter.ls_whats_new"], self.flatpak.installed()["org.localsend.localsend_app"].version)

    def test_bitwarden_starts_with_each_accounts_folder_and_its_tokens_on_disk(self):
        argv, _ = self.launch("bitwarden", "--steam-account", str(ALPHA))
        folder = self.home / f".var/app/com.bitwarden.desktop/config/Bitwarden-steam-{ALPHA}"
        self.assertEqual(argv, [
            self.fake.command, "run", f"--env=BITWARDEN_APPDATA_DIR={folder}", "--env=ACCESS_TOKEN_LOCATION=DISK", "com.bitwarden.desktop",
            "--enable-spatial-navigation",
        ])
        self.assertFalse(json.loads((folder / "data.json").read_text())["global_desktopSettings_runInBackground"])

    def test_in_game_mode_bitwarden_fills_the_screen_without_its_menu_bar(self):
        folder = self.home / f".var/app/com.bitwarden.desktop/config/Bitwarden-steam-{ALPHA}"
        with self.game_mode(1080), \
                mock.patch("nonsteamapps.x11.watch") as watch, \
                mock.patch("nonsteamapps.appmenu.stand_in", side_effect=lambda app, ready: os.write(ready, b"1")) as menu:
            argv, _ = self.launch("bitwarden", "--steam-account", str(ALPHA))
        watch.assert_called_once_with(("bitwarden", "com.bitwarden.desktop"), os.getpid())
        menu.assert_called_once()
        self.assertIn("--env=DISPLAY_MODE=X11", argv)
        self.assertIn("--talk-name=com.canonical.AppMenu.Registrar", argv[:argv.index("com.bitwarden.desktop")])
        self.assertIn("--force-device-scale-factor=1.5", argv)
        self.assertEqual(json.loads((folder / "data.json").read_text())["global_theming_selection"], "dark")
        with mock.patch("nonsteamapps.x11.watch") as watch, mock.patch("nonsteamapps.appmenu.stand_in") as menu:
            argv, _ = self.launch("bitwarden", "--steam-account", str(ALPHA))
        watch.assert_not_called()
        menu.assert_not_called()
        self.assertNotIn("--env=DISPLAY_MODE=X11", argv)
        self.assertNotIn("--talk-name=com.canonical.AppMenu.Registrar", argv)

    def test_element_is_scaled_for_a_tv_only_in_game_mode(self):
        in_game_mode = mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=True)
        with in_game_mode, mock.patch("nonsteamapps.display.screen_height", return_value=2160):
            argv, _ = self.launch("element", "--steam-account", str(ALPHA))
            youtube, _ = self.launch("youtube", "--steam-account", str(ALPHA))
        self.assertEqual(
            argv[1:],
            ["run", "--talk-name=com.canonical.AppMenu.Registrar", "im.riot.Riot", "--password-store=basic", "--storage-mode=allow-plaintext",
             "--enable-spatial-navigation", f"--profile=steam-{ALPHA}", "--force-device-scale-factor=3"],
        )
        x11.watch.assert_any_call(("element", "im.riot.Riot"), mock.ANY)
        self.assertTrue(appmenu.stand_in.called)
        self.assertEqual(youtube[-1], "--force-device-scale-factor=2")
        with mock.patch("nonsteamapps.display.screen_height", return_value=2160):
            argv, _ = self.launch("element", "--steam-account", str(ALPHA))
        self.assertEqual(argv[1:3], ["run", "im.riot.Riot"])
        self.assertEqual(argv[-1], f"--profile=steam-{ALPHA}")

    def test_vacuumtube_fits_youtubes_1080p_layout_and_keeps_the_tvs_video_resolution(self):
        folder = self.home / f".var/app/rocks.shy.VacuumTube/config/VacuumTube-steam-{ALPHA}"
        settings = folder / "config.json"
        argv, _ = self.launch("youtube", "--steam-account", str(ALPHA))
        self.assertEqual(argv[3:], ["--fullscreen", f"--portable={folder}"])
        self.assertNotIn("unlock_resolution", json.loads(settings.read_text()))
        for height, scale, unlocked in ((1080, [], None), (1440, ["--force-device-scale-factor=1.25"], True), (2160, ["--force-device-scale-factor=2"], True),
                                        (1080, [], False), (2160, ["--force-device-scale-factor=2"], True), (800, [], False)):
            with self.game_mode(height):
                argv, _ = self.launch("youtube", "--steam-account", str(ALPHA))
            self.assertEqual(argv[3:], ["--fullscreen", f"--portable={folder}", *scale])
            self.assertEqual(json.loads(settings.read_text()).get("unlock_resolution"), unlocked)

    def test_unlock_resolution_turned_on_in_vacuumtube_stays_on(self):
        settings = self.home / f".var/app/rocks.shy.VacuumTube/config/VacuumTube-steam-{ALPHA}/config.json"
        self.launch("youtube", "--steam-account", str(ALPHA))
        settings.write_text(json.dumps({"unlock_resolution": True}))
        for height in (2160, 1080):
            with self.game_mode(height):
                self.launch("youtube", "--steam-account", str(ALPHA))
            self.assertTrue(json.loads(settings.read_text())["unlock_resolution"])

    def test_signal_starts_through_env_with_the_accounts_folder(self):
        with self.game_mode(1080):
            argv, redirect = self.launch("signal", "--steam-account", str(BETA))
        folder = self.home / f".var/app/org.signal.Signal/config/Signal-steam-{BETA}"
        self.assertEqual(
            argv,
            [self.fake.command, "run", "--command=env", "--talk-name=com.canonical.AppMenu.Registrar", "org.signal.Signal", f"XDG_CONFIG_HOME={folder}",
             "SIGNAL_PASSWORD_STORE=basic", "signal-desktop", "--enable-spatial-navigation", "--force-device-scale-factor=1.5"],
        )
        x11.watch.assert_any_call(("signal", "org.signal.Signal"), mock.ANY)
        self.assertTrue(appmenu.stand_in.called)
        self.assertEqual(json.loads((folder / "Signal/config.json").read_text()), {})
        redirect.assert_called_once_with(self.paths.log("signal"))
        self.paths.settings.parent.mkdir(parents=True, exist_ok=True)
        self.paths.settings.write_text(f"{cli.PER_ACCOUNT}=0\n")
        argv, _ = self.launch("signal", "--steam-account", str(BETA))
        self.assertEqual(argv, [self.fake.command, "run", "org.signal.Signal", "--enable-spatial-navigation"])

    def test_discord_starts_its_script_with_the_accounts_folder_and_quits_when_its_window_closes(self):
        with self.game_mode(2160):
            argv, _ = self.launch("discord", "--steam-account", str(ALPHA))
        folder = self.home / f".var/app/com.discordapp.Discord/config/Discord-steam-{ALPHA}"
        self.assertEqual(argv, [
            self.fake.command, "run", "--command=env", "com.discordapp.Discord", f"XDG_CONFIG_HOME={folder}", "com.discordapp.Discord",
            "--password-store=basic", "--enable-spatial-navigation", "--force-device-scale-factor=3",
        ])
        x11.watch.assert_any_call(("discord", "com.discordapp.Discord"), mock.ANY)
        self.assertFalse(appmenu.stand_in.called)
        self.assertEqual(json.loads((folder / "discord/settings.json").read_text()), {"MINIMIZE_TO_TRAY": False})

    def test_vlc_starts_with_each_accounts_settings_full_screen_and_scaled_for_a_tv(self):
        folder = self.home / f".var/app/org.videolan.VLC/config/VLC-steam-{ALPHA}"
        tv = ["--fullscreen", "--no-qt-video-autoresize", "--qt-continue=2", "--qt-dark-palette", "--no-qt-privacy-ask"]
        argv, _ = self.launch("vlc", "--steam-account", str(ALPHA))
        self.assertEqual(argv, [self.fake.command, "run", "--command=env", "org.videolan.VLC", f"XDG_CONFIG_HOME={folder}", "vlc", *tv])
        self.assertTrue(folder.is_dir())
        x11.watch.assert_not_called()
        with self.game_mode(1080):
            argv, _ = self.launch("vlc", "--steam-account", str(ALPHA))
        self.assertEqual(argv[2:5], ["--command=env", "--env=QT_SCALE_FACTOR=1.5", "org.videolan.VLC"])
        x11.watch.assert_called_once_with(("vlc", "org.videolan.VLC"), mock.ANY)

    def test_bottles_starts_dark_full_screen_and_on_x11_in_game_mode(self):
        argv, _ = self.launch("bottles", "--steam-account", str(ALPHA))
        self.assertEqual(argv, [self.fake.command, "run", "com.usebottles.bottles"])
        with self.game_mode(2160):
            argv, _ = self.launch("bottles", "--steam-account", str(ALPHA))
        self.assertEqual(argv, [
            self.fake.command, "run", "--env=GDK_SCALE=3", "--env=GDK_BACKEND=x11", "--env=ADW_DEBUG_COLOR_SCHEME=prefer-dark", "com.usebottles.bottles",
        ])
        x11.watch.assert_called_once_with(("bottles", "com.usebottles.bottles"), mock.ANY)
        self.assertFalse((self.home / ".var/app/com.usebottles.bottles/config").exists())

    def test_jellyfin_and_localsend_are_scaled_for_a_tv_in_game_mode(self):
        self.launch("jellyfin", "--steam-account", str(ALPHA))
        for height, jellyfin, localsend in ((2160, "--scale-factor=3", ["--env=GDK_SCALE=3"]), (1080, "--scale-factor=1.5", [])):
            with self.game_mode(height):
                argv, _ = self.launch("jellyfin", "--steam-account", str(ALPHA))
                self.assertEqual(argv[3:], ["--tv", "--fullscreen", f"--profile=steam-{ALPHA}", jellyfin])
                argv, _ = self.launch("localsend", "--steam-account", str(ALPHA))
                self.assertEqual(argv, [self.fake.command, "run", *localsend, "org.localsend.localsend_app"])

    def test_in_game_mode_the_tv_remotes_keys_are_followed_while_an_app_runs_where_cecd_reads_them(self):
        with self.game_mode(1080):
            self.launch("localsend", "--steam-account", str(ALPHA))
            cecwatch.follow.assert_not_called()
            self.units.mkdir()
            (self.units / remote.CECD_UNIT).write_text("[Unit]\n")
            self.launch("localsend", "--steam-account", str(ALPHA))
            cecwatch.follow.assert_called_once_with(None, players=None)
            self.launch("jellyfin", "--steam-account", str(ALPHA))
            self.assertEqual(cecwatch.follow.call_count, 2)
        self.launch("localsend", "--steam-account", str(ALPHA))
        self.assertEqual(cecwatch.follow.call_count, 2)

    def test_in_game_mode_the_apps_that_play_media_are_paused_when_the_tv_switches_away(self):
        self.paths.settings.parent.mkdir(parents=True, exist_ok=True)
        if not self.paths.settings.exists():
            self.paths.settings.write_text("")
        self.units.mkdir()
        (self.units / remote.CECD_UNIT).write_text("[Unit]\n")
        with self.game_mode(1080):
            for app_id in ("youtube", "localsend"):
                self.launch(app_id, "--steam-account", str(ALPHA))
            _fakes.set_setting(self.paths.settings, cecwatch.SETTING, "localsend")
            for app_id in ("youtube", "localsend"):
                self.launch(app_id, "--steam-account", str(ALPHA))
            _fakes.set_setting(self.paths.settings, cecwatch.SETTING, "off")
            self.launch("youtube", "--steam-account", str(ALPHA))
        self.assertEqual([call.kwargs["players"] and call.kwargs["players"].client for call in cecwatch.follow.call_args_list],
                         ["YouTube", None, None, "LocalSend", None])

    def test_in_game_mode_apps_close_before_sleep_unless_closing_could_lose_work(self):
        self.paths.settings.parent.mkdir(parents=True, exist_ok=True)
        if not self.paths.settings.exists():
            self.paths.settings.write_text("")
        with self.game_mode(1080):
            self.launch("youtube", "--steam-account", str(ALPHA))
            sleepwatch.follow.assert_called_once()
            self.assertEqual(sleepwatch.follow.call_args.args[:4], (None, os.getpid(), "rocks.shy.VacuumTube", "VacuumTube"))
            self.assertEqual(sleepwatch.follow.call_args.kwargs["flatpak"], self.fake.command)
            self.launch("prism", "--steam-account", str(ALPHA))
            self.assertEqual(sleepwatch.follow.call_count, 1)
            _fakes.set_setting(self.paths.settings, sleepwatch.SETTING, "prism")
            self.launch("prism", "--steam-account", str(ALPHA))
            self.launch("youtube", "--steam-account", str(ALPHA))
            self.assertEqual([call.args[3] for call in sleepwatch.follow.call_args_list], ["VacuumTube", "Prism Launcher"])
            _fakes.set_setting(self.paths.settings, sleepwatch.SETTING, "off")
            self.launch("youtube", "--steam-account", str(ALPHA))
            self.assertEqual(sleepwatch.follow.call_count, 2)
        _fakes.set_setting(self.paths.settings, sleepwatch.SETTING, "all")
        self.launch("youtube", "--steam-account", str(ALPHA))
        self.assertEqual(sleepwatch.follow.call_count, 2)

    def test_prism_starts_with_each_accounts_folder_and_is_scaled_for_a_tv(self):
        folder = self.home / f".var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher-steam-{ALPHA}"
        argv, _ = self.launch("prism", "--steam-account", str(ALPHA))
        self.assertEqual(argv, [self.fake.command, "run", "org.prismlauncher.PrismLauncher", f"--dir={folder}"])
        self.assertTrue((folder / "prismlauncher.cfg").is_file())
        self.assertTrue((folder / "assets").is_symlink())
        with self.game_mode(size=(3840, 2160)):
            argv, _ = self.launch("prism", "--steam-account", str(ALPHA))
        self.assertEqual(argv, [
            self.fake.command, "run", "--env=QT_SCALE_FACTOR=3", "--env=QT_QPA_PLATFORM=xcb", "org.prismlauncher.PrismLauncher", f"--dir={folder}",
            "-qwindowgeometry", "1280x720+0+0",
        ])

    def test_eden_starts_in_each_accounts_folder_full_screen_on_x11_and_scaled_for_a_tv(self):
        folder = self.home / f".var/app/dev.eden_emu.eden/data/eden-steam-{ALPHA}"
        games = self.home / "Games" / "Switch"
        x11 = ["--nosocket=fallback-x11", "--socket=x11", "--env=QT_QPA_PLATFORM=xcb"]
        argv, _ = self.launch("eden", "--steam-account", str(ALPHA))
        self.assertEqual(argv, [self.fake.command, "run", f"--cwd={folder}", f"--filesystem={games}:ro", *x11, "dev.eden_emu.eden", "-f"])
        settings = (folder / "user/config/qt-config.ini").read_text()
        self.assertIn(f"Paths\\gamedirs\\4\\path={games}\nPaths\\gamedirs\\4\\deep_scan=true\nPaths\\gamedirs\\size=4\n", settings)
        self.assertTrue(games.is_dir())
        self.assertEqual((folder / "user/keys").resolve(), (self.home / ".var/app/dev.eden_emu.eden/data/eden/keys").resolve())
        with self.game_mode(size=(3840, 2160)):
            argv, _ = self.launch("eden", "--steam-account", str(ALPHA))
        self.assertEqual(argv, [
            self.fake.command, "run", f"--cwd={folder}", f"--filesystem={games}:ro", "--env=QT_SCALE_FACTOR=3", *x11,
            "dev.eden_emu.eden", "-f", "-qwindowgeometry", "1280x720+0+0",
        ])
        self.assertEqual((folder / "user/config/qt-config.ini").read_text().count(str(games)), 1)
        self.install("eden")
        _fakes.set_setting(self.paths.settings, cli.PER_ACCOUNT, "0")
        argv, _ = self.launch("eden", "--steam-account", str(ALPHA))
        self.assertEqual(argv[2:], [f"--filesystem={games}:ro", *x11, "dev.eden_emu.eden", "-f"])
        self.assertIn(f"path={games}\n", (self.home / ".var/app/dev.eden_emu.eden/config/eden/qt-config.ini").read_text())

    def test_eden_runs_docked_at_a_tvs_size_and_handheld_below_it_in_game_mode(self):
        settings = self.home / f".var/app/dev.eden_emu.eden/data/eden-steam-{ALPHA}/user/config/qt-config.ini"

        def mode(game_mode=False, size=(3840, 2160)):
            with mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=game_mode), \
                    mock.patch("nonsteamapps.display.screen_size", return_value=size):
                self.launch("eden", "--steam-account", str(ALPHA))
            text = settings.read_text()
            return text[text.index("[System]"):] if "[System]" in text else None

        self.install("eden")
        self.assertIsNone(mode())
        self.assertEqual(mode(True, (1280, 800)), "[System]\nuse_docked_mode\\default=false\nuse_docked_mode=0\n")
        self.assertEqual(mode(True), "[System]\nuse_docked_mode\\default=false\nuse_docked_mode=1\n")
        self.assertEqual(mode(True, None), "[System]\nuse_docked_mode\\default=false\nuse_docked_mode=1\n")
        _fakes.set_setting(self.paths.settings, launch.EDEN_CONSOLE_MODE, "handheld")
        self.assertEqual(mode(), "[System]\nuse_docked_mode\\default=false\nuse_docked_mode=0\n")
        _fakes.set_setting(self.paths.settings, launch.EDEN_CONSOLE_MODE, "off")
        self.assertEqual(mode(True), "[System]\nuse_docked_mode\\default=false\nuse_docked_mode=0\n")
        self.assertIn("[UI]\n", settings.read_text())

    def test_each_start_runs_eden_and_eden_nx2_on_vulkan_even_after_eden_fell_back_to_opengl(self):
        vulkan = "[Renderer]\nbackend\\default=true\nbackend=1\nvulkan_device\\default=true\nvulkan_device=0\n"
        astc = "accelerate_astc\\default=true\naccelerate_astc=1\nastc_recompression\\default=false\nastc_recompression=2\n"
        eden = self.home / f".var/app/dev.eden_emu.eden/data/eden-steam-{ALPHA}/user/config/qt-config.ini"
        edennx2 = self.home / f".var/app/{nx2.APP_ID}/data/eden-steam-{ALPHA}/user/config/qt-config.ini"
        self.launch("eden", "--steam-account", str(ALPHA))
        self.launch("edennx2", "--steam-account", str(ALPHA))
        self.assertTrue(eden.read_text().endswith("\n\n" + vulkan))
        self.assertIn(vulkan + astc, edennx2.read_text())
        eden.write_text(eden.read_text().replace("backend\\default=true\nbackend=1", "backend\\default=false\nbackend=0"))
        self.launch("eden", "--steam-account", str(ALPHA))
        self.assertIn(vulkan, eden.read_text())
        self.assertNotIn("backend=0", eden.read_text())
        self.paths.settings.parent.mkdir(parents=True, exist_ok=True)
        self.paths.settings.write_text(f"{cli.PER_ACCOUNT}=0\n")
        self.launch("eden", "--steam-account", str(ALPHA))
        self.assertIn(vulkan, (self.home / ".var/app/dev.eden_emu.eden/config/eden/qt-config.ini").read_text())

    def test_eden_nx2_takes_the_keys_installed_in_eden_so_that_it_does_not_ask_for_them(self):
        eden = self.home / ".var/app/dev.eden_emu.eden/data/eden/keys"
        edennx2 = self.home / f".var/app/{nx2.APP_ID}/data/eden/keys"
        self.launch("edennx2", "--steam-account", str(ALPHA))
        self.assertEqual(sorted(path.name for path in edennx2.iterdir()), [])
        self.launch("eden", "--steam-account", str(BETA))
        (eden / "prod.keys").write_text("header_key = 00\n")
        self.launch("edennx2", "--steam-account", str(ALPHA))
        account = self.home / f".var/app/{nx2.APP_ID}/data/eden-steam-{ALPHA}/user/keys"
        self.assertEqual([(path.name, path.read_text()) for path in account.iterdir()], [("prod.keys", "header_key = 00\n")])
        self.launch("eden", "--steam-account", str(ALPHA))
        self.assertEqual(sorted(path.name for path in eden.iterdir()), ["prod.keys"])

    def test_the_proton_tools_start_with_a_tv_set_up_and_reach_every_steam_library(self):
        library = self.tmp / "SD Card"
        library.mkdir()
        (self.root / "steamapps").mkdir()
        (self.root / "steamapps/libraryfolders.vdf").write_text(
            f'"libraryfolders" {{ "0" {{ "path" "{self.root}" }} "1" {{ "path" "{library}" }} "2" {{ "path" "/run/media/gone" }} }}\n'
        )
        argv, _ = self.launch("protonup", "--steam-account", str(ALPHA))
        self.assertEqual(argv, [
            self.fake.command, "run", "--env=PUPGUI2_DISABLE_GAMEPAD=1", f"--filesystem={self.root}", f"--filesystem={library}", "net.davidotek.pupgui2",
        ])
        config_ini = self.home / ".var/app/net.davidotek.pupgui2/config/pupgui/config.ini"
        self.assertEqual(config_ini.read_text(), "[pupgui2]\ntheme=steam\n")
        config_ini.write_text("[pupgui2]\ntheme = light\n\n[pupgui]\ninstalldir = /home/deck/.steam/root/compatibilitytools.d/\n")
        with self.game_mode(1080), \
                mock.patch.dict(os.environ, {"STEAM_COMPAT_DATA_PATH": "/somewhere/compatdata/1245620"}):
            argv, _ = self.launch("protonup", "--steam-account", str(ALPHA))
            self.assertEqual(argv[2:5], ["--env=QT_SCALE_FACTOR=1.5", "--env=PUPGUI2_DISABLE_GAMEPAD=1", "--env=QT_QPA_PLATFORM=xcb"])
            argv, _ = self.launch("protontricks", "--steam-account", str(ALPHA))
            self.assertEqual(argv, [
                self.fake.command, "run", "--env=GDK_DPI_SCALE=1.5", "--env=GDK_BACKEND=x11", f"--filesystem={self.root}", f"--filesystem={library}",
                "com.github.Matoking.protontricks", "--no-term", "--gui",
            ])
            self.assertNotIn("STEAM_COMPAT_DATA_PATH", os.environ)
        self.assertIn("theme = light", config_ini.read_text())
        self.install("protonup")
        self.assertEqual(config_ini.read_text(), "[pupgui2]\ntheme=steam\n\n[pupgui]\ninstalldir = /home/deck/.steam/root/compatibilitytools.d/\n")
        self.assertIn("Put back ProtonUp-Qt's TV settings (1 data folder)", self.errors)

    def test_winetricks_starts_from_flathubs_wine_with_the_tools_layout_and_leaves_as_it_came(self):
        self.install("winetricks")
        self.assertEqual(self.fake.calls("install")[-1][-2:], ["flathub", "org.winehq.Wine//stable"])
        self.assertEqual(self.fake.apps()["org.winehq.Wine"]["branch"], "stable")
        self.assertIn("Installing Winetricks from Flathub (org.winehq.Wine//stable)", self.errors)
        argv, _ = self.launch("winetricks", "--steam-account", str(ALPHA))
        self.assertEqual(argv, [self.fake.command, "run", "--command=winetricks", "org.winehq.Wine"])
        with self.game_mode(2160):
            argv, _ = self.launch("winetricks", "--steam-account", str(ALPHA))
        self.assertEqual(argv, [self.fake.command, "run", "--command=winetricks", "--env=GDK_SCALE=3", "--env=GDK_BACKEND=x11", "org.winehq.Wine"])
        self.assertEqual(self.run_cli("remove", "winetricks", "--yes"), 0, self.errors)
        self.assertEqual(self.fake.calls("uninstall")[0][-1], "org.winehq.Wine//stable")
        self.assertNotIn("org.winehq.Wine", self.fake.apps())

    def test_discord_vlc_and_bottles_get_layouts_of_their_own(self):
        folder = _fakes.add_controller_templates(self.root)
        self.install("discord", "vlc", "bottles")
        config = vdf.loads_text((steam_controller_config(self.root, BETA) / "configset_controller_neptune.vdf").read_text()).get("controller_config")
        for name, slug in (("discord", "discord"), ("vlc", "vlc"), ("bottles", "bottles")):
            self.assertTrue((folder / f"controller_xboxone_nonsteamapps_{slug}.vdf").is_file(), slug)
            self.assertEqual(config.get(name).get("template"), f"controller_neptune_nonsteamapps_{slug}.vdf")

    def test_prism_gets_the_minecraft_layout(self):
        folder = _fakes.add_controller_templates(self.root)
        self.install("prism")
        self.assertTrue((folder / "controller_xboxone_nonsteamapps_minecraft.vdf").is_file())
        config = steam_controller_config(self.root, BETA)
        entry = vdf.loads_text((config / "configset_controller_neptune.vdf").read_text()).get("controller_config").get("prism launcher")
        self.assertEqual(entry.get("template"), "controller_neptune_nonsteamapps_minecraft.vdf")
        self.assertIn("Prism Launcher asks for a language and the Microsoft account", self.errors)
        self.assertEqual(self.run_cli("remove", "prism", "--yes"), 0, self.errors)
        self.assertFalse((folder / "controller_xboxone_nonsteamapps_minecraft.vdf").exists())

    def test_keeping_the_sandbox_hides_game_mode_from_vacuumtube_only(self):
        os.environ.update({"SteamOS": "1", "SteamGamepadUI": "1"})
        self.launch("youtube", "--steam-account", str(ALPHA))
        self.assertEqual(os.environ.get("SteamGamepadUI"), "1")
        self.paths.settings.parent.mkdir(parents=True, exist_ok=True)
        self.paths.settings.write_text(f"{launch.GAME_MODE_SANDBOX}=1\n")
        self.launch("element", "--steam-account", str(ALPHA))
        self.assertEqual(os.environ.get("SteamGamepadUI"), "1")
        argv, _ = self.launch("youtube", "--steam-account", str(ALPHA))
        self.assertNotIn("SteamGamepadUI", os.environ)
        self.assertEqual(os.environ["SteamOS"], "1")
        self.assertEqual(argv[3], "--fullscreen")

    def test_unknown_or_missing_app(self):
        self.assertEqual(self.run_cli("launch", "kodi"), 1)
        self.assertEqual(self.run_cli("launch", "--steam-account", "1"), 1)


class LogTests(unittest.TestCase):
    """The file that takes what the launcher and the app print, from a start in an interpreter of its own."""

    START = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from nonsteamapps import launch
launch._redirect(Path(sys.argv[2]))
print("the launcher")
print("a warning", file=sys.stderr)
os.execvp("sh", ["sh", "-c", "echo the app; exit 7"])
"""

    def setUp(self):
        self.log = Path(self.enterContext(tempfile.TemporaryDirectory())) / "state" / "youtube.log"

    def start(self):
        app = subprocess.run([sys.executable, "-B", "-c", self.START, str(_paths.LIB), str(self.log)], capture_output=True, text=True)
        self.assertEqual((app.returncode, app.stdout, app.stderr), (7, "", ""))

    def test_a_start_keeps_the_log_of_the_one_before(self):
        self.start()
        self.log.write_text(self.log.read_text() + "the first start\n")
        self.start()
        self.assertEqual(self.log.read_text(), "the launcher\na warning\nthe app\n")
        self.assertEqual(self.log.with_name("youtube.log.1").read_text(), "the launcher\na warning\nthe app\nthe first start\n")

    @_fakes.not_emulated
    def test_the_app_starts_with_no_room_for_a_line_and_with_no_folder_for_the_log(self):
        with _fakes.full_disk():
            self.start()
        self.assertEqual(self.log.read_bytes(), b"")
        self.log.unlink()
        self.log.parent.rmdir()
        self.log.parent.write_text("a file")
        self.start()


class CollectionCase(CliTestCase):
    def storage(self, account):
        return collection.storage_file(self.root, account)

    def stored(self, account, ident=None):
        return {key: value for key, value in json.loads(self.storage(account).read_text())}[f"user-collections.{ident or cli._collection_id()}"]


class CollectionTests(CollectionCase):

    def test_every_app_goes_in_this_devices_own_collection_in_every_account(self):
        self.install("youtube", "jellyfin", "localsend")
        label = f"NonSteamApps ({device.current().name})"
        self.assertEqual(cli._collection_id(), f"nonsteamapps-{device.device_tag('5ca1ab1e0ddba11d0e5f00d5ca1ab1e0')}")
        for account in (ALPHA, BETA):
            appids = sorted(steam.to_unsigned32(entry.get("appid")) for entry in self.entries(account).values())
            self.assertEqual(sorted(collection.members(self.storage(account), cli._collection_id())), appids)
            self.assertEqual(json.loads(self.stored(account)["value"])["name"], label)
            stored = {key: value for key, value in json.loads(self.storage(account).read_text())}
            for key, original in _fakes.USER_COLLECTIONS:
                self.assertEqual(stored[key], original)
            self.assertNotIn("user-collections.nonsteamapps", stored)
        self.assertIn(f'Put YouTube, Jellyfin and LocalSend in the "{label}" collection', self.errors)
        youtube = steam.to_unsigned32(self.entries(ALPHA)["YouTube"].get("appid"))
        self.assertEqual(self.run_cli("remove", "youtube", "--yes"), 0, self.errors)
        self.assertNotIn(youtube, collection.members(self.storage(ALPHA), cli._collection_id()))
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        for account in (ALPHA, BETA):
            self.assertTrue(self.stored(account)["is_deleted"])

    def test_the_artwork_goes_in_after_what_the_next_steam_reads_as_it_starts(self):
        real, there = steam.ArtworkRecord.write, []

        def write(record, path, data):
            there.append([(len(self.entries(account)), len(collection.members(self.storage(account), cli._collection_id())))
                          for account in (ALPHA, BETA)])
            real(record, path, data)

        with mock.patch.object(steam.ArtworkRecord, "write", write):
            self.install("youtube", "vlc")
        self.assertEqual(there[0], [(2, 2), (2, 2)])

    def test_the_setting_names_the_collection_or_turns_it_off(self):
        self.install("youtube")
        _fakes.set_setting(self.paths.settings, cli.COLLECTION, "Living room")
        self.install("youtube")
        self.assertEqual(json.loads(self.stored(ALPHA)["value"])["name"], f"Living room ({device.current().name})")
        _fakes.set_setting(self.paths.settings, cli.COLLECTION, "")
        self.install("youtube")
        self.assertEqual(collection.members(self.storage(ALPHA), cli._collection_id()), [])

    def test_an_account_steam_has_not_set_up_is_reported(self):
        damaged = self.storage(BETA)
        damaged.write_text("{broken")
        self.install("youtube")
        self.assertIn("Steam's collections for P222 are not there yet, or cannot be read; open Steam with that account once", self.errors)
        self.assertEqual((damaged.read_text(), len(collection.members(self.storage(ALPHA), cli._collection_id()))), ("{broken", 1))
        shutil.rmtree(damaged.parent)
        self.install("youtube")
        self.assertIn("Steam's collections for P222 are not there yet", self.errors)
        shutil.rmtree(self.storage(ALPHA).parent)
        self.install("youtube")
        self.assertIn("Steam's collections for P111 and P222 are not there yet", self.errors)
        self.assertNotIn(" collection\n", self.errors)


class SharedAppIdTests(CollectionCase):
    """Installs from before 2.52.0, whose shortcuts had the same app IDs on every device."""

    def share(self, *app_ids):
        """Make the shortcuts of ``app_ids`` as NonSteamApps 2.51 made them on every device, in the collection all devices shared."""
        old = {}
        for app in cli._choose(list(app_ids)):
            shared = self.paths.shared_app_link(app.id)
            shared.symlink_to(os.path.relpath(self.paths.launcher, shared.parent))
            spec = dataclasses.replace(cli._spec(self.paths, app), exe=str(shared))
            for account, before, after in _fakes.change(steam.move_shortcut, self.root, [ALPHA, BETA], [str(self.paths.app_link(app.id))], spec):
                old.setdefault(account, []).append(after)
        for account in (ALPHA, BETA):
            path = collection.storage_file(self.root, account)
            collection.delete(path, cli._collection_id())
            collection.update(path, collection.SHARED_ID, "NonSteamApps", add=old[account])
        return old

    def appids(self, account):
        return {name: steam.to_unsigned32(entry.get("appid")) for name, entry in self.entries(account).items()}

    def test_an_update_gives_the_shortcuts_this_devices_own_app_ids_and_keeps_what_the_user_chose(self):
        self.install("youtube", "chiaki")
        old = self.share("youtube", "chiaki")
        shortcuts = steam.ShortcutsFile.load(steam.shortcuts_path(self.root, ALPHA))
        shortcuts.find(str(self.paths.shared_app_link("youtube")))[0].set("AppName", "My Tube")
        shortcuts.save()
        grid = steam.config_dir(self.root, ALPHA) / "grid"
        shared = self.appids(ALPHA)["My Tube"]
        (grid / f"{shared}_hero.png").write_bytes(b"chosen in Steam")
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertIn(f"Gave this {device.current().name}'s shortcuts app IDs of their own, so that Steam plays them here", self.errors)
        for account in (ALPHA, BETA):
            entries = self.entries(account)
            self.assertEqual({str(entry.get("Exe")) for entry in entries.values()},
                             {f'"{self.paths.app_link("youtube")}"', f'"{self.paths.app_link("chiaki")}"'})
            for name, appid in self.appids(account).items():
                self.assertEqual(appid, steam.shortcut_appid(str(entries[name].get("Exe")), name))
                self.assertNotIn(appid, old[account])
            self.assertEqual(sorted(collection.members(self.storage(account), cli._collection_id())), sorted(self.appids(account).values()))
            self.assertTrue(self.stored(account, collection.SHARED_ID)["is_deleted"])
        new = self.appids(ALPHA)["My Tube"]
        self.assertEqual((grid / f"{new}_hero.png").read_bytes(), b"chosen in Steam")
        self.assertFalse(any(path.name.startswith(str(shared)) for path in grid.iterdir()))
        self.assertTrue(self.paths.app_link("youtube").is_symlink())
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertNotIn("app IDs of their own", self.errors)
        self.assertEqual(self.appids(ALPHA)["My Tube"], new)

    def test_a_resolution_chosen_in_steam_moves_with_its_shortcut(self):
        self.install("youtube")
        old, path = self.share("youtube")[ALPHA][0], _fakes.make_localconfig(self.root, ALPHA)
        path.write_text(vdf.edit_block(path.read_text(errors="surrogateescape"), (*resolution.SHORTCUTS, str(old)),
                                       lambda entry: entry.set(resolution.KEY, "1920x1080") or True), errors="surrogateescape")
        self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertEqual(resolution.described(self.root, ALPHA), {self.appids(ALPHA)["YouTube"]: "1920x1080, chosen in Steam"})

    def test_shortcuts_on_the_shared_link_are_found_removed_and_shown_until_then(self):
        self.install("youtube")
        old = self.share("youtube")
        self.assertEqual(self.run_cli("steam", "status", "youtube"), 0, self.errors)
        self.assertIn(f'present "YouTube" (app ID {old[ALPHA][0]})', self.output)
        self.assertEqual(self.run_cli("remove", "youtube", "--yes"), 0, self.errors)
        self.assertEqual(self.entries(ALPHA), {})
        self.assertEqual(collection.members(self.storage(ALPHA), collection.SHARED_ID), [])
        self.assertFalse(self.paths.shared_app_link("youtube").is_symlink())

    def test_doctor_says_what_they_do_and_an_update_puts_it_right(self):
        self.install("youtube", "chiaki")
        self.share("youtube", "chiaki")
        self.assertEqual(self.run_cli("doctor"), 0, self.errors)
        self.assertIn("1 problem\n\n 1. Steam may offer to stream YouTube and chiaki-ng from another device rather than start them here: "
                      "their shortcuts are from before NonSteamApps 2.52, when an app had the same ID on every device.\n"
                      f"    To put that right, run: {self.paths.command} update\n", self.output)
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertEqual(self.run_cli("doctor"), 0, self.errors)
        self.assertIn("Nothing that doctor checks is wrong", self.output)

    def test_a_new_install_or_steam_add_moves_them_too(self):
        self.install("youtube")
        old = self.share("youtube")
        self.assertEqual(self.run_cli("steam", "add", "youtube"), 0, self.errors)
        [appid] = self.appids(ALPHA).values()
        self.assertNotEqual(appid, old[ALPHA][0])
        self.assertEqual(collection.members(self.storage(ALPHA), cli._collection_id()), [appid])


class FormerDeviceTests(CollectionCase):
    """A home folder kept while the device was set up afresh, whose machine ID, and so its tag, is new."""

    def setUp(self):
        super().setUp()
        self.install("youtube", "vlc")
        self.old = {account: sorted(self.ids(account)) for account in (ALPHA, BETA)}
        self.former = cli._collection_id()
        self.former_link = self.paths.app_link("youtube")
        machine = self.tmp / "machine-id"
        machine.write_text("f" * 32 + "\n")
        self.enterContext(mock.patch.dict(os.environ, {device.MACHINE_ID_VARIABLE: str(machine)}))
        self.assertNotEqual(self.paths.app_link("youtube"), self.former_link)

    def ids(self, account):
        return [steam.to_unsigned32(entry.get("appid")) for entry in steam.ShortcutsFile.load(steam.shortcuts_path(self.root, account)).entries()]

    def exes(self, account):
        return sorted(steam.ShortcutsFile.entry_exe(entry) for entry in steam.ShortcutsFile.load(steam.shortcuts_path(self.root, account)).entries())

    def assert_only_its_own(self):
        for account in (ALPHA, BETA):
            self.assertEqual(self.exes(account), sorted(str(self.paths.app_link(name)) for name in ("youtube", "vlc")))
            self.assertFalse(set(self.ids(account)) & set(self.old[account]))
            self.assertTrue(self.stored(account, self.former)["is_deleted"])
            self.assertEqual(sorted(collection.members(self.storage(account), cli._collection_id())), sorted(self.ids(account)))
            grid = steam.config_dir(self.root, account) / "grid"
            self.assertFalse([path.name for path in grid.iterdir() if path.name.startswith(tuple(map(str, self.old[account])))])

    def duplicate(self):
        """Add this device's own shortcuts beside the former ones, as 3.6.0 did."""
        with mock.patch("nonsteamapps.cli._former_exes", return_value={}):
            self.assertEqual(self.run_cli("steam", "add"), 0, self.errors)
        self.assertEqual(len(self.exes(ALPHA)), 4)

    def test_an_update_or_install_moves_the_former_shortcuts_rather_than_adding_more(self):
        for command in (("update", "--yes", "--no-restart-steam"), ("steam", "add")):
            self.assertEqual(self.run_cli(*command), 0, self.errors)
            self.assert_only_its_own()

    def test_an_update_removes_duplicates_made_before_and_leaves_other_shortcuts(self):
        self.duplicate()
        shortcuts = steam.ShortcutsFile.load(steam.shortcuts_path(self.root, BETA))
        shortcuts.upsert(steam.ShortcutSpec("YouTube", "/usr/bin/flatpak", "/usr/bin", "run rocks.shy.VacuumTube"))
        shortcuts.save()
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertEqual(self.errors.count("removed 2 duplicate shortcuts, left from before"), 2)
        self.assertIn("/usr/bin/flatpak", self.exes(BETA))
        shortcuts = steam.ShortcutsFile.load(steam.shortcuts_path(self.root, BETA))
        shortcuts.remove("/usr/bin/flatpak")
        shortcuts.save()
        self.assert_only_its_own()
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertIn("The Steam library is up to date", self.errors)

    def test_another_kind_of_devices_collection_is_left_to_it(self):
        path = self.storage(ALPHA)
        collection.update(path, self.former, "NonSteamApps (Steam Deck)")
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertEqual(sorted(collection.members(path, self.former)), self.old[ALPHA])

    def test_doctor_reports_them_and_a_removal_takes_both(self):
        self.duplicate()
        self.assertEqual(self.run_cli("doctor"), 0, self.errors)
        self.assertIn("so they may be listed twice", self.output)
        self.assertEqual(self.run_cli("remove", "youtube", "--yes"), 0, self.errors)
        self.assertEqual(len(self.exes(ALPHA)), 2)
        self.assertFalse(self.former_link.is_symlink())


class FirewallTests(CliTestCase):
    def test_localsend_gets_its_port_while_installed(self):
        self.wall.set(running=True)
        self.install("localsend")
        for permanent in (True, False):
            self.assertEqual(self.wall.ports(permanent=permanent), ["53317/tcp", "53317/udp"])
        self.assertIn("Opened port 53317 (TCP and UDP) in the firewall for LocalSend", self.errors)
        self.assertEqual(config.Record.load(self.paths.record).opened_ports("localsend"), {"public": ["53317/tcp", "53317/udp"]})
        changes = len(self.wall.changes())
        self.install("localsend")
        self.assertEqual(len(self.wall.changes()), changes)
        self.assertEqual(self.run_cli("doctor", "--all"), 0, self.errors)
        self.assertIn("firewalld running; LocalSend's port 53317 (TCP and UDP) open", self.output)
        self.assertEqual(self.run_cli("remove", "localsend", "--yes"), 0, self.errors)
        self.assertEqual((self.wall.ports(), self.wall.ports(permanent=False)), ([], []))
        self.assertIn("Closed port 53317 (TCP and UDP), which NonSteamApps opened for LocalSend", self.errors)

    def test_a_stop_at_the_next_question_leaves_the_port_known_so_that_the_uninstall_closes_it(self):
        self.wall.set(running=True)
        (self.paths.program / "lib" / "nonsteamapps" / "__init__.py").touch()
        with mock.patch("nonsteamapps.cli._add_polkit_actions", side_effect=KeyboardInterrupt):
            self.assertEqual(self.run_cli("install", "localsend", "bitwarden", "--yes"), 130, self.errors)
        self.assertEqual(self.wall.ports(), ["53317/tcp", "53317/udp"])
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertEqual((self.wall.ports(), self.wall.ports(permanent=False)), ([], []))

    def test_nothing_is_opened_without_a_running_firewall_or_for_other_apps(self):
        self.install("localsend")
        self.wall.set(running=True)
        self.install("youtube", "element")
        self.assertEqual(self.wall.changes(), [])
        self.assertEqual(self.run_cli("doctor", "--all"), 0, self.errors)
        self.assertIn("LocalSend's port 53317 (TCP and UDP) closed in public; to open it, run: ~/.local/share/nonsteamapps/bin/nonsteamapps install localsend", self.output)

    def test_without_sudo_the_commands_to_run_are_shown(self):
        self.wall.set(running=True, active=("home", "public"))
        with mock.patch.dict(os.environ, {"FAKE_SUDO_FAIL": "1"}):
            self.assertEqual(self.run_cli("install", "localsend", "--no-auto-update"), 1, self.errors)
        self.assertIn("Could not open port 53317 (TCP and UDP) for LocalSend (sudo: a password is required)", self.errors)
        self.assertIn("==> Installed, with something left to do\n", self.errors)
        self.assertTrue(self.errors.endswith(
            "\nwarning: Port 53317 (TCP and UDP) stays closed, so other devices cannot reach LocalSend. To try again, run: "
            f"{self.paths.command} install localsend --no-auto-update\n"), self.errors)
        self.assertIn("sudo firewall-cmd --permanent --zone=home --add-port=53317/tcp --add-port=53317/udp", self.errors)
        self.assertIn("sudo firewall-cmd --zone=public --add-port=53317/tcp --add-port=53317/udp", self.errors)
        self.assertEqual(config.Record.load(self.paths.record).opened_ports("localsend"), {})
        self.install("localsend")
        self.assertEqual(self.wall.ports("home"), ["53317/tcp", "53317/udp"])
        self.assertEqual(self.wall.ports("public"), ["53317/tcp", "53317/udp"])

    def test_a_locked_password_keeps_the_port_closed_without_asking_sudo(self):
        self.wall.set(running=True)
        with mock.patch.dict(os.environ, {"FAKE_PASSWD_STATE": "L"}):
            self.assertEqual(self.run_cli("install", "localsend"), 1, self.errors)
            self.assertEqual(self.wall.changes(), [])
            closed = ("Port 53317 (TCP and UDP) stays closed, so other devices cannot reach LocalSend: your account, deck, has a locked "
                      "password, which sudo takes no answer for: set one with passwd in Konsole. After that, run: "
                      f"{self.paths.command} install localsend\n")
            self.assertLess(self.errors.index(f"    {closed}"), self.errors.index("==> Installing LocalSend"))
            self.assertTrue(self.errors.endswith(f"warning: {closed}"), self.errors)
            self.assertEqual(self.run_cli("doctor", "--all"), 0, self.errors)
            self.assertIn("deck has a locked password; for sudo, set one with passwd in Konsole", self.output)

    def test_only_an_account_with_a_password_is_told_that_sudo_asks_for_it(self):
        self.wall.set(running=True)
        for state, asks in (("P", " sudo asks for the password of your account, deck"), ("NP", "")):
            with self.subTest(state), mock.patch.dict(os.environ, {"FAKE_PASSWD_STATE": state}), \
                    mock.patch("nonsteamapps.ui.confirm", return_value=False) as confirm:
                self.assertEqual(self.run_cli("install", "localsend"), 0, self.errors)
                confirm.assert_any_call(f"Open port 53317 (TCP and UDP) in the firewall, so other devices can reach LocalSend?{asks}",
                                        default=True)

    def test_wrong_passwords_are_explained(self):
        self.wall.set(running=True)
        with mock.patch.dict(os.environ, {"FAKE_SUDO_FAIL": "wrong"}):
            self.assertEqual(self.run_cli("install", "localsend"), 1, self.errors)
        self.assertIn("Could not open port 53317 (TCP and UDP) for LocalSend (sudo: 3 incorrect password attempts). sudo asks for the password "
                      "of your account, deck, the one set with passwd in Konsole, not your Steam password; after 3 wrong ones, SteamOS refuses "
                      "even the right one for 10 minutes. To do it yourself, run:", self.errors)
        self.assertEqual(config.Record.load(self.paths.record).opened_ports("localsend"), {})

    def test_keeping_the_app_keeps_its_port(self):
        self.wall.set(running=True)
        self.install("localsend")
        self.assertEqual(self.run_cli("remove", "localsend", "--keep-app", "--yes"), 0, self.errors)
        self.assertEqual(self.wall.ports(), ["53317/tcp", "53317/udp"])
        with mock.patch.dict(os.environ, {"FAKE_SUDO_FAIL": "1"}):
            self.assertEqual(self.run_cli("remove", "localsend", "--yes"), 0, self.errors)
        self.assertIn("Could not close port 53317 (TCP and UDP), which NonSteamApps opened for LocalSend", self.errors)
        self.assertEqual(self.wall.ports(), ["53317/tcp", "53317/udp"])
        self.assertEqual(self.run_cli("remove", "localsend", "--yes"), 0, self.errors)
        self.assertEqual((self.wall.ports(), self.fake.apps()), ([], {}))

    def test_an_uninstall_closes_the_port_of_an_app_that_was_kept(self):
        self.wall.set(running=True)
        self.install("localsend", "youtube")
        self.assertEqual(self.run_cli("remove", "localsend", "--keep-app", "--yes"), 0, self.errors)
        (self.paths.program / "lib" / "nonsteamapps" / "__init__.py").touch()
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertEqual((self.wall.ports(), list(self.fake.apps())), ([], ["org.localsend.localsend_app"]))


class BitwardenLinkTests(CliTestCase):
    def policy(self):
        return self.home / "polkit" / "etc" / "polkit-1" / "actions" / "com.bitwarden.Bitwarden.policy"

    def host(self, folder):
        path = folder / "NativeMessagingHosts" / "com.8bit.bitwarden.json"
        return json.loads(path.read_text()) if path.exists() else None

    def test_bitwarden_and_its_extension_in_helium_are_linked_and_unlinked_with_bitwarden(self):
        own = self.home / ".config" / "net.imput.helium"
        self.install("helium")
        self.launch("helium", "--steam-account", str(ALPHA))
        profile = self.paths.profile("helium", ALPHA)
        self.assertIsNone(self.host(profile))
        self.assertFalse(self.policy().exists())
        self.install("bitwarden")
        expected = {"name": "com.8bit.bitwarden", "description": "Bitwarden's desktop app, through NonSteamApps",
                    "path": str(self.paths.program / "share" / "bitwarden" / "desktop-proxy"), "type": "stdio",
                    "allowed_origins": ["chrome-extension://nngceckbapebfimnlniiiahkandclblb/"]}
        self.assertEqual((self.host(profile), self.host(own)), (expected, expected))
        self.assertIn("Bitwarden's extension in Helium can reach Bitwarden's desktop app", self.errors)
        self.assertEqual(self.policy().read_text(), (_paths.ROOT / "src/share/bitwarden/com.bitwarden.Bitwarden.policy").read_text())
        self.assertIn("Added Bitwarden's polkit action, so that Bitwarden can unlock with your password in Desktop Mode", self.errors)
        self.assertEqual(config.Record.load(self.paths.record).polkit_action("bitwarden"), str(self.policy()))
        self.assertEqual(self.run_cli("doctor", "--all"), 0, self.errors)
        self.assertIn("Bitwarden's com.bitwarden.Bitwarden.unlock present", self.output)
        self.install("bitwarden")
        self.assertNotIn("polkit action", self.errors)
        self.launch("helium", "--steam-account", str(BETA))
        self.assertEqual(self.host(self.paths.profile("helium", BETA)), expected)
        self.assertEqual(self.run_cli("remove", "bitwarden", "--yes"), 0, self.errors)
        self.assertEqual((self.host(profile), self.host(own)), (None, None))
        self.assertIn("Bitwarden's extension in Helium no longer reaches Bitwarden's desktop app", self.errors)
        self.assertFalse(self.policy().exists())
        self.assertIn("Removed Bitwarden's polkit action, which NonSteamApps added", self.errors)

    def test_without_the_helium_browser_bitwarden_gets_its_polkit_action_and_no_host(self):
        self.install("bitwarden", "netflix")
        self.assertTrue(self.policy().exists())
        self.assertFalse((self.home / ".config" / "net.imput.helium").exists())

    def test_a_host_that_a_bitwarden_installed_some_other_way_wrote_for_helium_is_left_alone(self):
        own = self.home / ".config" / "net.imput.helium"
        theirs = {"name": "com.8bit.bitwarden", "description": "Bitwarden desktop <-> browser bridge", "type": "stdio",
                  "path": str(self.home / "Applications" / "Bitwarden" / "desktop_proxy"),
                  "allowed_origins": ["chrome-extension://nngceckbapebfimnlniiiahkandclblb/"]}
        (own / "NativeMessagingHosts").mkdir(parents=True)
        (own / "NativeMessagingHosts" / "com.8bit.bitwarden.json").write_text(json.dumps(theirs))
        self.install("helium")
        self.assertEqual(self.host(own), theirs)
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertEqual(self.host(own), theirs)

    def test_a_declined_question_or_a_missing_password_leave_the_action_out(self):
        answers = mock.patch("nonsteamapps.ui.confirm", side_effect=lambda question, default=False, unattended=None: "polkit" not in question)
        with answers:
            self.install("bitwarden")
        self.assertFalse(self.policy().exists())
        self.assertIn("Bitwarden unlocks with its master password or PIN. To change that, run: ~/.local/share/nonsteamapps/bin/nonsteamapps install bitwarden", self.errors)
        with mock.patch.dict(os.environ, {"FAKE_SUDO_FAIL": "1"}):
            self.assertEqual(self.run_cli("install", "bitwarden", "--no-auto-update"), 1, self.errors)
        self.assertTrue(self.errors.endswith(
            "\nwarning: Without its polkit action, Bitwarden unlocks with its master password or PIN. To try again, run: "
            f"{self.paths.command} install bitwarden --no-auto-update\n"), self.errors)
        self.assertIn("Could not add Bitwarden's polkit action (sudo: a password is required)", self.errors)
        self.assertIn(f"sudo install -D -m 644 {self.paths.program / 'share' / 'bitwarden' / 'com.bitwarden.Bitwarden.policy'} {self.policy()}",
                      self.errors)
        self.assertEqual(config.Record.load(self.paths.record).polkit_action("bitwarden"), "")
        self.assertEqual(self.run_cli("doctor", "--all"), 0, self.errors)
        self.assertIn("Bitwarden's com.bitwarden.Bitwarden.unlock missing; to add it, run: ~/.local/share/nonsteamapps/bin/nonsteamapps install bitwarden", self.output)

    def test_a_lockout_after_wrong_passwords_leaves_the_action_out_until_it_ends(self):
        now = datetime.datetime.now().replace(microsecond=0)
        record = self.tmp / "faillock"
        record.write_text("".join(f"{now - datetime.timedelta(minutes=ago):%Y-%m-%d %H:%M:%S} TTY   /dev/pts/0   V\n" for ago in (3, 2, 1)))
        with mock.patch.dict(os.environ, {"FAKE_FAILLOCK_RECORD": str(record)}):
            self.assertEqual(self.run_cli("install", "bitwarden"), 1, self.errors)
            self.assertFalse(self.policy().exists())
            self.assertIn("Bitwarden unlocks with its master password or PIN: after 3 wrong passwords, SteamOS "
                          "refuses your account's password, even the right one, for 9 more minutes. After that, run: ~/.local/share/nonsteamapps/bin/nonsteamapps install bitwarden", self.errors)
            self.assertEqual(self.run_cli("doctor", "--all"), 0, self.errors)
            self.assertIn("deck has a password; after 3 wrong passwords, SteamOS refuses your account's password, even the right one, for 9 "
                          "more minutes", self.output)
            record.write_text("")
            self.install("bitwarden")
        self.assertTrue(self.policy().exists())
        self.assertEqual(self.run_cli("doctor", "--all"), 0, self.errors)
        self.assertIn("deck has a password", self.output)
        self.assertNotIn("wrong passwords", self.output)

    def test_an_uninstall_takes_the_host_and_the_action_away(self):
        own = self.home / ".config" / "net.imput.helium"
        self.install("bitwarden", "helium")
        self.assertIsNotNone(self.host(own))
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertIsNone(self.host(own))
        self.assertFalse(self.policy().exists())


class ChooseToRemoveTests(CliTestCase):
    """The uninstaller and ``remove`` without names, asking someone at a terminal."""

    def answer(self, *yes):
        """Answer yes to each question that starts with one of ``yes``, and no to the rest; keep the questions asked."""
        self.asked = []

        def reply(question, default=False, unattended=None):
            self.asked.append(question)
            return question.startswith(yes)
        return mock.patch.multiple("nonsteamapps.ui", confirm=mock.Mock(side_effect=reply), interactive=mock.Mock(return_value=True))

    def test_the_uninstaller_can_remove_chosen_apps_and_keep_nonsteamapps(self):
        self.install("youtube", "netflix", "hbomax", "element")
        with self.answer("Remove any of the streaming apps", "Remove Netflix?", "Remove YouTube?"):
            self.assertEqual(self.run_cli("uninstall"), 0, self.errors)
        self.assertTrue(self.asked[0].startswith("Remove all of NonSteamApps: its Steam shortcuts and"))
        self.assertIn("Remove HBO Max?", self.asked)
        self.assertIn("Remove Element?", self.asked)
        self.assertEqual(self.asked[-1], "Also delete their sign-ins and data for every Steam account?")
        self.assertEqual(sorted(config.Record.load(self.paths.record).apps), ["element", "hbomax"])
        self.assertEqual(sorted(self.entries(ALPHA)), ["Element", "HBO Max"])
        self.assertTrue(self.paths.launcher.is_file())
        self.assertIn("Removed YouTube (VacuumTube) and Netflix (Helium) from Steam\n", self.errors)

    def test_the_uninstaller_names_what_it_keeps_and_what_it_removes_all_the_same(self):
        self.install("youtube", "netflix", "files")
        for option, whole in ((["--keep-apps"], "Netflix (Helium), keeping YouTube (VacuumTube) and Files (Dolphin) installed"),
                              ([], "YouTube (VacuumTube) and Netflix (Helium), keeping Files (Dolphin) installed")):
            with self.answer():
                self.assertEqual(self.run_cli("uninstall", *option), 0, self.errors)
            self.assertEqual(self.asked[0], f"Remove all of NonSteamApps: its Steam shortcuts and {whole}? "
                                            "Answer no to choose apps to remove instead")
        self.assertEqual(self.run_cli("uninstall", "--keep-apps", "--yes"), 0, self.errors)
        self.assertIn("rocks.shy.VacuumTube", self.flatpak.installed())
        self.assertFalse(self.paths.program.exists())

    def test_nothing_chosen_removes_nothing(self):
        self.install("youtube")
        with self.answer():
            self.assertEqual(self.run_cli("uninstall"), 0, self.errors)
            self.assertEqual(self.run_cli("remove"), 0, self.errors)
        self.assertIn("Nothing was removed", self.errors)
        self.assertEqual(list(config.Record.load(self.paths.record).apps), ["youtube"])

    def youtube_folder(self):
        folder = apps.by_id("youtube").home(self.home) / f"config/VacuumTube-steam-{ALPHA}"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def test_the_uninstaller_removes_everything_and_asks_about_sign_ins(self):
        self.install("youtube")
        folder = self.youtube_folder()
        with self.answer("Remove all of NonSteamApps"):
            self.assertEqual(self.run_cli("uninstall"), 0, self.errors)
        self.assertEqual(self.asked[-1], "Also delete every app's sign-ins and your settings?")
        self.assertFalse(self.paths.launcher.exists())
        self.assertTrue(folder.is_dir())
        self.assertTrue(self.paths.config.is_dir())

    def test_the_uninstaller_deletes_sign_ins_when_asked_to(self):
        self.install("youtube")
        folder = self.youtube_folder()
        with self.answer("Remove all of NonSteamApps", "Also delete"):
            self.assertEqual(self.run_cli("uninstall"), 0, self.errors)
        self.assertFalse(folder.exists())
        self.assertFalse(self.paths.config.exists())

    def test_remove_without_names_asks_about_each_installed_app_and_purge_skips_that_question(self):
        self.install("youtube", "element")
        with self.answer("Remove Element?"):
            self.assertEqual(self.run_cli("remove", "--purge"), 0, self.errors)
        self.assertEqual(self.asked, ["Remove YouTube?", "Remove Element?"])
        self.assertEqual(list(config.Record.load(self.paths.record).apps), ["youtube"])

    def test_without_a_terminal_remove_needs_the_apps_named(self):
        self.install("youtube")
        self.assertEqual(self.run_cli("remove"), 1)
        self.assertIn("name the apps to remove, for example: nonsteamapps remove youtube", self.errors)
        self.assertEqual(self.run_cli("remove", "--yes"), 1)


class CommandOnPathTests(CliTestCase):
    def test_the_install_links_the_command_and_puts_its_folder_on_path_once_and_the_uninstall_takes_both_away(self):
        bashrc = self.home / ".bashrc"
        bashrc.write_text("alias ls='ls --color=auto'\n")
        self.install("youtube")
        link = self.home / ".local/bin/nonsteamapps"
        self.assertTrue(link.is_symlink())
        self.assertTrue(os.path.samefile(link, self.paths.launcher))
        self.assertEqual(bashrc.read_text(), "alias ls='ls --color=auto'\n" + onpath.BLOCK)
        self.assertIn("Added the nonsteamapps command. To see what it does, open a new Konsole window and run: nonsteamapps\n", self.errors)
        link.unlink()
        self.install("youtube")
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertFalse(os.path.lexists(link))
        self.assertEqual(bashrc.read_text().count(onpath.BEGIN), 1)
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertEqual(bashrc.read_text(), "alias ls='ls --color=auto'\n")
        self.assertIn("Took the nonsteamapps command off your PATH", self.errors)

    def test_an_update_adds_the_command_to_an_install_without_it_and_someone_elses_stays(self):
        self.install("youtube")
        link = self.home / ".local/bin/nonsteamapps"
        link.unlink()
        link.write_text("#!/bin/sh\n")
        self.paths.command_record.unlink()
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertFalse(link.is_symlink())
        self.assertIn(f"{link} is not NonSteamApps', so it stays; run NonSteamApps as {self.paths.launcher}", self.errors)
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertEqual(link.read_text(), "#!/bin/sh\n")


class AroundTheAppsTests(CliTestCase):
    """What no app needs to run, where its folder cannot be written to, which here is a file."""

    def setUp(self):
        super().setUp()
        for folder in (self.home / ".local/bin", self.paths.systemd):
            folder.parent.mkdir(parents=True, exist_ok=True)
            folder.touch()
        self.command = (f"warning: The nonsteamapps command could not be added, so run NonSteamApps as {self.paths.launcher}: "
                        f"{self.home / '.local/bin'}: file exists\n")

    def test_the_apps_are_installed_and_in_steam_and_the_summary_says_what_failed(self):
        self.assertEqual(self.run_cli("install", "youtube", "--yes"), 1, self.errors)
        self.assertEqual(sorted(self.entries(ALPHA)), ["YouTube"])
        self.assertIn("==> Installed, with something left to do\n", self.errors)
        self.assertIn(f"    Updates:   by hand only. To update, run: {self.paths.command} update\n", self.errors)
        weekly = f"warning: The weekly update could not be set up: {self.paths.systemd}: file exists\n"
        self.assertTrue(self.errors.endswith(self.command + weekly), self.errors)

    def test_an_update_goes_on_to_steam(self):
        self.assertEqual(self.run_cli("install", "youtube", "--yes"), 1, self.errors)
        path = steam.shortcuts_path(self.root, ALPHA)
        shortcuts = steam.ShortcutsFile.load(path)
        shortcuts.find(str(self.paths.app_link("youtube")))[0].set("StartDir", '"/somewhere/else"')
        shortcuts.save()
        self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertIn(self.command, self.errors)
        self.assertEqual(self.entries(ALPHA)["YouTube"].get("StartDir"), f'"{self.paths.program}"')

    def test_a_bashrc_that_has_become_read_only_does_not_keep_nonsteamapps_installed(self):
        (self.home / ".local/bin").unlink()
        self.install("youtube")
        denied = PermissionError(errno.EACCES, "Permission denied", "/store/bashrc")
        with mock.patch("nonsteamapps.onpath.atomic_write_bytes", side_effect=denied):
            self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertIn("warning: The nonsteamapps command could not be taken off your PATH: /store/bashrc: permission denied\n", self.errors)
        self.assertFalse(self.paths.program.exists())


class NoServiceManagerTests(CliTestCase):
    """What systemd runs for NonSteamApps, in a session from which its manager cannot be reached."""

    def systemctl(self, *args):
        return subprocess.CompletedProcess(args, 1, "", "Failed to connect to bus: No medium found\n")

    def test_an_install_and_an_update_say_at_their_end_that_something_is_left(self):
        self.units.mkdir()
        (self.units / remote.CECD_UNIT).write_text("[Unit]\n")
        keyboard = ("warning: The TV remote could not be set up: this session has no service manager to run nonsteamapps-remote.service, "
                    "so cecd types its keys itself\n")
        self.assertEqual(self.run_cli("install", "youtube", "--yes"), 1, self.errors)
        self.assertIn(f"    Updates:   by hand only. To update, run: {self.paths.command} update\n", self.errors)
        self.assertTrue(self.errors.endswith(
            f"{keyboard}warning: The weekly update could not be set up: this session has no service manager\n"), self.errors)
        self.assertEqual(self.run_cli("update", "--yes"), 1, self.errors)
        self.assertIn(keyboard, self.errors)
        self.assertTrue(self.errors.endswith(
            f"\nwarning: Not everything was updated. To try again, run: {self.paths.command} update\n"), self.errors)
        self.assertEqual(self.run_cli("doctor"), 0, self.errors)
        self.assertRegex(self.output, r"\n  Updates    by hand only; last on .+, all up to date\n")


class RemovalTests(CliTestCase):
    def test_remove_with_purge_deletes_only_per_account_data(self):
        self.install("youtube", "element")
        app_home = apps.by_id("youtube").home(self.home)
        ours, theirs = app_home / f"config/VacuumTube-steam-{ALPHA}", app_home / "config/VacuumTube"
        ours.mkdir(parents=True)
        theirs.mkdir(parents=True)
        self.assertEqual(self.run_cli("remove", "youtube", "--purge", "--yes"), 0, self.errors)
        self.assertFalse(ours.exists())
        self.assertTrue(theirs.is_dir())
        self.assertEqual(sorted(self.entries(BETA)), ["Element"])
        self.assertFalse(self.paths.app_link("youtube").is_symlink())
        self.assertNotIn("rocks.shy.VacuumTube", self.fake.apps())
        self.assertEqual(self.fake.calls("uninstall")[-1], ["uninstall", "--user", "--unused", "--noninteractive", "-y"])
        self.assertEqual(list(config.Record.load(self.paths.record).apps), ["element"])

    def test_purging_chiaki_ng_deletes_each_accounts_profile_and_leaves_its_own_settings(self):
        self.install("chiaki")
        self.launch("chiaki", "--steam-account", str(ALPHA))
        self.launch("chiaki", "--steam-account", str(BETA))
        config_dir = self.home / ".var/app/io.github.streetpea.Chiaki4deck/config/Chiaki"
        (config_dir / "Chiaki.conf").write_text("[General]\nversion=2\n")
        self.assertEqual(self.run_cli("doctor", "--all"), 0)
        self.assertIn(f"data: {config_dir / f'Chiaki-steam-{ALPHA}.conf'} (", self.output)
        self.assertEqual(self.run_cli("remove", "chiaki", "--purge", "--yes"), 0, self.errors)
        self.assertIn("Deleted chiaki-ng's data for each Steam account (2 files)", self.errors)
        self.assertEqual(sorted(path.name for path in config_dir.iterdir()), ["Chiaki.conf"])

    def test_a_purge_says_where_the_data_stays_that_every_account_shares(self):
        self.install("bottles")
        bottles = self.home / ".var/app/com.usebottles.bottles"
        bottles.mkdir(parents=True)
        self.assertEqual(self.run_cli("remove", "bottles", "--purge", "--yes"), 0, self.errors)
        self.assertTrue(bottles.is_dir())
        self.assertIn(f"    The data of Bottles stays in {bottles}, as every Steam account shares it\n", self.errors)

    def test_purge_needs_a_clear_yes(self):
        self.install("youtube")
        with mock.patch("nonsteamapps.ui.confirm", return_value=False):
            self.assertEqual(self.run_cli("remove", "youtube", "--purge"), 1)
        self.assertEqual(sorted(self.entries(ALPHA)), ["YouTube"])

    def test_a_removal_leaves_the_artwork_of_a_shortcut_that_stays_in_steams_list(self):
        self.install("youtube")
        hero, _ = self.customise(BETA)
        grids = {account: steam.config_dir(self.root, account) / "grid" for account in (ALPHA, BETA)}
        held = {path.name: path.read_bytes() for path in hero.parent.iterdir()}
        save = steam.ShortcutsFile.save

        def full(shortcuts):
            if shortcuts.path == steam.shortcuts_path(self.root, BETA):
                raise OSError(errno.ENOSPC, "No space left on device")
            save(shortcuts)

        with mock.patch.object(steam.ShortcutsFile, "save", full):
            self.assertEqual(self.run_cli("remove", "youtube", "--yes"), 1)
        self.assertIn("the disk is full", self.errors)
        self.assertEqual((sorted(self.entries(ALPHA)), sorted(self.entries(BETA))), ([], ["My Tube"]))
        self.assertEqual((list(grids[ALPHA].iterdir()), {path.name: path.read_bytes() for path in grids[BETA].iterdir()}), ([], held))
        self.assertEqual(self.run_cli("remove", "youtube", "--yes"), 0, self.errors)
        self.assertEqual((self.entries(BETA), list(grids[BETA].iterdir())), ({}, []))

    def test_a_removal_cut_short_is_finished_by_the_next(self):
        folder = _fakes.add_controller_templates(self.root)
        self.install("youtube")
        self.assertTrue(list(folder.glob("*nonsteamapps*")))
        with mock.patch("nonsteamapps.cli.compat.clear", side_effect=lambda *args, **options: os._exit(9)):
            pid = os.fork()
            if pid == 0:
                try:
                    self.run_cli("remove", "youtube", "--yes")
                finally:
                    os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9)
        self.assertEqual(self.run_cli("remove", "youtube", "--yes"), 0, self.errors)
        self.assertEqual((self.entries(ALPHA), self.entries(BETA), list(folder.glob("*nonsteamapps*"))), ({}, {}, []))

    def test_what_fails_beside_the_shortcuts_does_not_keep_them(self):
        self.install("youtube")
        denied = PermissionError(errno.EACCES, "Permission denied", "/steam/config.vdf")
        with mock.patch("nonsteamapps.cli.compat.clear", side_effect=denied):
            self.assertEqual(self.run_cli("remove", "youtube", "--yes"), 1)
        self.assertTrue(self.errors.endswith("error: /steam/config.vdf: permission denied\n"), self.errors)
        self.assertEqual((self.entries(ALPHA), self.entries(BETA)), ({}, {}))
        self.assertEqual(self.run_cli("remove", "youtube", "--yes"), 0, self.errors)

    def test_an_account_whose_list_cannot_be_read_keeps_neither_a_removal_nor_the_uninstall_from_its_end(self):
        self.install("youtube", "element")
        path = steam.shortcuts_path(self.root, ALPHA)
        damaged = path.read_bytes()[:-40]
        path.write_bytes(damaged)
        self.assertEqual(self.run_cli("remove", "youtube", "--yes"), 0, self.errors)
        self.assertIn(f"warning: Steam account P{ALPHA} ({ALPHA}): its library cannot be read, so it stays as it is: {path} is not a valid "
                      "shortcuts file: ", self.errors)
        self.assertEqual((list(self.entries(BETA)), list(self.fake.apps())), (["Element"], ["im.riot.Riot"]))
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertEqual((self.entries(BETA), self.paths.program.exists(), path.read_bytes()), ({}, False, damaged))

    def test_keep_app_only_removes_the_shortcut(self):
        self.install("jellyfin")
        self.assertEqual(self.run_cli("remove", "jellyfin", "--keep-app", "--yes"), 0, self.errors)
        self.assertIn("Removed Jellyfin (Jellyfin Desktop) from Steam\n", self.errors)
        self.assertIn("org.jellyfin.JellyfinDesktop", self.fake.apps())
        self.assertEqual(self.entries(ALPHA), {})

    def test_an_app_nonsteamapps_installed_stays_known_as_its_own(self):
        self.install("localsend")
        self.assertIn("Installed LocalSend", self.errors)
        self.install("localsend")
        self.assertIn("LocalSend 1.0.0 is installed; NonSteamApps installed it from Flathub, so removing the app uninstalls it", self.errors)
        self.assertNotIn("not by NonSteamApps", self.errors)
        self.assertEqual(self.run_cli("list"), 0, self.errors)
        self.assertRegex(self.output, r"localsend +LocalSend.* \(per-user Flatpak, installed by NonSteamApps\)")
        self.assertEqual(self.run_cli("remove", "localsend", "--keep-app", "--yes"), 0, self.errors)
        record = config.Record.load(self.paths.record)
        self.assertNotIn("localsend", record.apps)
        self.assertTrue(record.owns_flatpak("localsend"))
        self.install("localsend")
        self.assertIn("NonSteamApps installed it from Flathub", self.errors)
        self.assertEqual(self.run_cli("remove", "localsend", "--yes"), 0, self.errors)
        self.assertIn("org.localsend.localsend_app", [call[-1] for call in self.fake.calls("uninstall")])
        self.assertFalse(config.Record.load(self.paths.record).owns_flatpak("localsend"))

    def test_uninstall_removes_everything_but_settings_and_sign_ins(self):
        self.install()
        data = apps.by_id("element").home(self.home) / f"config/Element-steam-{ALPHA}"
        data.mkdir(parents=True)
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertFalse(self.paths.program.exists())
        self.assertFalse(self.paths.state.exists())
        self.assertTrue(self.paths.settings.is_file())
        self.assertTrue(data.is_dir())
        self.assertEqual(self.fake.apps(), {})
        self.assertEqual(self.entries(ALPHA), {})

    def test_uninstall_without_its_record_still_clears_steam_the_menu_and_the_hosts(self):
        self.install("helium", "bitwarden")
        entry = self.paths.desktop_entry("helium")
        host = self.home / ".config/net.imput.helium/NativeMessagingHosts/com.8bit.bitwarden.json"
        self.assertTrue(entry.exists() and host.exists())
        self.paths.record.unlink()
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertEqual((entry.exists(), host.exists(), self.paths.program.exists()), (False, False, False))
        self.assertEqual((self.entries(ALPHA), self.entries(BETA)), ({}, {}))

    def test_uninstall_refuses_an_unexpected_folder(self):
        (self.paths.program / "lib" / "nonsteamapps" / "__init__.py").unlink()
        self.assertEqual(self.run_cli("uninstall", "--yes"), 1)
        self.assertTrue(self.paths.program.is_dir())


class InformationTests(CliTestCase):
    def test_update_only_touches_apps_it_installed(self):
        self.fake.state.write_text('{"apps": {"im.riot.Riot": {"version": "1", "installation": "user"}}}')
        self.install("youtube", "element")
        self.assertEqual(self.run_cli("update", "--quiet"), 0, self.errors)
        self.assertEqual(self.fake.calls("update"), [["update", "--user", "--noninteractive", "-y", "rocks.shy.VacuumTube"]])

    def test_list_status_and_doctor(self):
        self.install("youtube")
        self.assertEqual(self.run_cli("list"), 0)
        self.assertRegex(self.output, r"In use\n  youtube\s+VacuumTube 1\.0\.0 \(per-user Flatpak, installed by NonSteamApps\)")
        self.assertRegex(self.output, rf"\nAvailable, each with: {self.paths.command} install APP\n  element +Secure chat on Matrix")
        self.assertEqual(self.run_cli("steam", "status"), 0)
        self.assertIn(f'Steam account P{BETA} ({BETA}): present "YouTube"', self.output)
        self.assertEqual(self.run_cli("doctor", "--all"), 0)
        self.assertIn("youtube", self.output)
        self.assertIn('in the library as "YouTube"', self.output)

    def test_a_reader_that_has_seen_enough_ends_the_list_without_a_word(self):
        reader, writer = os.pipe()
        os.close(reader)
        errors = io.StringIO()
        with open(writer, "w", buffering=1) as output, contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            self.assertEqual(cli.main(["list"], self.paths, self.flatpak), 1)
        self.assertEqual(errors.getvalue(), "")

    def test_doctor_in_a_file_holds_no_colour_codes(self):
        with mock.patch.object(ui, "_COLOUR", True):
            self.assertEqual(self.run_cli("doctor"), 0, self.errors)
        self.assertNotIn("\033", self.output)

    def test_doctor_goes_on_past_a_library_that_cannot_be_read(self):
        self.install("youtube")
        path = steam.shortcuts_path(self.root, ALPHA)
        for rest in (bytes(4096), b""):
            path.write_bytes(path.read_bytes()[:-40] + rest)
            self.assertEqual(self.run_cli("doctor"), 0, self.errors)
            self.assertIn(f" 1. Steam's list of non-Steam games for P{ALPHA} cannot be read, so doctor cannot say which apps are in it: "
                          f"{path} is not a valid shortcuts file", self.output)
        self.assertEqual(self.run_cli("doctor", "youtube"), 0, self.errors)
        self.assertEqual(self.output.count('in the library as "YouTube"'), 1)

    def test_a_size_follows_the_folders_own_link_and_counts_no_link_within(self):
        folder = self.home / "data"
        (folder / "deep").mkdir(parents=True)
        (folder / "deep" / "file").write_bytes(b"x" * 2048)
        (folder / "link").symlink_to(folder / "deep" / "file")
        (folder / "one").write_bytes(b"x" * 100)
        os.link(folder / "one", folder / "other")
        (self.home / "linked").symlink_to(folder)
        self.assertEqual([cli._size(self.home / name) for name in ("data", "linked", "missing", "data/deep/file")], ["2.0 KB", "2.0 KB", "0 B", "2.0 KB"])

    def test_steam_add_leaves_out_apps_not_in_use_and_says_how_to_install_them(self):
        self.install("youtube")
        self.assertEqual(self.run_cli("steam", "add", "youtube", "prism", "winetricks", "--yes"), 0, self.errors)
        self.assertIn("warning: Prism Launcher and Winetricks are not in use, so they were not added to Steam. To install them, run: "
                      f"{self.paths.command} install prism winetricks\n", self.errors)
        self.assertEqual(list(self.entries(ALPHA)), ["YouTube"])
        self.assertEqual(self.run_cli("steam", "add", "prism", "--yes"), 1)
        self.assertIn("error: Prism Launcher is not in use, so it was not added to Steam. To install it, run: ", self.errors)
        self.assertEqual(self.run_cli("steam", "status", "prism"), 0, self.errors)
        self.assertEqual(self.output, f"Prism Launcher: not in the Steam library. To add it, run: {self.paths.command} install prism\n")

    def test_update_and_rollback_refuse_root(self):
        with mock.patch("nonsteamapps.cli.os.getuid", return_value=0), mock.patch.dict(os.environ, {"NONSTEAMAPPS_ALLOW_ROOT": "0"}):
            for command in (["update"], ["update", "--apps-only"], ["rollback"]):
                self.assertEqual(self.run_cli(*command), 1)
                self.assertIn("run this without sudo", self.errors)

    def test_doctor_names_the_device_and_what_is_missing_from_the_library_and_leaves_out_what_is_not_there(self):
        self.install("youtube", "vlc", "--no-steam")
        self.assertEqual(self.run_cli("steam", "add", "vlc", "--yes"), 0, self.errors)
        with _paths.on_device("steam-machine"), mock.patch("nonsteamapps.device.release", return_value={"PRETTY_NAME": "SteamOS", "VERSION_ID": "3.9.10"}):
            self.assertEqual(self.run_cli("doctor", "--all"), 0, self.errors)
        self.assertIn("System     SteamOS 3.9.10 on a Steam Machine (x86-64, kernel ", self.output)
        self.assertIn(" 1. YouTube is installed, but in no Steam library on this Steam Machine.\n"
                      f"    To add it, run: {self.paths.command} steam add youtube\n    To remove it, run: {self.paths.command} remove youtube\n", self.output)
        for name in ("KytyPS5", "Lichii", "Eden-NX2"):
            self.assertNotIn(name, self.output)

    def test_doctor_shows_the_settings_that_change_how_youtube_loads_and_plays(self):
        self.install("youtube")
        folder = self.home / f".var/app/rocks.shy.VacuumTube/config/VacuumTube-steam-{BETA}"
        folder.mkdir(parents=True)
        (folder / "config.json").write_text(json.dumps({"adblock": False, "unlock_resolution": True}))
        self.assertEqual(self.run_cli("doctor", "--all"), 0, self.errors)
        self.assertIn(f"data: {folder}", self.output)
        self.assertIn("playback: Block Ads off, Hardware Decoding on, Filter Video Codecs off, Low Memory Mode off, Unlock Resolution on",
                      self.output)



class ProblemTests(CliTestCase):
    """What doctor lists, each with its cause and the command that puts it right."""

    def problems(self, *argv):
        self.assertEqual(self.run_cli("doctor", *argv), 0, self.errors)
        return self.output[self.output.index("\n\n"):].strip()

    def test_nothing_wrong_is_said_so_in_few_lines(self):
        self.install("youtube", "netflix")
        self.assertEqual(self.problems(), "✓  Nothing that doctor checks is wrong")
        self.assertLess(len(self.output.splitlines()), 25)
        self.assertNotIn("artwork:", self.output)
        self.assertIn(f"Apps       2 in use; one app's data and its last launch log: {self.paths.command} doctor APP\n", self.output)

    def test_programs_that_are_gone(self):
        self.install("youtube", "discord", "netflix", "protondb")
        self.flatpak.uninstall("rocks.shy.VacuumTube")
        self.flatpak.uninstall("com.discordapp.Discord")
        shutil.rmtree(self.paths.helium)
        run = f"run: {self.paths.command}"
        self.assertEqual(self.problems(), f"""3 problems

 1. YouTube cannot start: VacuumTube, the program it runs in, is no longer installed. Discover may have removed it.
    To install it again, {run} install youtube
    To take it out of Steam, {run} remove youtube

 2. Discord cannot start: Discord is no longer installed. Discover may have removed it.
    To install it again, {run} install discord
    To take it out of Steam, {run} remove discord

 3. Netflix and ProtonDB cannot start: Helium, the browser they run in, is not installed.
    To install it again, {run} update""")

    def test_a_flatpak_that_is_gone_and_links_that_are(self):
        self.install("youtube", "signal", "netflix")
        with mock.patch.object(self.flatpak, "available", return_value=False):
            self.assertEqual(self.problems(), "1 problem\n\n 1. YouTube and Signal cannot start: Flatpak, which runs them, is not "
                                              "installed. SteamOS includes it, so a system update may put it back.")
        for name in ("signal", "netflix"):
            self.paths.app_link(name).unlink()
        self.assertEqual(self.problems(), "1 problem\n\n 1. Signal and Netflix cannot start from Steam: what their shortcuts run, in "
                                          f"{self.paths.app_links}, is gone.\n    To put that right, run: {self.paths.command} update")
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertEqual(self.problems(), "✓  Nothing that doctor checks is wrong")

    def test_an_account_without_the_apps_is_told_of_but_is_no_problem(self):
        self.install("youtube")
        (self.root / "userdata" / "999" / "config").mkdir(parents=True)
        self.assertEqual(self.problems(), "✓  Nothing that doctor checks is wrong")
        line = f"999's Steam library has none of the apps. To add them, run: {self.paths.command} steam add --user 999\n"
        self.assertIn(line, self.output)
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertIn(line, self.errors)

    def test_a_list_that_cannot_be_read_is_no_reason_to_say_the_apps_are_in_none(self):
        self.assertEqual(self.run_cli("install", "youtube", "--steam-user", str(ALPHA), "--no-auto-update"), 0, self.errors)
        path = steam.shortcuts_path(self.root, ALPHA)
        whole = path.read_bytes()
        path.write_bytes(whole[:40])
        found = self.problems()
        self.assertTrue(found.startswith("1 problem\n\n 1. Steam's list of non-Steam games for "), found)
        self.assertNotIn("run:", found)
        backup = path.with_name(path.name + steam.BACKUP_SUFFIX)
        backup.write_bytes(whole)
        self.assertTrue(self.problems().endswith("\n    To go back to the list from before NonSteamApps' last change, close Steam and run: "
                                                 f"cp {backup} {path}"), self.output)

    def test_settings_a_record_and_a_disk(self):
        self.install("youtube")
        self.paths.settings.write_text("TV_SCALE=150%\n")
        self.paths.record.write_text("{not json")
        with mock.patch("shutil.disk_usage", return_value=mock.Mock(free=300 << 20)):
            found = self.problems()
        self.assertIn(f"NonSteamApps' list of your apps, {self.paths.record}, cannot be read, so doctor cannot say which are in use.\n"
                      f"    To set your apps up again, run: {self.paths.command} install\n", found)
        self.assertIn(f"TV_SCALE=150% is neither auto nor a number from 0.5 to 4, so auto applies.\n    To change it, edit: {self.paths.settings}\n", found)
        self.assertIn("The disk is nearly full, with 300 MB free", found)

    def test_the_tv_remotes_keyboard_is_missed_only_while_cecd_runs(self):
        self.units.mkdir()
        (self.units / remote.CECD_UNIT).write_text("[Unit]\n")
        self.install("youtube")
        self.assertIn("Nothing that doctor checks is wrong", self.problems())
        real = self.systemctl

        def systemctl(*args):
            return subprocess.CompletedProcess(args, 0, "active\n", "") if args == ("is-active", remote.CECD_UNIT) else real(*args)

        with mock.patch("nonsteamapps.systemd.systemctl", side_effect=systemctl):
            self.assertIn(" 1. The TV remote's keys can stay pressed: NonSteamApps' keyboard, which lets each go at once, does not run.\n"
                          f"    To start it, run: {self.paths.command} update\n    To see why it stopped, run: {self.paths.command} remote-log", self.problems())

    def test_an_apps_details_end_with_its_log_a_long_one_without_its_middle(self):
        self.install("youtube")
        log = self.paths.log("youtube")
        log.parent.mkdir(parents=True, exist_ok=True)
        for count, shown in ((24, [*range(1, 24)]), (25, [*range(1, 16), "… 2 more lines …", *range(18, 25)])):
            with self.subTest(count):
                log.write_bytes(b"".join(b"line %d\n" % number for number in range(1, count)) + b"\xff\n")
                self.problems("youtube")
                lines = self.output[self.output.index(f"last launch log ({log}):\n"):self.output.index("\n\n")].splitlines()[1:]
                self.assertEqual([line.strip() for line in lines], [*(line if isinstance(line, str) else f"line {line}" for line in shown), "\ufffd"])

    def test_one_apps_details_come_without_the_systems(self):
        self.install("youtube", "vlc")
        self.problems("youtube")
        self.assertIn("  youtube ", self.output)
        self.assertNotIn("  vlc ", self.output)
        self.assertNotIn("System ", self.output)


class CannotStartTests(CliTestCase):
    """An app that cannot start says why on the screen, as Steam shows nothing."""

    def start(self, app_id, *options, game_mode=True):
        with mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=game_mode), mock.patch("nonsteamapps.launch._redirect"), \
                mock.patch("nonsteamapps.launch.os.execvp", side_effect=fake_exec), mock.patch.dict(os.environ):
            return self.run_cli("launch", app_id, "--steam-account", str(ALPHA), *options)

    def test_a_flatpak_that_discover_removed(self):
        self.install("youtube")
        self.flatpak.uninstall("rocks.shy.VacuumTube")
        with mock.patch("nonsteamapps.presence.Presence.hide") as hide:
            self.assertEqual(self.start("youtube"), 1)
        hide.assert_not_called()
        self.assertIn("error: VacuumTube, the program YouTube runs in, is no longer installed. Discover may have removed it. "
                      "To install it again, run: nonsteamapps install youtube\n", self.errors)
        self.notice.assert_called_once_with(
            "YouTube cannot start", "VacuumTube, the program YouTube runs in, is no longer installed. Discover may have removed it.",
            "To install it again, switch to Desktop Mode (Steam ▸ Power ▸ Switch to Desktop), open Konsole and run:", "    nonsteamapps install youtube")

    def test_a_helium_that_is_gone_comes_back_with_an_update(self):
        self.install("netflix")
        shutil.rmtree(self.paths.helium)
        self.assertEqual(self.start("netflix", game_mode=False), 1)
        self.notice.assert_called_once_with("Netflix cannot start", "Helium, the browser Netflix runs in, is not installed.",
                                            "To install it again, open Konsole and run:", "    nonsteamapps update")

    def test_another_error_leads_to_doctor_with_the_whole_of_an_unexpected_one_in_the_log(self):
        self.install("youtube")
        for error, whole in ((OSError("the data cannot be read"), False), (TypeError("'int' object is not iterable"), True)):
            with self.subTest(error), mock.patch("nonsteamapps.apps.App.run_options", side_effect=error):
                self.notice.reset_mock()
                self.assertEqual(self.start("youtube", game_mode=False), 1)
                self.notice.assert_called_once_with("YouTube cannot start", str(error), "To see more, open Konsole and run:",
                                                    "    nonsteamapps doctor youtube")
                self.assertIn(f"error: {error}\n", self.errors)
                self.assertEqual("Traceback (most recent call last):" in self.errors, whole)

    def test_the_window_for_an_app_without_a_build_is_the_systems_and_not_the_steam_runtimes(self):
        shown = []
        self.notice.side_effect = lambda *_: shown.append((os.environ.get("LD_PRELOAD"), os.environ["PATH"]))
        steams = {"LD_PRELOAD": "/steam/gameoverlayrenderer.so", "PATH": "/steam-runtime/usr/bin:/usr/bin", "SYSTEM_PATH": "/usr/bin"}
        with _paths.on_device("steam-frame"), mock.patch.dict(os.environ, steams):
            self.assertEqual(self.start("discord"), 1)
        self.assertEqual(shown, [(None, "/usr/bin")])

    def test_a_start_from_a_terminal_shows_no_window(self):
        self.install("youtube")
        self.flatpak.uninstall("rocks.shy.VacuumTube")
        self.assertEqual(self.start("youtube", "--verbose"), 1)
        self.notice.assert_not_called()


class QuestionsFirstTests(CliTestCase):
    """An install asks all it needs to know before it downloads anything."""

    def answers(self, asked, **given):
        def confirm(question, default=False, unattended=None):
            asked.append((question.split("?")[0], len(self.fake.apps())))
            return next((answer for start, answer in given.items() if question.startswith(start)), default)
        return mock.patch.multiple("nonsteamapps.ui", confirm=mock.Mock(side_effect=confirm), interactive=mock.Mock(return_value=True))

    def test_the_questions_come_before_the_downloads(self):
        asked = []
        wall = mock.Mock(running=lambda: True, closed=lambda ports: {"public": list(ports)}, change=lambda action, ports: None)
        with self.answers(asked), mock.patch("nonsteamapps.cli._firewall", return_value=wall), mock.patch("nonsteamapps.steamclient.running", return_value=True), \
                mock.patch("nonsteamapps.cli.steam_add") as add, mock.patch("nonsteamapps.cli._account") as account:
            account.return_value.blocker.return_value = ""
            self.assertEqual(self.run_cli("install", "netflix", "localsend", "--no-auto-update", *self.helium_options()), 0, self.errors)
        self.assertEqual([installed for _, installed in asked], [0, 0, 0])
        self.assertTrue(asked[-1][0].startswith("Steam must close at the end to update its library"))
        self.assertIn("    No more questions: the install now runs to its end by itself\n", self.errors)
        self.assertIs(add.call_args.kwargs["agreed"], True)
        self.assertEqual(config.Record.load(self.paths.record).opened_ports("localsend"), {"public": ["53317/tcp", "53317/udp"]})

    def helium_options(self):
        return ["--helium-archive", str(self.helium_archive), "--skip-verify"]

    def test_unattended_nothing_is_said_of_questions(self):
        self.install("youtube")
        self.assertNotIn("No more questions", self.errors)

    def test_no_to_every_question_is_no_error(self):
        with mock.patch.multiple("nonsteamapps.ui", confirm=mock.Mock(return_value=False), interactive=mock.Mock(return_value=True)):
            self.assertEqual(self.run_cli("install"), 0, self.errors)
            self.assertIn(f"    No app was installed. To choose apps later, run: {self.paths.command} install\n", self.errors)
            self.install("youtube")
            self.assertEqual(self.run_cli("install"), 0, self.errors)
        self.assertIn(f"    No app was installed or changed. To update the apps, run: {self.paths.command} update\n", self.errors)
        self.assertNotIn("error:", self.errors)

    def test_a_second_install_offers_to_update_what_is_there_first(self):
        self.install("youtube", "netflix")
        library = steam.ShortcutsFile.load(steam.shortcuts_path(self.root, ALPHA))
        library.find(str(self.paths.app_link("youtube")))[0].set("AppName", "My Tube")
        library.save()
        asked = []
        with self.answers(asked), mock.patch.dict(os.environ, {selfupdate.SOURCE_VARIABLE: "https://example.com/branch.tar.gz"}), \
                mock.patch("nonsteamapps.selfupdate.update") as update:
            self.assertEqual(self.run_cli("install"), 0, self.errors)
        self.assertEqual([question for question, _ in asked],
                         ["NonSteamApps is installed already, with YouTube and Netflix. Update them, and keep how they are set up"])
        update.assert_not_called()
        self.assertEqual(selfupdate.source(self.paths), "https://example.com/branch.tar.gz")
        self.assertEqual(sorted(self.entries(ALPHA)), ["My Tube", "Netflix"])
        self.assertIn(["update", "--user"], [call[:2] for call in self.fake.calls()])
        self.assertTrue(self.errors.endswith("==> Everything is up to date\n"), self.errors)

    def test_no_to_the_update_asks_about_each_app(self):
        self.install("youtube")
        with mock.patch.multiple("nonsteamapps.ui", confirm=mock.Mock(return_value=False), interactive=mock.Mock(return_value=True)):
            self.assertEqual(self.run_cli("install"), 0, self.errors)
            asked = [call.args[0] for call in cli.ui.confirm.call_args_list]
        self.assertTrue(asked[0].startswith("NonSteamApps is installed already, with YouTube. Update it, and keep how it is set up? "), asked[0])
        self.assertEqual(len(asked), 1 + len(apps.asked_together(apps.APPS)))

    def test_the_update_is_offered_only_where_nothing_was_named(self):
        self.install("youtube")
        for argv in (["install", "youtube"], ["install", "--no-auto-update"], ["install", "--yes"]):
            asked = []
            with self.answers(asked), mock.patch("nonsteamapps.cli._install", return_value=0):
                self.assertEqual(self.run_cli(*argv), 0, self.errors)
            self.assertNotIn("NonSteamApps is installed already", " ".join(question for question, _ in asked), argv)


class SteamPlayTests(CliTestCase):
    def force(self, app_id, tool):
        app = apps.by_id(app_id)
        appid = steam.shortcut_appid(steam.quote(str(self.paths.app_link(app.id))), app.name)
        path = compat.config_file(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(vdf.dumps_text([("InstallConfigStore", [("Software", [("Valve", [("Steam", [("CompatToolMapping", [
            (str(appid), [("name", tool), ("config", ""), ("priority", "250")]),
            ("1245620", [("name", "proton_9"), ("config", ""), ("priority", "250")]),
        ])])])])])]))
        return appid

    def test_a_forced_steam_play_tool_is_removed_so_the_app_runs_natively(self):
        appid = self.force("localsend", "proton_experimental")
        self.install("localsend")
        self.assertIn("LocalSend no longer forces the Steam Play tool proton_experimental", self.errors)
        self.assertEqual(compat.forced(self.root, [appid, 1245620]), {1245620: "proton_9"})
        self.force("localsend", "steamlinuxruntime_sniper")
        self.assertEqual(self.run_cli("doctor", "--all"), 0, self.errors)
        self.assertIn("LocalSend may not start: Steam runs it with steamlinuxruntime_sniper", self.output)
        self.assertEqual(self.run_cli("remove", "localsend", "--yes"), 0, self.errors)
        self.assertNotIn(str(appid), compat.config_file(self.root).read_text())
        self.assertEqual(compat.forced(self.root, [1245620]), {1245620: "proton_9"})

    def test_plasma_remote_controllers_gets_back_what_nonsteamapps_up_to_2_52_turned_off(self):
        settings = self.home / ".config" / "plasma-remotecontrollersrc"
        self.install("localsend")
        self.assertFalse(settings.exists())
        settings.write_text("[General]\nEnableCEC=true\nEnableJoystick=false\nEnableEvdev=false\n")
        (self.paths.state / remote.RECORD).write_text(json.dumps({"EnableJoystick": "true", "EnableEvdev": None}))
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertEqual(settings.read_text(), "[General]\nEnableCEC=true\nEnableJoystick=true\n")
        self.assertIn("Put back Plasma Remote Controllers' own settings for controllers, which SteamOS no longer uses", self.errors)
        self.assertFalse((self.paths.state / remote.RECORD).exists())
        self.install("localsend")
        self.assertEqual(settings.read_text(), "[General]\nEnableCEC=true\nEnableJoystick=true\n")

    def test_cecd_stops_pressing_keys_for_the_tvs_own_menus_and_gets_its_mappings_back(self):
        fragment = self.home / ".config" / remote.CECD_FRAGMENT
        self.install("localsend")
        self.assertFalse(fragment.exists())
        self.assertEqual(self.reload_cecd.call_count, 0)
        self.units.mkdir()
        (self.units / remote.CECD_UNIT).write_text("[Unit]\n")
        self.install("localsend")
        self.assertEqual(fragment.read_text(), remote.cecd_fragment())
        self.assertIn("cecd, which reads the TV's remote, no longer presses keys for the TV's own menus, which TVs leave pressed", self.errors)
        self.assertEqual(self.reload_cecd.call_count, 1)
        unit = self.paths.systemd / f"{remotekeys.UNIT}.service"
        self.assertIn(f'ExecStart="{self.paths.launcher}" remote-keys\n', unit.read_text())
        self.assertIn(["enable", "nonsteamapps-remote.service"], self.systemd_calls)
        self.assertIn("NonSteamApps types the TV remote's buttons, each key pressed and let go at once", self.errors)
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertEqual(self.reload_cecd.call_count, 1)
        fragment.unlink()
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertFalse(fragment.exists())
        self.install("localsend")
        self.assertTrue(fragment.exists())
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertFalse(fragment.exists())
        self.assertIn("Put back cecd's own key mappings for the TV's remote", self.errors)
        self.assertEqual(self.reload_cecd.call_count, 3)
        self.assertFalse(unit.exists())
        self.assertIn(["disable", "--now", "nonsteamapps-remote.service"], self.systemd_calls)
        self.assertIn("cecd types the TV remote's keys itself again", self.errors)

    def test_remote_keyboard_off_leaves_the_keys_to_cecd(self):
        self.units.mkdir()
        (self.units / remote.CECD_UNIT).write_text("[Unit]\n")
        self.install("localsend")
        unit = self.paths.systemd / f"{remotekeys.UNIT}.service"
        self.assertTrue(unit.exists())
        self.assertEqual(self.run_cli("doctor", "--all"), 0, self.errors)
        self.assertIn(f"TV remote  cecd's keyboard (nonsteamapps-remote.service inactive); see what it sent with: {self.paths.command} remote-log",
                      self.output)
        _fakes.set_setting(self.paths.settings, remotekeys.SETTING, "off")
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertFalse(unit.exists())
        self.assertIn("cecd types the TV remote's keys itself again, as REMOTE_KEYBOARD=off asks", self.errors)

    def test_the_remote_log_shows_and_keeps_cecds_lines_and_the_keyboards(self):
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        arguments = self.tmp / "journalctl.args"
        line = "Nov 30 21:30:00.000123 steamdeck nonsteamapps[42]: TV pressed up (44 01), 3 ms on the way: typed key 103"
        (bin_dir / "journalctl").write_text(f'''#!/bin/sh
printf "%s\\n" "$@" > "{arguments}"
case "$*" in *banana*) echo "Failed to parse timestamp: banana" >&2; exit 1 ;; esac
echo "{line}"
''')
        (bin_dir / "journalctl").chmod(0o755)
        self.units.mkdir()
        (self.units / remote.CECD_UNIT).write_text("[Unit]\n")
        report, saved = f"NonSteamApps {__version__} on a test machine", self.paths.state / remotelog.FILE
        with mock.patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}), \
                mock.patch("nonsteamapps.cli.remotelog.report", return_value=[report]):
            self.assertEqual(self.run_cli("remote-log", "--since", "10min"), 0, self.errors)
            self.assertEqual(self.output, f"{report}\n{line}\n")
            self.assertEqual(saved.read_text(), self.output)
            self.assertEqual(arguments.read_text().split(), ["--user", "--no-pager", "--output=short-precise", "--unit=cecd.service",
                                                             "--unit=nonsteamapps-remote.service", "--since=-10min"])
            self.assertIn("nonsteamapps-remote.service is not running, so only cecd's own lines are shown", self.errors)
            self.assertIn("What the TV's remote sent in the last 10min: lines from ", self.errors)
            self.assertIn(f"Saved to {saved}", self.errors)
            self.assertEqual(self.run_cli("remote-log", "--since", "banana"), 1)
        self.assertEqual(saved.read_text(), f"{report}\n{line}\n")
        self.assertNotIn("Saved to", self.errors)

    def test_an_update_also_runs_every_app_natively_and_without_steams_overlay(self):
        self.install("localsend")
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertIn("The Steam library is up to date", self.errors)
        appid = self.force("localsend", "steamlinuxruntime_sniper")
        path = steam.shortcuts_path(self.root, ALPHA)
        shortcuts = steam.ShortcutsFile.load(path)
        shortcuts.find(str(self.paths.app_link("localsend")))[0].set("AllowOverlay", 1, vdf.INT32)
        shortcuts.save()
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertIn("LocalSend no longer forces the Steam Play tool steamlinuxruntime_sniper", self.errors)
        self.assertEqual(compat.forced(self.root, [appid, 1245620]), {1245620: "proton_9"})
        self.assertEqual([entry.get("AllowOverlay") for entry in self.entries(ALPHA).values()], [0])


class ResolutionTests(CliTestCase):
    """Steam's Maximum Game Resolution, set for each app and account."""

    def setUp(self):
        super().setUp()
        self.files = {account: _fakes.make_localconfig(self.root, account) for account in (ALPHA, BETA)}

    def chosen(self, account=ALPHA):
        """What each app's shortcut has of its own, by the app's name."""
        found = resolution.described(self.root, account)
        return {name: found[steam.to_unsigned32(entry.get("appid"))] for name, entry in self.entries(account).items()
                if steam.to_unsigned32(entry.get("appid")) in found}

    def choose(self, name, value):
        """Choose ``value`` in Steam for the app called ``name``."""
        appid = steam.to_unsigned32(self.entries(ALPHA)[name].get("appid"))
        text = vdf.edit_block(self.files[ALPHA].read_text(errors="surrogateescape"), (*resolution.SHORTCUTS, str(appid)),
                              lambda entry: entry.set(resolution.KEY, value) or True)
        self.files[ALPHA].write_text(text, errors="surrogateescape")

    def test_an_install_gives_each_account_the_tvs_resolution_but_for_games(self):
        self.install("youtube", "files", "eden")
        for account in (ALPHA, BETA):
            self.assertEqual(self.chosen(account), {"YouTube": "Native, set by NonSteamApps", "Files": "Native, set by NonSteamApps"})
        self.assertEqual(self.errors.count("On a TV, Game Mode now runs YouTube and Files at its full resolution\n"), 1)
        self.assertNotIn("TV:", self.errors)
        self.assertEqual(self.run_cli("doctor", "youtube", "eden"), 0)
        self.assertEqual(self.output.count("resolution on a TV: Native, set by NonSteamApps\n"), 2)
        self.assertEqual(self.output.count("resolution on a TV: as Steam chooses\n"), 2)

    def test_an_update_sets_it_for_apps_from_before_3_5_0_and_closes_steam_only_for_that(self):
        with mock.patch("nonsteamapps.resolution.assign", return_value=[]):
            self.install("youtube")
        self.assertEqual(self.chosen(), {})
        self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertEqual(self.chosen(), {"YouTube": "Native, set by NonSteamApps"})
        self.assertIn("On a TV, Game Mode now runs YouTube at its full resolution\n", self.errors)
        self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertIn("The Steam library is up to date\n", self.errors)

    def test_a_resolution_chosen_in_steam_stays_through_an_update_and_an_install(self):
        self.install("youtube")
        self.choose("YouTube", "1920x1080")
        self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertIn("The Steam library is up to date\n", self.errors)
        self.install("youtube")
        self.assertEqual((self.chosen(), self.chosen(BETA)), ({"YouTube": "1920x1080, chosen in Steam"}, {"YouTube": "Native, set by NonSteamApps"}))
        self.assertNotIn("On a TV", self.errors)

    def test_the_setting_takes_it_back_and_leaves_the_file_as_steam_had_it(self):
        self.install("youtube", "files")
        self.paths.settings.write_text("NATIVE_RESOLUTION=files\n")
        self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertEqual(self.chosen(), {"Files": "Native, set by NonSteamApps"})
        self.assertIn("On a TV, Game Mode again runs YouTube at the resolution Steam chooses\n", self.errors)
        self.paths.settings.write_text("NATIVE_RESOLUTION=off\n")
        self.assertEqual(self.run_cli("steam", "add"), 0, self.errors)
        self.assertEqual([path.read_bytes() for path in self.files.values()], [_fakes.LOCALCONFIG] * 2)

    def test_removing_an_app_takes_it_out_of_steams_settings(self):
        self.install("youtube", "files")
        self.choose("Files", "1280x720")
        self.assertEqual(self.run_cli("remove", "youtube", "files", "--yes"), 0, self.errors)
        self.assertEqual(self.files[BETA].read_bytes(), _fakes.LOCALCONFIG)
        self.assertEqual(list(resolution.described(self.root, ALPHA).values()), ["1280x720, chosen in Steam"])
        self.assertNotIn(b"nonsteamapps", self.files[ALPHA].read_bytes())

    def test_a_shortcut_deleted_in_steam_leaves_nothing_behind_once_the_library_changes(self):
        self.install("youtube", "files")
        for account in (ALPHA, BETA):
            shortcuts = steam.ShortcutsFile.load(steam.shortcuts_path(self.root, account))
            shortcuts.remove(str(self.paths.app_link("youtube")))
            shortcuts.save()
        self.assertEqual(self.run_cli("remove", "files", "--yes"), 0, self.errors)
        self.assertEqual([path.read_bytes() for path in self.files.values()], [_fakes.LOCALCONFIG] * 2)

    def test_settings_that_cannot_be_read_cost_the_install_no_more_than_a_line(self):
        self.files[BETA].write_bytes(b'"UserLocalConfigStore"\n{\n')
        self.install("youtube")
        self.assertEqual(self.chosen(), {"YouTube": "Native, set by NonSteamApps"})
        self.assertIn("Steam's settings for P222 could not be changed, so there, an app's full resolution on a TV takes "
                      "⚙ ▸ Properties ▸ Shortcut ▸ Maximum Game Resolution ▸ Native\n", self.errors)
        self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertIn("The Steam library is up to date\n", self.errors)


class FilesTests(CliTestCase):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "dolphin").symlink_to(_fakes.FAKES / "dolphin")
        self.enterContext(mock.patch.dict(os.environ, {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}))
        self.profile = self.paths.profile("files", None)

    def launch_files(self, game_mode=False, height=2160):
        with mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=game_mode), \
                mock.patch("nonsteamapps.display.screen_height", return_value=height), \
                mock.patch.dict(os.environ):
            argv, _ = self.launch("files", "--steam-account", str(ALPHA))
            environ = dict(os.environ)
        return argv, environ

    def test_files_starts_steamos_dolphin_with_its_tv_profile(self):
        self.install("files")
        self.assertIn(f"Dolphin is part of the system ({self.bin / 'dolphin'})", self.errors)
        argv, environ = self.launch_files()
        self.assertEqual(argv, [str(self.bin / "dolphin"), "--new-window"])
        self.assertEqual(environ["XDG_CONFIG_HOME"], str(self.profile / "config"))
        self.assertEqual(environ["XDG_STATE_HOME"], str(self.profile / "state"))
        self.assertTrue(environ["XDG_CONFIG_DIRS"].startswith(f"{self.home / '.config'}:"))
        self.assertFalse([name for name in environ if name.startswith("QT_")])
        self.assertTrue((self.profile / "config" / "dolphinrc").is_file())

    def test_in_game_mode_files_is_scaled_and_themed_for_a_tv(self):
        for height, factor in ((2160, "3"), (1080, "1.5")):
            argv, environ = self.launch_files(game_mode=True, height=height)
            self.assertEqual(argv, [str(self.bin / "dolphin"), "--new-window"])
            self.assertEqual(
                (environ["QT_SCALE_FACTOR"], environ["QT_QPA_PLATFORM"], environ["QT_QPA_PLATFORMTHEME"]), (factor, "xcb", "kde")
            )
            self.assertEqual(environ["XDG_CONFIG_HOME"], str(self.profile / "config"))
        with _paths.on_device("steam-deck"):
            _, environ = self.launch_files(game_mode=True, height=800)
        self.assertEqual(environ["QT_SCALE_FACTOR"], "1.25")
        _, environ = self.launch_files(game_mode=True, height=800)
        self.assertNotIn("QT_SCALE_FACTOR", environ)

    def test_in_game_mode_files_opens_as_large_as_the_screen(self):
        self.install("files")
        with self.game_mode(size=(1920, 1080)), mock.patch.dict(os.environ):
            argv, _ = self.launch("files", "--steam-account", str(ALPHA))
        self.assertEqual(argv[1:], ["--new-window", "-qwindowgeometry", "1280x720+0+0"])
        argv, _ = self.launch_files()
        self.assertEqual(argv[1:], ["--new-window"])

    def test_without_dolphin_files_says_what_is_missing(self):
        (self.bin / "dolphin").unlink()
        which = shutil.which
        with mock.patch("shutil.which", side_effect=lambda name, *args, **kwargs: None if name == "dolphin" else which(name, *args, **kwargs)):
            self.install("files")
            self.assertIn("Dolphin (dolphin) was not found", self.errors)
            self.assertEqual(self.run_cli("list"), 0)
            self.assertIn("not found (dolphin)", self.output)
            self.assertNotEqual(self.run_cli("launch", "files", "--verbose"), 0)
            self.assertIn("Dolphin is not installed. SteamOS includes it, so a system update may put it back.", self.errors)

    def test_files_gets_its_own_controller_layout_until_it_is_removed(self):
        folder = _fakes.add_controller_templates(self.root)
        self.install("files")
        ours = ["controller_neptune_nonsteamapps_files.vdf", "controller_xboxone_nonsteamapps_files.vdf"]
        self.assertTrue(all((folder / name).is_file() for name in ours))
        for account in (ALPHA, BETA):
            config = steam_controller_config(self.root, account)
            self.assertEqual(vdf.loads_text((config / "configset_controller_neptune.vdf").read_text()).get("controller_config").get("files").get("template"), ours[0])
            self.assertEqual(vdf.loads_text((config / "configset_controller_xboxone.vdf").read_text()).get("controller_config").get("files").get("template"), ours[1])
        self.assertIn("Gave each app its controller layout\n", self.errors)
        (folder / ours[1]).unlink()
        self.assertEqual(self.run_cli("update"), 0, self.errors)
        self.assertTrue((folder / ours[1]).is_file())
        self.assertIn("Refreshed the Files (NonSteamApps) controller layout", self.errors)
        self.assertEqual(self.run_cli("update"), 0, self.errors)
        self.assertNotIn("Refreshed", self.errors)
        self.launch_files()
        self.assertEqual(self.run_cli("remove", "files", "--purge", "--yes"), 0, self.errors)
        self.assertFalse(any((folder / name).exists() for name in ours))
        self.assertTrue((folder / "controller_neptune_webbrowser.vdf").is_file())
        self.assertIsNone(vdf.loads_text((steam_controller_config(self.root, ALPHA) / "configset_controller_neptune.vdf").read_text()).get("controller_config").get("files"))
        self.assertFalse(self.profile.exists())


def steam_controller_config(root, account):
    return root / f"steamapps/common/Steam Controller Configs/{account}/config"


class HeliumAppTests(CliTestCase):
    def configset(self, account=ALPHA):
        path = self.root / f"steamapps/common/Steam Controller Configs/{account}/config/configset_controller_neptune.vdf"
        return vdf.loads_text(path.read_text()).get("controller_config") if path.exists() else vdf.KeyValues()

    def test_helium_apps_share_one_helium_and_get_the_browser_layout(self):
        _fakes.add_controller_templates(self.root)
        self.install("youtube", "element", "helium", "primevideo", "hbomax", "netflix", "disneyplus")
        self.assertEqual(launch._runtime(self.paths).current(), "0.0.0.1")
        for account in (ALPHA, BETA):
            self.assertEqual(sorted(self.configset(account)),
                             ["disney+", "element", "hbo max", "helium", "netflix", "prime video", "youtube"])
            self.assertEqual(self.configset(account).get("youtube").get("template"), "controller_neptune_nonsteamapps_youtube.vdf")
            self.assertEqual(self.configset(account).get("element").get("template"), "controller_neptune_nonsteamapps_element.vdf")
            self.assertEqual(self.configset(account).get("netflix").get("template"), "controller_neptune_nonsteamapps_browser.vdf")
        self.assertIn("Gave each app its controller layout\n", self.errors)
        self.assertEqual(self.run_cli("remove", "element", "hbomax", "disneyplus", "--yes"), 0, self.errors)
        self.assertEqual(sorted(self.configset()), ["helium", "netflix", "prime video", "youtube"])

    def test_missing_layouts_are_reported_not_fatal(self):
        self.install("helium")
        self.assertIn("No controller layout could be made for Helium; pick one for it in Steam", self.errors)

    def test_prime_video_starts_full_screen_in_its_own_profile_for_each_account(self):
        self.install("primevideo")
        argv, redirect = self.launch("primevideo", "--steam-account", str(BETA))
        runtime = launch._runtime(self.paths)
        profile = self.paths.profiles / "primevideo" / str(BETA)
        self.assertEqual(argv[0], str(runtime.executable))
        self.assertEqual(argv[1], f"--user-data-dir={profile}")
        self.assertIn("--kiosk", argv)
        self.assertIn("--enable-spatial-navigation", argv)
        self.assertIn("--force-dark-mode", argv)
        self.assertEqual(argv[-1], "https://www.primevideo.com/")
        self.assertIn(f"--load-extension={self.paths.focus_extension}", argv)
        self.assertTrue((self.paths.focus_extension / "focus.css").is_file())
        preferences = json.loads((profile / "Default" / "Preferences").read_text())
        self.assertEqual(preferences["helium"]["browser"]["custom_accelerators"]["34031"], {"added": ["Control+Shift+KeyQ"]})
        self.assertEqual(preferences["helium"]["services"]["schema_version"], 3)
        self.assertTrue(preferences["helium"]["global_privacy_control"])
        self.assertEqual(json.loads((profile / "Local State").read_text())["helium"]["crash_reporting"]["mode"], -1)
        self.assertEqual((profile / "WidevineCdm").resolve(), runtime.widevine.resolve())
        redirect.assert_called_once_with(self.paths.log("primevideo"))
        self.assertEqual(sorted(preferences["profile"]["content_settings"]["exceptions"]["helium-drm"]),
                         ["https://[*.]amazon.com,*", "https://[*.]primevideo.com,*"])
        self.assertTrue(json.loads((profile / "Local State").read_text())["helium"]["widevine_consent"])

    def test_widevines_terms_are_asked_once_and_a_no_keeps_protected_video_off(self):
        record = self.paths.state / cli.WIDEVINE_RECORD
        with mock.patch("nonsteamapps.ui.interactive", return_value=False), mock.patch("nonsteamapps.ui.assume_yes", False), \
                mock.patch("nonsteamapps.cli.ui.confirm") as confirm, contextlib.redirect_stderr(io.StringIO()) as errors:
            cli._ask_widevine(self.paths, [apps.by_id("netflix")], install=True)
            confirm.assert_not_called()
        self.assertFalse(record.exists())
        self.assertIn("Netflix needs Widevine, whose terms Helium asks you to accept first", errors.getvalue())
        with mock.patch("nonsteamapps.ui.interactive", return_value=True), mock.patch("nonsteamapps.ui.assume_yes", False), \
                mock.patch("nonsteamapps.cli.ui.confirm", return_value=False) as confirm, contextlib.redirect_stderr(io.StringIO()):
            cli._ask_widevine(self.paths, [apps.by_id("netflix"), apps.by_id("youtube")], install=True)
            self.assertEqual(confirm.call_count, 1)
            self.assertIn("Netflix plays protected video through Google's Widevine", confirm.call_args.args[0])
            self.assertTrue(confirm.call_args.args[0].endswith("Accept them, for its own site?"))
            cli._ask_widevine(self.paths, [apps.by_id("netflix")], install=False)
            self.assertEqual(confirm.call_count, 1)
            cli._ask_widevine(self.paths, [apps.by_id("youtube")], install=True)
            self.assertEqual(confirm.call_count, 1)
        self.assertEqual(json.loads(record.read_text()), {"accepted": False})
        options = ("--no-auto-update", "--skip-verify", "--helium-archive", str(self.helium_archive))
        self.assertEqual(self.run_cli("install", "netflix", *options), 0, self.errors)
        self.assertIn("    Films:     none in Netflix until you accept Widevine's terms. To do so, run: "
                      f"{self.paths.command} install netflix {' '.join(options)}\n", self.errors)
        with mock.patch("nonsteamapps.launch.os.execvp", side_effect=fake_exec), mock.patch("nonsteamapps.launch.os.execv", side_effect=fake_exec), \
                mock.patch("nonsteamapps.launch._redirect"), contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(Exec):
                launch.main(["netflix", "--steam-account", str(BETA)], self.paths, self.flatpak)
        self.assertIn("Netflix plays no protected video until Widevine's terms are accepted. To accept them, open Konsole and run: nonsteamapps install netflix",
                      output.getvalue())
        profile = self.paths.profiles / "netflix" / str(BETA)
        self.assertNotIn("helium-drm", (profile / "Default" / "Preferences").read_text())
        self.assertEqual(self.run_cli("doctor", "--all"), 0)
        self.assertIn("Widevine   terms declined, so the streaming apps play no protected video; to accept them, run: "
                      f"{self.paths.command} install netflix\n", self.output)

    def test_proton_mail_and_calendar_share_one_sign_in_for_each_account(self):
        self.install("protonmail", "protoncalendar")
        shared = self.paths.profiles / "proton"
        for app, url in (("protonmail", "https://mail.proton.me/"), ("protoncalendar", "https://calendar.proton.me/")):
            argv, _ = self.launch(app, "--steam-account", str(BETA))
            self.assertEqual((argv[1], argv[-1]), (f"--user-data-dir={shared / str(BETA)}", url))
        (shared / str(BETA) / "Default").mkdir(parents=True, exist_ok=True)
        (shared / str(BETA) / "Default" / "Cookies").write_bytes(b"signed in")
        self.assertFalse((self.paths.profiles / "protonmail").exists() or (self.paths.profiles / "protoncalendar").exists())
        self.assertEqual(self.run_cli("remove", "protonmail", "--purge", "--yes"), 0, self.errors)
        self.assertIn("Proton Mail's sign-ins stay, as Proton Calendar shares them", self.errors)
        self.assertTrue((shared / str(BETA) / "Default" / "Cookies").is_file())
        self.assertEqual(self.run_cli("remove", "protoncalendar", "--purge", "--yes"), 0, self.errors)
        self.assertFalse(shared.exists())

    def taskbar(self, pinned=None):
        """The layout of a Plasma panel with a taskbar, to which ``pinned`` is pinned, if given."""
        layout = self.paths.plasma_layout
        layout.parent.mkdir(parents=True, exist_ok=True)
        launchers = f"\n[Containments][1][Applets][2][Configuration][General]\nlaunchers={pinned}\n" if pinned else ""
        layout.write_text(f"[Containments][1]\nplugin=org.kde.panel\n\n[Containments][1][Applets][2]\nplugin=org.kde.plasma.icontasks\n{launchers}")
        return layout

    def test_helium_joins_desktop_modes_menu_and_taskbar_and_leaves_them_when_removed(self):
        layout = self.taskbar()
        self.install("helium")
        entry = self.paths.desktop_entry("helium")
        self.assertEqual(entry, self.home / ".local/share/applications/nonsteamapps-helium.desktop")
        text = entry.read_text()
        wrapper = launch._runtime(self.paths).executable
        self.assertEqual(wrapper, self.paths.helium / "current" / "helium-wrapper")
        for line in (f'Exec="{wrapper}" --class=nonsteamapps-helium %U', f'Exec="{wrapper}" --class=nonsteamapps-helium',
                     f'Exec="{wrapper}" --class=nonsteamapps-helium --incognito', f"Icon={self.paths.helium / 'current' / 'product_logo_256.png'}",
                     "StartupWMClass=nonsteamapps-helium", "GenericName=Web Browser", "GenericName[de]=Web-Browser",
                     "MimeType=text/html;x-scheme-handler/http;x-scheme-handler/https;", "Name=New Incognito Window"):
            self.assertIn(line + "\n", text)
        self.assertNotIn("Exec=helium", text)
        self.assertNotIn(str(self.paths.app_link("helium")), text)
        self.assertIn("Added Helium to Desktop Mode's applications menu and taskbar", self.errors)
        pinned = ("[Containments][1][Applets][2][Configuration][General]\nlaunchers=applications:systemsettings.desktop,"
                  "applications:org.kde.discover.desktop,preferred://filemanager,preferred://browser,applications:nonsteamapps-helium.desktop\n")
        self.assertIn(pinned, layout.read_text())
        self.install("helium")
        self.assertEqual(layout.read_text().count("nonsteamapps-helium"), 1)
        self.assertEqual(self.run_cli("remove", "helium", "--yes"), 0, self.errors)
        self.assertFalse(entry.exists())
        self.assertNotIn("nonsteamapps-helium", layout.read_text())
        self.assertIn("Took Helium off Desktop Mode's taskbar", self.errors)
        layout.unlink()
        self.install("helium")
        self.assertIn("Plasma's taskbar could not be changed, so pin it from the menu", self.errors)
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertFalse(entry.exists())

    def test_konsole_is_pinned_to_the_taskbar_once_and_an_uninstall_takes_it_off(self):
        layout, konsole = self.taskbar(), "applications:org.kde.konsole.desktop"
        self.install("localsend")
        self.assertNotIn(konsole, layout.read_text())
        self.konsole_installed()
        self.install("localsend")
        self.assertIn("Pinned Konsole to Desktop Mode's taskbar", self.errors)
        self.assertIn(f",preferred://browser,{konsole}\n", layout.read_text())
        self.install("localsend")
        self.assertNotIn("Pinned Konsole", self.errors)
        self.assertEqual(layout.read_text().count(konsole), 1)
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertIn("Took Konsole off Desktop Mode's taskbar, where NonSteamApps pinned it", self.errors)
        self.assertNotIn(konsole, layout.read_text())

    def konsole_installed(self):
        (self.system / "applications").mkdir(parents=True, exist_ok=True)
        (self.system / "applications" / "org.kde.konsole.desktop").write_text("[Desktop Entry]\nName=Konsole\n")

    def test_a_konsole_already_on_the_taskbar_stays_there_at_uninstall(self):
        konsole = "applications:org.kde.konsole.desktop"
        layout = self.taskbar(konsole)
        self.konsole_installed()
        self.install("localsend")
        self.assertNotIn("Pinned Konsole", self.errors)
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertNotIn("Took Konsole off", self.errors)
        self.assertIn(f"launchers={konsole}\n", layout.read_text())

    def test_konsole_taken_off_the_taskbar_stays_off(self):
        layout, konsole = self.taskbar(), "applications:org.kde.konsole.desktop"
        self.konsole_installed()
        self.install("localsend")
        self.assertIn("Pinned Konsole to Desktop Mode's taskbar", self.errors)
        self.assertTrue(desktop.unpin(konsole, layout, {}))
        self.install("localsend")
        self.assertNotIn(konsole, layout.read_text())
        with mock.patch.object(helium.Runtime, "update", return_value=None):
            self.assertEqual(self.run_cli("update"), 0, self.errors)
        self.assertNotIn(konsole, layout.read_text())

    def test_konsole_waits_for_a_taskbar_it_can_be_pinned_to(self):
        self.konsole_installed()
        self.install("localsend")
        self.assertIn("Konsole could not be pinned to Desktop Mode's taskbar yet; the next install or update tries again", self.errors)
        layout = self.taskbar()
        with mock.patch.object(helium.Runtime, "update", return_value=None):
            self.assertEqual(self.run_cli("update"), 0, self.errors)
        self.assertIn("Pinned Konsole to Desktop Mode's taskbar", self.errors)
        self.assertIn("applications:org.kde.konsole.desktop", layout.read_text())

    def test_without_heliums_own_entry_desktop_mode_still_starts_helium_itself(self):
        bare = self.tmp / "bare"
        bare.mkdir()
        self.helium_archive = _fakes.make_helium_archive(bare, own_entry=False)
        self.install("helium")
        text = self.paths.desktop_entry("helium").read_text()
        for line in (f'Exec="{launch._runtime(self.paths).executable}" --class=nonsteamapps-helium %U', f"Icon={self.paths.artwork('helium') / 'icon.png'}",
                     "StartupWMClass=nonsteamapps-helium", "GenericName=Web Browser", "Categories=Network;WebBrowser;"):
            self.assertIn(line + "\n", text)

    def test_update_rewrites_an_earlier_entry_but_brings_back_none_the_user_removed(self):
        layout = self.taskbar()
        self.install("helium")
        entry = self.paths.desktop_entry("helium")
        current = entry.read_text()
        entry.write_text(f'[Desktop Entry]\nType=Application\nName=Helium\nExec="{self.paths.app_link("helium")}" %U\nStartupWMClass=nonsteamapps-helium\n')
        pinned = layout.read_text()
        with mock.patch.object(helium.Runtime, "update", return_value=None):
            self.assertEqual(self.run_cli("update"), 0, self.errors)
            self.assertEqual(entry.read_text(), current)
            self.assertIn("Refreshed Helium's entry in Desktop Mode's applications menu", self.errors)
            self.assertEqual(layout.read_text(), pinned)
            self.assertEqual(self.run_cli("update"), 0, self.errors)
            self.assertNotIn("Refreshed Helium's entry", self.errors)
            entry.unlink()
            self.assertEqual(self.run_cli("update"), 0, self.errors)
        self.assertFalse(entry.exists())

    def test_protondb_opens_the_library_of_the_account_that_starts_it(self):
        self.install("protondb")
        argv, _ = self.launch("protondb", "--steam-account", str(BETA))
        self.assertEqual(argv[-1], f"https://www.protondb.com/dashboard/{76561197960265728 + BETA}?nonsteamapps=library")
        self.assertIn(f"--load-extension={self.paths.focus_extension},{self.paths.extension('protondb')}", argv)
        self.assertTrue((self.paths.extension("protondb") / "library.js").is_file())
        self.assertIn("--kiosk", argv)
        _fakes.set_setting(self.paths.settings, cli.PER_ACCOUNT, "0")
        argv, _ = self.launch("protondb", "--steam-account", str(BETA))
        self.assertEqual(argv[-1], "https://www.protondb.com/")

    def test_steamdb_reads_its_icons_from_the_manifest_its_home_page_does_not_name(self):
        source = cli._icon_source(self.paths, apps.by_id("steamdb"))
        self.assertEqual(source, artwork.Source("site", "https://steamdb.info/", "https://steamdb.info/steamdb.webmanifest"))
        self.assertEqual(cli._icon_source(self.paths, apps.by_id("protondb")), artwork.Source("site", "https://www.protondb.com/"))

    def test_netflix_reads_its_icons_from_the_manifest_its_home_page_does_not_name(self):
        source = cli._icon_source(self.paths, apps.by_id("netflix"))
        self.assertEqual(source, artwork.Source("site", "https://www.netflix.com/", "https://www.netflix.com/site.webmanifest"))
        self.assertEqual([app.id for app in apps.APPS if app.browser and app.browser.manifest], ["netflix", "steamdb"])

    def test_nexus_mods_takes_its_icon_from_its_own_app_as_its_site_checks_a_headless_browser(self):
        icon = "https://raw.githubusercontent.com/Nexus-Mods/NexusMods.App/v0.21.1/src/NexusMods.App/icon.svg"
        self.assertEqual(cli._icon_source(self.paths, apps.by_id("nexusmods")), artwork.Source("url", icon))
        self.assertEqual([app.id for app in apps.APPS if app.browser and app.browser.icon], ["nexusmods", "ggdeals", "steamladder"])
        self.assertEqual(cli._icon_source(self.paths, apps.by_id("ggdeals")), artwork.Source("url", "https://gg.deals/apple-touch-icon.png"))
        self.assertEqual(cli._icon_source(self.paths, apps.by_id("opencritic")), artwork.Source("site", "https://opencritic.com/"))

    def test_steamdb_starts_with_its_sign_in_extension_and_the_account_in_the_address(self):
        self.install("steamdb")
        argv, _ = self.launch("steamdb", "--steam-account", str(BETA))
        self.assertEqual(argv[-1], f"https://steamdb.info/#nonsteamapps={76561197960265728 + BETA}")
        self.assertIn(f"--load-extension={self.paths.focus_extension},{self.paths.extension('steamdb')}", argv)
        for name in ("manifest.json", "steamdb.js", "openid.js"):
            self.assertTrue((self.paths.extension("steamdb") / name).is_file(), name)
        self.assertIn("--kiosk", argv)
        _fakes.set_setting(self.paths.settings, cli.PER_ACCOUNT, "0")
        argv, _ = self.launch("steamdb", "--steam-account", str(BETA))
        self.assertEqual(argv[-1], "https://steamdb.info/")

    def test_the_settings_choose_the_scale_and_services(self):
        self.install("helium")
        _fakes.set_setting(self.paths.settings, launch.TV_SCALE, "1.25")
        _fakes.set_setting(self.paths.settings, cli.HELIUM_SERVICES, "0")
        argv, _ = self.launch("helium")
        self.assertIn("--force-device-scale-factor=1.25", argv)
        self.assertIn("--start-maximized", argv)
        preferences = json.loads((self.paths.profiles / "helium" / str(ALPHA) / "Default" / "Preferences").read_text())
        self.assertFalse(preferences["helium"]["services"]["enabled"])

    def test_helium_takes_each_key_of_steams_keyboard_once(self):
        self.install("helium")
        for given, used in (("Steam", "simple"), ("fcitx", "fcitx")):
            with mock.patch.dict(os.environ, {"GTK_IM_MODULE": given}):
                self.launch("helium", "--steam-account", str(ALPHA))
                self.assertEqual(os.environ["GTK_IM_MODULE"], used)

    def test_helium_and_flatpak_apps_start_without_steams_overlay_or_runtime(self):
        self.install("hbomax")
        steam = {
            "LD_PRELOAD": "/home/deck/.local/share/Steam/ubuntu12_32/gameoverlayrenderer.so:"
                          "/home/deck/.local/share/Steam/ubuntu12_64/gameoverlayrenderer.so",
            "LD_LIBRARY_PATH": "/home/deck/.local/share/Steam/ubuntu12_32/steam-runtime/lib",
            "SYSTEM_LD_LIBRARY_PATH": "",
        }
        for app_id in ("hbomax", "youtube"):
            os.environ.update(steam)
            self.launch(app_id, "--steam-account", str(ALPHA))
            self.assertNotIn("LD_PRELOAD", os.environ, app_id)
            self.assertNotIn("LD_LIBRARY_PATH", os.environ, app_id)

    def test_in_game_mode_the_browser_window_fills_the_screen_and_keeps_its_tabs(self):
        self.install("helium", "netflix")
        with self.game_mode(size=(1920, 1080)), \
                mock.patch("nonsteamapps.x11.watch") as watch:
            argv, _ = self.launch("helium", "--steam-account", str(ALPHA))
            watch.assert_called_once_with(("nonsteamapps-helium",), os.getpid())
            self.assertIn("--window-size=1280,720", argv)
            self.assertIn("--window-position=0,0", argv)
            self.assertNotIn("--start-maximized", argv)
            watch.reset_mock()
            argv, _ = self.launch("netflix", "--steam-account", str(ALPHA))
            watch.assert_not_called()
            self.assertIn("--kiosk", argv)
        argv, _ = self.launch("helium", "--steam-account", str(ALPHA))
        self.assertIn("--start-maximized", argv)

    def test_on_a_steam_decks_own_screen_helium_is_larger_with_spacious_controls_and_overlay_scrollbars(self):
        overlay = f"--enable-features={browser.FEATURES},OverlayScrollbar:mode/overlay"
        self.install("helium", "netflix")
        self.launch("helium", "--steam-account", str(BETA))
        with _paths.on_device("steam-deck"), mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=True), \
                mock.patch("nonsteamapps.x11.watch"):
            with mock.patch("nonsteamapps.display.screen_size", return_value=(1280, 800)):
                argv, _ = self.launch("helium", "--steam-account", str(ALPHA))
                kiosk, _ = self.launch("netflix", "--steam-account", str(ALPHA))
            with mock.patch("nonsteamapps.display.screen_size", return_value=(1920, 1080)):
                docked, _ = self.launch("helium", "--steam-account", str(ALPHA))
        for flag in ("--force-device-scale-factor=1.25", "--window-size=1024,640", overlay):
            self.assertIn(flag, argv)
        self.assertIn("--force-device-scale-factor=1.25", kiosk)
        self.assertIn(overlay, kiosk)
        self.assertIn("--force-device-scale-factor=1.5", docked)
        self.assertIn("--window-size=1280,720", docked)
        self.assertEqual(self.density("helium", ALPHA), 1)
        self.assertIsNone(self.density("helium", BETA))
        argv, _ = self.launch("helium", "--steam-account", str(BETA))
        self.assertIn(f"--enable-features={browser.FEATURES}", argv)
        self.assertFalse(any(flag.startswith("--force-device-scale-factor") for flag in argv))
        with _paths.on_device("steam-deck-oled"):
            self.install("helium")
        self.assertEqual(self.density("helium", BETA), 1)
        self.assertIn("Put back Helium's TV settings", self.errors)

    def test_on_a_steam_decks_own_screen_apps_laid_out_for_a_desktop_are_larger_and_tv_layouts_stay(self):
        self.install("element", "vlc", "youtube", "jellyfin", "protontricks", "localsend")

        def started(name, size, app_id):
            with _paths.on_device(name), self.game_mode(size=size):
                argv, _ = self.launch(app_id, "--steam-account", str(ALPHA))
            return argv

        self.assertIn("--force-device-scale-factor=1.25", started("steam-deck", (1280, 800), "element"))
        self.assertIn("--env=QT_SCALE_FACTOR=1.25", started("steam-deck-oled", (1280, 800), "vlc"))
        tricks = started("steam-deck", (1280, 800), "protontricks")
        self.assertIn("--env=GDK_DPI_SCALE=1.25", tricks)
        self.assertFalse(any(argument.startswith("--env=GDK_SCALE=") for argument in tricks))
        for app_id, flag in (("youtube", "--force-device-scale-factor"), ("jellyfin", "--scale-factor"), ("localsend", "--env=GDK_SCALE")):
            with self.subTest(app_id):
                self.assertFalse(any(argument.startswith(flag) for argument in started("steam-deck", (1280, 800), app_id)))
        self.assertFalse(any(argument.startswith("--force-device-scale-factor") for argument in started("steam-machine", (1280, 800), "element")))
        self.assertIn("--force-device-scale-factor=1.5", started("steam-deck", (1920, 1080), "element"))
        self.assertIn("--force-device-scale-factor=2", started("steam-deck", (3840, 2160), "youtube"))

    def density(self, app_id, account):
        state = json.loads((self.paths.profile(app_id, account) / "Local State").read_text())
        return state["helium"].get("browser", {}).get("ui_density")

    def test_the_helium_browser_gets_bitwardens_extension_while_bitwarden_is_installed(self):
        extension = apps.by_id("bitwarden").helium_extension
        self.install("helium", "protondb")
        self.launch("helium", "--steam-account", str(ALPHA))
        offered = self.paths.profile("helium", ALPHA) / "External Extensions" / f"{extension}.json"
        self.assertFalse(offered.exists())
        self.install("bitwarden")
        with mock.patch("nonsteamapps.launch._redirect"), contextlib.redirect_stdout(io.StringIO()) as output, \
                mock.patch("nonsteamapps.launch.os.execv", side_effect=fake_exec), self.assertRaises(Exec):
            launch.main(["helium", "--steam-account", str(ALPHA)], self.paths, self.flatpak)
        self.assertEqual(json.loads(offered.read_text()), {"external_update_url": "https://clients2.google.com/service/update2/crx"})
        preferences = json.loads((self.paths.profile("helium", ALPHA) / "Default" / "Preferences").read_text())
        self.assertEqual(preferences["extensions"]["pinned_extensions"], [extension])
        self.assertIn("Helium installs Bitwarden's extension from the Chrome Web Store, as Bitwarden is installed", output.getvalue())
        self.launch("protondb", "--steam-account", str(ALPHA))
        self.assertFalse((self.paths.profile("protondb", ALPHA) / "External Extensions").exists())
        self.assertEqual(self.run_cli("remove", "bitwarden", "--yes"), 0, self.errors)
        self.launch("helium", "--steam-account", str(ALPHA))
        self.assertFalse(offered.exists())

    def test_helium_says_when_its_services_are_off_and_it_cannot_fetch_an_extension(self):
        self.install("helium", "bitwarden")
        self.paths.settings.write_text("HELIUM_SERVICES=0\n")
        with mock.patch("nonsteamapps.launch._redirect"), contextlib.redirect_stdout(io.StringIO()) as output, \
                mock.patch("nonsteamapps.launch.os.execv", side_effect=fake_exec), self.assertRaises(Exec):
            launch.main(["helium", "--steam-account", str(ALPHA)], self.paths, self.flatpak)
        self.assertIn("Helium cannot download Bitwarden's extension while its services are off (HELIUM_SERVICES=0)", output.getvalue())

    def test_game_mode_scales_the_pages_for_the_tv(self):
        self.install("hbomax")
        with self.game_mode(2160):
            argv, _ = self.launch("hbomax", "--steam-account", str(ALPHA))
        self.assertIn("--force-device-scale-factor=3", argv)
        self.assertIn("--ozone-platform=x11", argv)
        self.assertEqual(argv[-1], "https://www.hbomax.com/")

    def test_helium_goes_with_the_last_app_that_uses_it(self):
        self.install("helium", "primevideo")
        self.assertEqual(self.run_cli("remove", "primevideo", "--yes"), 0, self.errors)
        self.assertTrue(self.paths.helium.is_dir())
        self.assertEqual(self.run_cli("remove", "helium", "--yes"), 0, self.errors)
        self.assertFalse(self.paths.helium.exists())
        with mock.patch("nonsteamapps.launch._redirect"):
            self.assertEqual(self.run_cli("launch", "helium"), 1)
        self.assertIn("Helium is not installed", self.errors)

    def test_uninstall_keeps_helium_sign_ins_unless_purged(self):
        self.install("helium")
        self.launch("helium")
        self.assertEqual(self.run_cli("uninstall", "--yes"), 0, self.errors)
        self.assertEqual([path.name for path in self.paths.program.iterdir()], ["profiles"])
        self.assertTrue((self.paths.profiles / "helium" / str(ALPHA) / "Default" / "Preferences").is_file())

    def test_update_checks_helium_and_rollback_switches_back(self):
        self.install("helium")
        with mock.patch.object(helium.Runtime, "update", return_value="0.0.0.2"):
            self.assertEqual(self.run_cli("update"), 0, self.errors)
        self.assertIn("Updated Helium from 0.0.0.1 to 0.0.0.2", self.errors)
        self.assertEqual(self.run_cli("rollback"), 1)
        newer = self.tmp / "newer"
        newer.mkdir()
        self.assertEqual(self.run_cli("install", "helium", "--yes", "--no-auto-update",
                                      "--helium-archive", str(_fakes.make_helium_archive(newer, "0.0.0.2")), "--skip-verify"), 0, self.errors)
        self.assertEqual(self.run_cli("rollback"), 0, self.errors)
        self.assertEqual(launch._runtime(self.paths).current(), "0.0.0.1")


class KytyTests(CliTestCase):
    def launch_kyty(self, account=BETA, game_mode=False):
        with mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=game_mode), \
                mock.patch("nonsteamapps.display.screen_height", return_value=1080), \
                mock.patch("nonsteamapps.launch.os.chdir") as chdir, \
                mock.patch("nonsteamapps.x11.watch") as watch, \
                mock.patch.dict(os.environ):
            argv, _ = self.launch("kytyps5", "--steam-account", str(account))
            environ = dict(os.environ)
        return argv, environ, chdir, watch

    def test_kytyps5_starts_in_each_accounts_folder_with_its_saves_and_no_terminal_window(self):
        self.install("kytyps5")
        self.assertIn("Installing KytyPS5 2026-11-02 (dfec14a) without checking that it is the project's own (--skip-verify)", self.errors)
        build = self.paths.kyty / "current"
        argv, environ, chdir, watch = self.launch_kyty()
        home = self.paths.profile("kytyps5", BETA)
        self.assertEqual(argv, [str(home / "kyty_launcher")])
        chdir.assert_called_once_with(home)
        self.assertTrue(os.path.samefile(home / "kyty_emulator", build / "kyty_emulator"))
        self.assertFalse(os.path.lexists(home / "kyty_updater"))
        self.assertEqual(environ["TERMINAL"], str(self.paths.program / "share" / "kytyps5" / "terminal"))
        self.assertTrue(os.access(environ["TERMINAL"], os.X_OK))
        settings = (home / "Kyty.ini").read_text()
        for line in ("check_updates_on_startup=false", "theme=1", "grid_view=true", "grid_icon_width=256"):
            self.assertIn(line + "\n", settings)
        self.assertEqual(json.loads((home / "nonsteamapps.json").read_text()), {"changes": ["2.25.0"]})
        self.assertIn('\nhost_input_mapping="Pad:Cross=South", ', settings)
        self.assertIn('"Pad:TouchPad=Touchpad", "Pad:TouchPadRight=Back"\n', settings)
        self.assertIn("\nscreen_resolution=1920x1080\n", settings)
        self.assertNotIn("RESOURCE_NAME", environ)
        watch.assert_not_called()
        argv, environ, _, watch = self.launch_kyty(game_mode=True)
        watch.assert_called_once_with(("nonsteamapps-kytyps5",), os.getpid())
        self.assertEqual([environ[name] for name in ("RESOURCE_NAME", "SDL_APP_ID", "QT_QPA_PLATFORM", "SDL_VIDEO_DRIVER", "QT_SCALE_FACTOR")],
                         ["nonsteamapps-kytyps5", "nonsteamapps-kytyps5", "xcb", "x11", "1.5"])
        games = self.home / "Games" / "PS5"
        self.assertIn(f"game_dirs={games}\n", (home / "Kyty.ini").read_text())
        self.assertTrue(games.is_dir())
        card = self.home / "SD card" / "PS5"
        card.mkdir(parents=True)
        apps.IniSettings("Kyty.ini", (("Launcher", "game_dirs", f"{card}, /home/deck/PS5"),)).apply(home)
        self.launch_kyty(account=ALPHA)
        alpha = self.paths.profile("kytyps5", ALPHA)
        self.assertIn(f"game_dirs={card}, /home/deck/PS5\n", (alpha / "Kyty.ini").read_text())
        self.assertNotIn(str(games), (alpha / "Kyty.ini").read_text())
        self.assertIn("check_updates_on_startup=false", (alpha / "Kyty.ini").read_text())
        self.assertEqual((alpha / "_DownloadData").resolve(), (home / "_DownloadData").resolve())
        self.assertEqual((alpha / "_DownloadData").resolve(), self.paths.profiles / "kytyps5" / "games" / "_DownloadData")
        (home / "Kyty.ini").write_text("[MainDialog]\ncheck_updates_on_startup=true\n[GameConfigurations]\nsize=1\n")
        self.install("kytyps5")
        self.assertEqual((home / "Kyty.ini").read_text(), "[MainDialog]\ncheck_updates_on_startup=false\ntheme=1\n[GameConfigurations]\nsize=1\n"
                                                          "\n[Launcher]\ngrid_view=true\ngrid_icon_width=256\n")

    def test_kytyps5_gets_a_games_folder_while_none_it_lists_exists(self):
        self.install("kytyps5")
        home = self.paths.profile("kytyps5", BETA)
        home.mkdir(parents=True)
        old = self.home / "Old PS5"
        old.mkdir()
        (home / "Kyty.ini").write_text(f"[Launcher]\ngame_dir={old}\n")
        self.launch_kyty()
        self.assertEqual((home / "Kyty.ini").read_text().count("game_dir"), 1)
        self.assertFalse((self.home / "Games").exists())
        games = self.home / "Games" / "PS5"
        old.rmdir()
        self.launch_kyty()
        self.assertIn(f"game_dirs={old}, {games}\n", (home / "Kyty.ini").read_text())
        self.assertTrue(games.is_dir())
        (home / "Kyty.ini").write_text('[Launcher]\ngame_dirs="/run/media/deck/SD, card/PS5"\n')
        self.launch_kyty()
        self.assertIn(f'game_dirs="/run/media/deck/SD, card/PS5", {games}\n', (home / "Kyty.ini").read_text())
        self.launch_kyty()
        self.assertEqual((home / "Kyty.ini").read_text().count(str(games)), 1)

    def test_an_existing_kytyps5_folder_keeps_its_theme_until_an_install_puts_the_tv_settings_back(self):
        self.install("kytyps5")
        home = self.paths.profile("kytyps5", BETA)
        home.mkdir(parents=True)
        (home / "Kyty.ini").write_text("[MainDialog]\ntheme=0\n[Launcher]\ngrid_view=false\n")
        self.launch_kyty()
        self.assertIn("theme=0\n", (home / "Kyty.ini").read_text())
        self.install("kytyps5")
        settings = (home / "Kyty.ini").read_text()
        self.assertIn("theme=1\n", settings)
        self.assertIn("grid_view=true\n", settings)
        (home / "Kyty.ini").write_text(settings.replace("theme=1", "theme=2"))
        self.launch_kyty()
        self.assertIn("theme=2\n", (home / "Kyty.ini").read_text())

    def test_kytyps5_updates_only_when_asked_and_rolls_back(self):
        self.install("kytyps5")
        newer = "KytyPS5-2026-11-05-5555555"
        archive = _fakes.make_kyty_archive(self.tmp / "newer", newer)
        releases = json.dumps([_fakes.kyty_release(archive, newer, "2026-11-05T08:00:00Z")])
        with mock.patch("nonsteamapps.builds.net.fetch_text", return_value=releases), \
                mock.patch("nonsteamapps.builds.net.download", side_effect=lambda url, target, progress=None: shutil.copyfile(archive, target)):
            self.assertEqual(self.run_cli("update", "--apps-only"), 0, self.errors)
            self.assertEqual(launch._kyty(self.paths).current(), _fakes.KYTY_TAG)
            self.assertEqual(self.run_cli("update"), 0, self.errors)
        self.assertIn("Updated KytyPS5 from 2026-11-02 (dfec14a) to 2026-11-05 (5555555)", self.errors)
        self.assertEqual(launch._kyty(self.paths).current(), newer)
        self.assertEqual(self.run_cli("rollback", "kytyps5"), 0, self.errors)
        self.assertEqual(launch._kyty(self.paths).current(), _fakes.KYTY_TAG)
        self.assertEqual(self.run_cli("doctor", "--all"), 0)
        self.assertIn("KytyPS5    2026-11-02 (dfec14a) (also 2026-11-05 (5555555))", self.output)

    def test_removing_kytyps5_removes_its_builds_and_keeps_the_saves_unless_purged(self):
        self.install("kytyps5")
        self.launch_kyty()
        saves = self.paths.profile("kytyps5", BETA) / "_SaveData"
        saves.mkdir()
        self.assertEqual(self.run_cli("remove", "kytyps5", "--yes"), 0, self.errors)
        self.assertFalse(self.paths.kyty.exists())
        self.assertTrue(saves.is_dir())
        self.assertEqual(sorted(path.name for path in saves.parent.iterdir()), ["Kyty.ini", "_DownloadData", "_PipelineCache", "_SaveData", "nonsteamapps.json"])
        self.assertTrue((saves.parent / "_DownloadData").is_symlink())
        self.assertTrue((self.paths.profiles / "kytyps5" / "games" / "_DownloadData").is_dir())
        self.install("kytyps5")
        self.assertEqual(self.run_cli("remove", "kytyps5", "--purge", "--yes"), 0, self.errors)
        self.assertFalse((self.paths.profiles / "kytyps5").exists())

    def test_without_its_download_the_other_apps_are_installed_and_kytyps5_alone_fails(self):
        with mock.patch("nonsteamapps.builds.net.fetch_text", side_effect=OSError("offline")):
            self.assertEqual(self.run_cli("install", "localsend", "kytyps5", "--yes", "--no-auto-update"), 1, self.errors)
            self.assertIn("KytyPS5 was not installed, so it is left out", self.errors)
            again = f"To try again, run: {self.paths.command} install kytyps5 --yes --no-auto-update\n"
            self.assertTrue(self.errors.endswith(f"warning: KytyPS5 was left out. {again}"), self.errors)
            self.assertEqual(list(config.Record.load(self.paths.record).apps), ["localsend"])
            self.assertNotEqual(self.run_cli("install", "kytyps5", "--yes", "--no-auto-update"), 0)
        self.assertTrue(self.errors.endswith(
            f"could not read KytyPS5's releases from GitHub: offline\nerror: No app was installed. {again}"), self.errors)


class RecompiaTests(CliTestCase):
    def setUp(self):
        super().setUp()
        self.archive = _fakes.make_recompia_archive(self.tmp)

    def add(self, *options):
        return self.run_cli("install", "recompia", "--yes", "--no-auto-update", "--recompia-archive", str(self.archive), "--skip-verify", *options)

    def test_it_starts_in_the_one_folder_every_account_shares(self):
        self.assertEqual(self.add(), 0, self.errors)
        for account in (ALPHA, BETA):
            with mock.patch("nonsteamapps.launch.os.chdir") as chdir, mock.patch.dict(os.environ), self.game_mode(2160):
                argv, _ = self.launch("recompia", "--steam-account", str(account))
                self.assertEqual((argv, os.environ["SDL_APP_ID"]), ([str(self.paths.recompia / "Recompia.AppImage")], "recompia"))
            chdir.assert_called_once_with(self.paths.recompia)

    def test_an_update_leaves_it_to_update_itself_and_only_puts_it_back_where_it_is_gone(self):
        self.assertEqual(self.add(), 0, self.errors)
        with mock.patch("nonsteamapps.recompia.Runtime.update", return_value="v0.28.8") as update:
            self.assertEqual(self.run_cli("update", "--no-restart-steam"), 0, self.errors)
            update.assert_not_called()
            (self.paths.recompia / "Recompia.AppImage").unlink()
            self.assertEqual(self.run_cli("update", "--apps-only"), 0, self.errors)
            update.assert_not_called()
            self.assertEqual(self.run_cli("update", "--no-restart-steam"), 0, self.errors)
            update.assert_called_once()

    def test_removal_keeps_its_saves_unless_the_data_goes_too(self):
        self.assertEqual(self.add(), 0, self.errors)
        (self.paths.recompia / "save").mkdir()
        self.assertEqual(self.run_cli("remove", "recompia", "--yes"), 0, self.errors)
        self.assertIn("what it keeps, such as its saves, stays in", self.errors)
        self.assertEqual([path.name for path in self.paths.recompia.iterdir()], ["save"])
        self.assertEqual(self.add(), 0, self.errors)
        self.assertEqual(self.run_cli("remove", "recompia", "--purge", "--yes"), 0, self.errors)
        self.assertFalse((self.paths.profiles / "recompia").exists())


@unittest.skipUnless(shutil.which("openssl"), "openssl is not installed")
class LongshotTests(CliTestCase):
    def add(self):
        launcher = _fakes.make_longshot_launcher(self.tmp)
        with mock.patch("nonsteamapps.config.Paths.longshot_key", launcher.with_name("key.pem")):
            return self.run_cli("install", "longshot", "--yes", "--no-auto-update", "--longshot-archive", str(launcher))

    def test_it_starts_full_screen_in_game_mode_from_the_one_folder_every_account_shares(self):
        self.assertEqual(self.add(), 0, self.errors)
        with mock.patch("nonsteamapps.launch.os.chdir") as chdir, mock.patch.dict(os.environ), self.game_mode(2160):
            argv, _ = self.launch("longshot", "--steam-account", str(ALPHA))
            self.assertEqual((argv, os.environ["LONGSHOT_LAUNCHER_TV"]), ([str(self.paths.longshot / "LongshotLauncher.AppImage")], "1"))
        chdir.assert_called_once_with(self.paths.longshot)

    def test_removal_keeps_its_saves(self):
        self.assertEqual(self.add(), 0, self.errors)
        save = self.paths.longshot / "Longshot" / "data" / "profiles" / "save"
        save.parent.mkdir()
        save.write_text("mine")
        self.assertEqual(self.run_cli("remove", "longshot", "--yes"), 0, self.errors)
        self.assertEqual(save.read_text(), "mine")
        self.assertFalse((self.paths.longshot / "LongshotLauncher.AppImage").exists())


class LichiiTests(CliTestCase):
    def launch_lichii(self, account=ALPHA, game_mode=False):
        with mock.patch("nonsteamapps.steamclient.in_game_mode", return_value=game_mode), \
                mock.patch("nonsteamapps.display.screen_size", return_value=(3840, 2160)), \
                mock.patch("nonsteamapps.launch.os.chdir") as chdir, \
                mock.patch.dict(os.environ):
            argv, _ = self.launch("lichii", "--steam-account", str(account))
            environ = dict(os.environ)
        return argv, environ, chdir

    def test_lichii_starts_its_appimage_in_each_accounts_folder_set_up_as_eden_is(self):
        self.install("lichii")
        tag = launch._lichii(self.paths).current()
        self.assertIn(f"Installing Lichii {lichii.Runtime(Path()).describe(tag)} without checking that it is the project's own (--skip-verify)", self.errors)
        program = self.paths.lichii / "current" / lichii.PROGRAM
        folder = self.paths.profile("lichii", ALPHA)
        switch, games = self.home / "Games" / "Switch", self.home / "Games" / "Switch2"
        keys = self.home / ".var/app/dev.eden_emu.eden/data/eden/keys"
        keys.mkdir(parents=True)
        (keys / "prod.keys").write_text("header_key = 00\n")
        firmware = self.home / ".var/app/dev.eden_emu.eden/data/eden/nand/system/Contents/registered"
        firmware.mkdir(parents=True)
        (firmware / "aa.nca").write_bytes(b"firmware")
        argv, environ, chdir = self.launch_lichii()
        self.assertEqual(argv, [str(program), "-f"])
        chdir.assert_called_once_with(folder)
        self.assertEqual(environ["QT_QPA_PLATFORM"], "xcb")
        settings = (folder / "user/config/qt-config.ini").read_text()
        for line in ("check_for_updates=false", "fullscreen=true", f"Paths\\gamedirs\\4\\path={switch}", f"Paths\\gamedirs\\5\\path={games}",
                     "backend=1", "astc_recompression=2", "theme=lichii", "firstStart\\default=false", "firstStart=false",
                     "automatic_reports_asked\\default=false", "automatic_reports_asked=true"):
            self.assertIn(line + "\n", settings)
        self.assertNotIn("colorful_dark", settings)
        self.assertEqual((lichii.build_number(tag), "last_seen_release" in settings), (0, False))
        self.assertIn("player_0_button_a=", settings)
        self.assertTrue(switch.is_dir() and games.is_dir())
        self.assertEqual((folder / "user/keys/prod.keys").read_text(), "header_key = 00\n")
        self.assertEqual((folder / "user/keys").resolve(), (self.paths.profiles / "lichii/shared/user/keys").resolve())
        self.assertEqual((folder / "user/nand/system/Contents/registered/aa.nca").read_bytes(), b"firmware")
        argv, environ, _ = self.launch_lichii(game_mode=True)
        self.assertEqual((argv, environ["QT_SCALE_FACTOR"]), ([str(program), "-f", "-qwindowgeometry", "1280x720+0+0"], "3"))
        self.assertIn("use_docked_mode=1\n", (folder / "user/config/qt-config.ini").read_text())
        (folder / "user/config/qt-config.ini").write_text(settings.replace("fullscreen=true", "fullscreen=false"))
        self.install("lichii")
        self.assertIn("Put back Lichii's TV settings (1 data folder)", self.errors)
        self.assertIn("fullscreen=true\n", (folder / "user/config/qt-config.ini").read_text())
        _fakes.set_setting(self.paths.settings, cli.PER_ACCOUNT, "0")
        _, _, chdir = self.launch_lichii()
        chdir.assert_called_once_with(self.paths.profiles / "lichii" / "shared")
        shared = (self.paths.profiles / "lichii/shared/user/config/qt-config.ini").read_text()
        self.assertIn("check_for_updates=false\n", shared)
        self.assertIn(f"path={switch}\n", shared)
        self.assertIn(f"path={games}\n", shared)

    def test_lichii_puts_the_shared_switch_and_switch_2_folders_back_in_its_game_list_beside_others(self):
        self.install("lichii")
        self.launch_lichii()
        settings = self.paths.profile("lichii", ALPHA) / "user/config/qt-config.ini"
        settings.write_text("".join(line for line in settings.read_text().splitlines(True) if "automatic_reports" not in line))
        self.launch_lichii()
        self.assertIn("automatic_reports_asked=true\n", settings.read_text())
        self.assertNotIn("automatic_reports=", settings.read_text())
        switch, games, own = self.home / "Games" / "Switch", self.home / "Games" / "Switch2", self.home / "SD card"
        own.mkdir()
        settings.write_text(settings.read_text().replace(f"Paths\\gamedirs\\5\\path={games}", f"Paths\\gamedirs\\5\\path={own}"))
        self.launch_lichii()
        listed = settings.read_text()
        for line in (f"Paths\\gamedirs\\4\\path={switch}", f"Paths\\gamedirs\\5\\path={own}", f"Paths\\gamedirs\\6\\path={games}"):
            self.assertIn(line + "\n", listed)
        self.launch_lichii()
        self.assertEqual([settings.read_text().count(f"path={folder}\n") for folder in (switch, games)], [1, 1])

    def test_lichii_updates_only_when_asked_and_rolls_back(self):
        self.install("lichii")
        installed = launch._lichii(self.paths).current()
        newer = _fakes.make_lichii_appimage(self.tmp / "newer")
        releases = json.dumps([_fakes.lichii_release(newer, "build-84")])
        with mock.patch("nonsteamapps.builds.net.fetch_text", return_value=releases), \
                mock.patch("nonsteamapps.builds.net.download", side_effect=lambda url, target, progress=None: shutil.copyfile(newer, target)):
            self.assertEqual(self.run_cli("update", "--apps-only"), 0, self.errors)
            self.assertEqual(launch._lichii(self.paths).current(), installed)
            self.assertEqual(self.run_cli("update"), 0, self.errors)
        self.assertIn(" to build 84\n", self.errors)
        self.launch_lichii()
        settings = (self.paths.profile("lichii", ALPHA) / "user/config/qt-config.ini").read_text()
        self.assertIn("last_seen_release\\default=false\nlast_seen_release=84\n", settings)
        self.assertEqual(self.run_cli("rollback", "lichii"), 0, self.errors)
        self.assertEqual(launch._lichii(self.paths).current(), installed)
        self.assertEqual(self.run_cli("doctor", "--all"), 0)
        self.assertIn(f"Lichii     {lichii.Runtime(Path()).describe(installed)} (also build 84)", self.output)
        self.assertEqual(self.run_cli("list"), 0)
        self.assertIn(f"Lichii {lichii.Runtime(Path()).describe(installed)}, from its GitHub releases", self.output)

    def test_removing_lichii_removes_its_builds_and_keeps_each_accounts_data_unless_purged(self):
        self.install("lichii")
        self.launch_lichii()
        saves = self.paths.profile("lichii", ALPHA) / "user/nand/user/save"
        saves.mkdir(parents=True)
        self.assertEqual(self.run_cli("remove", "lichii", "--yes"), 0, self.errors)
        self.assertFalse(self.paths.lichii.exists())
        self.assertTrue(saves.is_dir())
        self.assertIn("Removed Lichii's builds; each Steam account's data stays in", self.errors)
        self.install("lichii")
        self.assertEqual(self.run_cli("remove", "lichii", "--purge", "--yes"), 0, self.errors)
        self.assertFalse((self.paths.profiles / "lichii").exists())

    def test_without_its_download_the_other_apps_are_installed_and_lichii_alone_fails(self):
        with mock.patch("nonsteamapps.builds.net.fetch_text", side_effect=OSError("offline")):
            self.assertEqual(self.run_cli("install", "localsend", "lichii", "--yes", "--no-auto-update"), 1, self.errors)
            self.assertIn("Lichii was not installed, so it is left out", self.errors)
            self.assertEqual(list(config.Record.load(self.paths.record).apps), ["localsend"])
            self.assertNotEqual(self.run_cli("install", "lichii", "--yes", "--no-auto-update"), 0)
        self.assertIn("could not read Lichii's releases from GitHub: offline", self.errors)


class ArtworkTests(CliTestCase):
    PNG = b"\x89PNG\r\n\x1a\n"

    def flatpak_icon(self, app_id, data):
        path = self.home / ".local/share/flatpak/exports/share/icons/hicolor/512x512/apps" / f"{app_id}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def grid(self, app_id, slot="p.png", account=ALPHA):
        entry = self.entries(account)[apps.by_id(app_id).name]
        return steam.config_dir(self.root, account) / "grid" / f"{steam.to_unsigned32(entry.get('appid'))}{slot}"

    @staticmethod
    def drawn(slot, data, kind="png"):
        return f"fake {kind} {slot} {hashlib.sha256(data).hexdigest()[:12]}".encode()

    def test_install_draws_each_apps_artwork_around_its_own_icon(self):
        youtube = self.PNG + b"youtube"
        self.flatpak_icon("rocks.shy.VacuumTube", youtube)
        applications = self.system / "applications"
        applications.mkdir(parents=True)
        (applications / "org.kde.dolphin.desktop").write_text("[Desktop Entry]\nName=Dolphin\nExec=dolphin %u\nIcon=system-file-manager\n")
        folder = self.system / "icons/breeze/apps/48/system-file-manager.svg"
        folder.parent.mkdir(parents=True)
        folder.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        site = "https://assets.nflxext.com/icon-512.png"
        self.downloads[site] = self.PNG + b"netflix"
        with mock.patch.dict(os.environ, {"FAKE_DEVTOOLS_SITE_ICONS": json.dumps([{"url": site, "sizes": "512x512", "kind": "manifest"}])}):
            self.install("youtube", "files", "netflix", "helium", "jellyfin")
        self.assertIn("Drew Steam artwork for 4 apps around each app's own icon\n", self.errors)
        self.assertIn("Jellyfin keeps NonSteamApps' artwork, as no icon of its own was found\n", self.errors)
        for account in (ALPHA, BETA):
            self.assertEqual(self.grid("youtube", account=account).read_bytes(), self.drawn("capsule", youtube))
        self.assertEqual(self.grid("youtube", "_hero.jpg").read_bytes(), self.drawn("hero", youtube, "jpeg"))
        self.assertEqual(Path(self.entries(ALPHA)["YouTube"].get("icon")).read_bytes(), self.drawn("icon", youtube))
        self.assertEqual(self.grid("files").read_bytes(), self.drawn("capsule", folder.read_bytes()))
        self.assertEqual(self.grid("netflix", "_logo.png").read_bytes(), self.drawn("logo", self.PNG + b"netflix"))
        self.assertEqual(self.grid("jellyfin").read_bytes(), (self.paths.artwork("jellyfin") / "capsule.png").read_bytes())
        self.assertEqual(self.run_cli("doctor", "--all"), 0)
        self.assertIn(f"artwork: drawn around its own icon, {self.home}/.local/share/flatpak/exports/share/icons/hicolor/512x512/apps/rocks.shy.VacuumTube.png\n",
                      self.output)
        self.assertIn("artwork: drawn around its own icon, the icon www.netflix.com names\n", self.output)
        self.assertIn("artwork: NonSteamApps' own\n", self.output)

    def test_an_update_draws_again_only_once_an_icon_changes(self):
        icon = self.flatpak_icon("rocks.shy.VacuumTube", self.PNG + b"one")
        self.install("youtube", "helium")
        log = self.tmp / "devtools.log"
        with mock.patch.dict(os.environ, {"FAKE_DEVTOOLS_LOG": str(log)}):
            self.assertEqual(self.run_cli("update"), 0, self.errors)
            self.assertNotIn("captureScreenshot", log.read_text() if log.exists() else "")
            self.assertIn("The Steam library is up to date", self.errors)
            icon.write_bytes(self.PNG + b"two")
            self.assertEqual(self.run_cli("update"), 0, self.errors)
        self.assertIn("Drew Steam artwork for YouTube around its own icon\n", self.errors)
        self.assertEqual(self.grid("youtube").read_bytes(), self.drawn("capsule", self.PNG + b"two"))

    def test_with_app_icons_off_or_without_helium_the_apps_get_nonsteamapps_artwork(self):
        self.flatpak_icon("rocks.shy.VacuumTube", self.PNG + b"youtube")
        shipped = (self.paths.artwork("youtube") / "capsule.png").read_bytes()
        self.install("youtube")
        self.assertIn("The apps keep NonSteamApps' artwork: Helium, which draws artwork around each app's own icon, is not installed", self.errors)
        self.assertEqual(self.grid("youtube").read_bytes(), shipped)
        self.install("youtube", "helium")
        self.assertEqual(self.grid("youtube").read_bytes(), self.drawn("capsule", self.PNG + b"youtube"))
        _fakes.set_setting(self.paths.settings, cli.APP_ICONS, "0")
        self.assertEqual(self.run_cli("steam", "add", "youtube", "--yes"), 0, self.errors)
        self.assertEqual(self.grid("youtube").read_bytes(), shipped)
        self.assertNotIn("Drew Steam artwork", self.errors)

    def test_lichii_gets_its_projects_own_library_artwork_for_the_release_installed(self):
        self.install("lichii", "helium")
        self.assertEqual(self.grid("lichii").read_bytes(), (self.paths.artwork("lichii") / "capsule.png").read_bytes())
        newer = _fakes.make_lichii_appimage(self.tmp / "newer")
        releases = json.dumps([_fakes.lichii_release(newer, "build-84")])
        base = "https://raw.githubusercontent.com/zortos293/Lichii/build-84/dist/branding"
        art = {"icon": self.PNG + b"icon", "capsule": self.PNG + b"capsule", "wide": self.PNG + b"square", "logo": self.PNG + b"wordmark"}
        files = {"icon": "lichii_icon.png", "capsule": "lichii_vertical_grid.png", "wide": "lichii_square_grid.png", "logo": "lichii_logo.png"}
        self.downloads.update({f"{base}/{files[slot]}": data for slot, data in art.items()})
        with mock.patch("nonsteamapps.builds.net.fetch_text", return_value=releases), \
                mock.patch("nonsteamapps.builds.net.download", side_effect=lambda url, target, progress=None: shutil.copyfile(newer, target)):
            self.assertEqual(self.run_cli("update"), 0, self.errors)
        self.assertIn("Drew Steam artwork for Lichii around its own icon\n", self.errors)
        for slot, suffix in (("capsule", "p.png"), ("wide", ".png"), ("logo", "_logo.png")):
            self.assertEqual(self.grid("lichii", suffix).read_bytes(), self.drawn(slot, art[slot]), slot)
        self.assertEqual(self.grid("lichii", "_hero.jpg").read_bytes(), self.drawn("hero", art["icon"], "jpeg"))
        self.assertEqual(self.grid("lichii", "_icon.png").read_bytes(), self.drawn("icon", art["icon"]))
        self.assertEqual(self.run_cli("doctor", "--all"), 0)
        self.assertIn(f"artwork: drawn around its own icon, {base}/lichii_icon.png; its project's own library artwork for the capsule, logo, wide",
                      self.output)

    def test_chiaki_ng_gets_its_projects_own_library_artwork_for_the_version_installed(self):
        self.flatpak_icon("io.github.streetpea.Chiaki4deck", self.PNG + b"chiaki")
        base = "https://raw.githubusercontent.com/chiaki-ng/chiaki-ng/v1.0.0/gui/res"
        art = {"capsule": self.PNG + b"portrait", "wide": self.PNG + b"landscape", "hero": self.PNG + b"hero", "logo": self.PNG + b"logo"}
        files = {"capsule": "steam_portrait.png", "wide": "steam_landscape.png", "hero": "steam_hero.png", "logo": "steam_logo.png"}
        self.downloads.update({f"{base}/{files[slot]}": data for slot, data in art.items()})
        self.install("chiaki", "helium")
        self.assertIn("Drew Steam artwork for chiaki-ng", self.errors)
        for slot, suffix in (("capsule", "p.png"), ("wide", ".png"), ("logo", "_logo.png")):
            self.assertEqual(self.grid("chiaki", suffix).read_bytes(), self.drawn(slot, art[slot]), slot)
        self.assertEqual(self.grid("chiaki", "_hero.jpg").read_bytes(), self.drawn("hero", art["hero"], "jpeg"))
        self.assertEqual(self.grid("chiaki", "_icon.png").read_bytes(), self.drawn("icon", self.PNG + b"chiaki"))
        self.assertEqual(self.run_cli("doctor", "--all"), 0)
        self.assertIn("its project's own library artwork for the capsule, hero, logo, wide", self.output)

    def test_artwork_the_user_chose_stays_and_a_removed_app_forgets_what_was_drawn(self):
        self.flatpak_icon("rocks.shy.VacuumTube", self.PNG + b"one")
        self.install("youtube", "helium")
        chosen = self.grid("youtube")
        chosen.write_bytes(b"chosen in Steam")
        self.flatpak_icon("rocks.shy.VacuumTube", self.PNG + b"two")
        self.assertEqual(self.run_cli("update"), 0, self.errors)
        self.assertEqual(chosen.read_bytes(), b"chosen in Steam")
        self.assertEqual(self.grid("youtube", "_hero.jpg").read_bytes(), self.drawn("hero", self.PNG + b"two", "jpeg"))
        self.assertTrue((self.paths.state / "artwork" / "youtube").is_dir())
        self.assertEqual(self.run_cli("remove", "youtube", "--yes"), 0, self.errors)
        self.assertFalse((self.paths.state / "artwork" / "youtube").exists())


class EdenNX2Tests(CliTestCase):
    def builds(self):
        return len(self.fake.calls("build-init"))

    def test_eden_nx2_is_built_here_installed_as_a_flatpak_and_started_like_eden(self):
        self.install("edennx2")
        self.assertIn(f"Installed Eden-NX2 {_fakes.NX2_COMMIT[:8]} (2026-10-29)", self.errors)
        self.assertIn(f"Building Eden-NX2 from its source, the eden-nx2 branch of {nx2.REPOSITORY}", self.errors)
        self.assertEqual((self.fake.apps()[nx2.APP_ID]["installation"], self.builds()), ("user", 1))
        self.assertTrue(config.Record.load(self.paths.record).owns_flatpak("edennx2"))
        self.assertEqual(sorted(self.entries(BETA)), ["Eden-NX2"])
        folder = self.home / f".var/app/{nx2.APP_ID}/data/eden-steam-{ALPHA}"
        games = self.home / "Games" / "Switch2"
        argv, _ = self.launch("edennx2", "--steam-account", str(ALPHA))
        self.assertEqual(argv, [self.fake.command, "run", f"--cwd={folder}", f"--filesystem={games}:ro", "--nosocket=fallback-x11",
                                "--socket=x11", "--env=QT_QPA_PLATFORM=xcb", nx2.APP_ID, "-f"])
        self.assertIn(f"Paths\\gamedirs\\4\\path={games}\n", (folder / "user/config/qt-config.ini").read_text())
        self.install("edennx2")
        self.assertIn(f"Eden-NX2 {_fakes.NX2_COMMIT[:8]} (2026-10-29) is installed; for a newer build, run: {self.paths.command} update", self.errors)
        self.assertEqual(self.builds(), 1)

    def test_a_manual_update_builds_the_branchs_newest_commit_and_rollback_switches_back(self):
        self.install("edennx2", "youtube")
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertIn("Eden-NX2 is up to date", self.errors)
        self.branch = _fakes.NX2_NEWER
        self.assertEqual(self.run_cli("update", "--apps-only", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertEqual(self.builds(), 1)
        self.assertEqual(self.run_cli("update", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertIn(f"Updated Eden-NX2 from {_fakes.NX2_COMMIT[:8]} (2026-10-29) to c0ffee00 (2026-10-29)", self.errors)
        self.assertEqual(self.builds(), 2)
        self.assertNotIn(nx2.APP_ID, [argument for call in self.fake.calls("update") if not any("--commit=" in a for a in call) for argument in call])
        self.assertEqual(self.run_cli("rollback", "edennx2"), 0, self.errors)
        self.assertIn(f"Switched Eden-NX2 back to {_fakes.NX2_COMMIT[:8]} (2026-10-29). To switch to the newest again, run: {self.paths.command} update", self.errors)
        self.assertEqual(cli._nx2(self.paths, self.flatpak).current().commit, _fakes.NX2_COMMIT)
        self.assertEqual(self.run_cli("list"), 0)
        self.assertIn(f"edennx2         Eden-NX2 {_fakes.NX2_COMMIT[:8]} (2026-10-29), built here from its source (per-user Flatpak)", self.output)
        self.assertEqual(self.run_cli("doctor", "--all"), 0)
        self.assertIn(f"Eden-NX2   {_fakes.NX2_COMMIT[:8]} (2026-10-29) (also c0ffee00 (2026-10-29)); build log {self.paths.nx2 / 'build.log'}", self.output)

    def test_a_failed_build_leaves_eden_nx2_out_and_says_what_failed(self):
        with mock.patch.dict(os.environ, {"FAKE_FLATPAK_BUILD_FAIL": "cmake --build"}):
            self.assertEqual(self.run_cli("install", "localsend", "edennx2", "--yes", "--no-auto-update"), 1, self.errors)
            self.assertIn("Eden-NX2 was not installed, so it is left out: cmake --build failed with exit status 1", self.errors)
            self.assertIn("ninja: build stopped: subcommand failed.", self.errors)
            self.assertEqual(list(config.Record.load(self.paths.record).apps), ["localsend"])
            self.assertEqual(sorted(self.entries(ALPHA)), ["LocalSend"])
            self.assertEqual(self.run_cli("install", "edennx2", "--yes", "--no-auto-update"), 1)
        self.assertTrue(self.errors.endswith("\nerror: No app was installed. To try again, run: "
                                             f"{self.paths.command} install edennx2 --yes --no-auto-update\n"), self.errors)
        self.assertNotIn(nx2.APP_ID, self.fake.apps())
        self.assertEqual(self.run_cli("doctor", "--all"), 0)
        self.assertIn(f"Eden-NX2   not installed; the last build's log is {self.paths.nx2 / 'build.log'}", self.output)

    def test_removing_eden_nx2_uninstalls_it_and_deletes_its_source_and_builds(self):
        self.install("edennx2", "eden")
        self.assertEqual(self.run_cli("remove", "edennx2", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertIn("Removed Eden-NX2's builds", self.errors)
        self.assertNotIn(nx2.APP_ID, self.fake.apps())
        self.assertIn("dev.eden_emu.eden", self.fake.apps())
        self.assertFalse(self.paths.nx2.exists())
        self.assertEqual(self.fake.calls("remote-delete"), [["remote-delete", "--user", "--force", "nonsteamapps"]])
        self.install("edennx2")
        self.assertEqual(self.run_cli("uninstall", "--yes", "--no-restart-steam"), 0, self.errors)
        self.assertEqual(self.fake.apps(), {})
        self.assertEqual(len(self.fake.calls("remote-delete")), 2)


class SteamFrameTests(CliTestCase):
    """NonSteamApps on a Steam Frame, mostly in a terminal on the desktop that Steam shows in the headset."""

    def setUp(self):
        super().setUp()
        frame = _paths.on_device("steam-frame")
        frame.__enter__()
        self.addCleanup(frame.__exit__, None, None, None)
        service = mock.patch("nonsteamapps.systemd.run_apart", return_value="")
        self.handed_over = service.start()
        self.addCleanup(service.stop)

    def library(self, account=ALPHA):
        path = steam.shortcuts_path(self.root, account)
        return self.entries(account) if path.is_file() else {}

    def test_apps_without_a_build_for_it_are_named_and_not_offered(self):
        questions = []

        def confirm(question, default=False, unattended=None):
            questions.append(question)
            return question.startswith("Install YouTube")

        with mock.patch("nonsteamapps.ui.confirm", side_effect=confirm):
            self.assertEqual(self.run_cli("install", "--no-auto-update"), 0, self.errors)
        self.assertIn("Not offered: Discord, Eden-NX2, KytyPS5, Longshot, Winetricks and Bottles have no build for this Steam Frame's ARM64 processor", self.errors)
        self.assertFalse(any(name in question for question in questions for name in ("Discord", "Eden-NX2", "KytyPS5", "Winetricks", "Bottles")))
        self.assertEqual(list(self.library()), ["YouTube"])

    def test_a_headset_has_no_tv_so_steam_keeps_choosing_each_apps_resolution(self):
        path = _fakes.make_localconfig(self.root, ALPHA)
        self.install("youtube", "vlc")
        self.assertEqual(path.read_bytes(), _fakes.LOCALCONFIG)
        self.assertNotIn("On a TV", self.errors)
        self.assertNotIn("resolution", self.errors)
        self.assertEqual(self.run_cli("doctor", "youtube"), 0, self.errors)
        self.assertNotIn("resolution on a TV", self.output)

    def test_the_progress_bar_names_no_tv_remote(self):
        status, text = self.run_on_terminal("install", "vlc", "--yes", "--no-auto-update")
        self.assertEqual(status, 0, text)
        self.assertEqual(self.steps(text), ["1 of 3 · VLC", "2 of 3 · Desktop Mode and updates", "3 of 3 · Steam library"])
        status, text = self.run_on_terminal("update", "--yes")
        self.assertEqual(status, 0, text)
        self.assertEqual(self.steps(text)[-2:], ["3 of 4 · Settings and Desktop Mode", "4 of 4 · Steam library"])

    def test_an_install_leaves_them_out_and_refuses_them_alone(self):
        self.assertEqual(self.run_cli("install", "youtube", "discord", "vlc", "--yes", "--no-auto-update"), 0, self.errors)
        self.assertIn("warning: Left out: Discord has no build for this Steam Frame's ARM64 processor", self.errors)
        self.assertEqual(sorted(self.library()), ["VLC", "YouTube"])
        self.assertEqual(self.run_cli("install", "discord", "--yes", "--no-auto-update"), 1)
        self.assertIn("error: nothing installed: Discord has no build", self.errors)
        self.assertNotIn("com.discordapp.Discord", json.dumps(self.fake.calls()))

    def test_inside_steam_an_install_ends_with_a_service_that_adds_the_apps(self):
        with self.steam_in_game_mode():
            self.assertEqual(self.run_cli("install", "youtube", "signal", "--yes", "--no-auto-update"), 0, self.errors)
        self.handed_over.assert_called_once_with("nonsteamapps-library.service", [str(self.paths.launcher), "steam", "add", "--yes"], "")
        self.assertLess(self.errors.index("==> Done"), self.errors.index("Steam closes in a moment, and this window with it"))
        self.assertEqual((self.library(), self.steam_command.calls()), ({}, []))
        self.assertEqual(self.run_cli("steam", "add", "--yes"), 0, self.errors)
        self.assertEqual(sorted(self.library()), ["Signal", "YouTube"])

    def test_inside_steam_the_artwork_is_drawn_once_and_not_again_after_the_summary_or_in_the_service(self):
        with self.steam_in_game_mode(), mock.patch("nonsteamapps.cli._draw_artwork") as draw:
            self.assertEqual(self.run_cli("install", "youtube", "--yes", "--no-auto-update"), 0, self.errors)
            draw.assert_called_once()
        with mock.patch("nonsteamapps.steamclient.handed_over", return_value=True), mock.patch("nonsteamapps.cli._draw_artwork") as draw:
            self.assertEqual(self.run_cli("steam", "add", "--yes"), 0, self.errors)
            draw.assert_not_called()

    def test_inside_steam_an_install_that_may_not_close_it_says_that_the_apps_are_not_in_the_library(self):
        answers = mock.patch("nonsteamapps.ui.confirm", side_effect=lambda question, **options: "Steam must close" not in question)
        with self.steam_in_game_mode(), answers:
            self.assertEqual(self.run_cli("install", "youtube", "--no-auto-update"), 1, self.errors)
        self.handed_over.assert_not_called()
        self.assertIn("==> Installed, with something left to do\n    Apps:      YouTube\n", self.errors)
        self.assertRegex(self.errors, r"warning: Steam was left running, .* Once Steam may close, run: \S+ steam add\n$")

    def test_inside_steam_a_removal_is_left_to_a_service_whole(self):
        self.install("youtube", "vlc")
        with self.steam_in_game_mode():
            self.assertEqual(self.run_cli("remove", "youtube", "--purge", "--yes"), 0, self.errors)
        self.handed_over.assert_called_once_with("nonsteamapps-library.service", [str(self.paths.launcher), "remove", "youtube", "--purge", "--yes"], "")
        self.assertEqual((sorted(self.library()), sorted(self.fake.apps())), (["VLC", "YouTube"], ["org.videolan.VLC", "rocks.shy.VacuumTube"]))
        self.assertEqual(list(config.Record.load(self.paths.record).apps), ["youtube", "vlc"])

    def test_what_needs_a_password_is_undone_before_a_removal_is_left_to_a_service(self):
        self.install("bitwarden")
        policy = self.home / "polkit" / "etc" / "polkit-1" / "actions" / "com.bitwarden.Bitwarden.policy"
        self.assertTrue(policy.is_file())
        self.handed_over.side_effect = lambda *service: self.assertEqual(
            (policy.exists(), config.Record.load(self.paths.record).polkit_action("bitwarden")), (False, "")) or ""
        with self.steam_in_game_mode():
            self.assertEqual(self.run_cli("remove", "bitwarden", "--yes"), 0, self.errors)
        self.handed_over.assert_called_once()
        self.assertEqual(list(config.Record.load(self.paths.record).apps), ["bitwarden"])

    def test_inside_steam_an_uninstall_hands_over_the_answers_too(self):
        self.install("youtube")
        (self.paths.program / "lib" / "nonsteamapps" / "__init__.py").touch()
        with self.steam_in_game_mode(), mock.patch.multiple("nonsteamapps.ui", confirm=mock.Mock(return_value=True), interactive=mock.Mock(return_value=True)):
            self.assertEqual(self.run_cli("uninstall", "--keep-apps"), 0, self.errors)
        self.handed_over.assert_called_once_with("nonsteamapps-library.service", [str(self.paths.launcher), "uninstall", "--keep-apps", "--purge", "--yes"], "")
        self.assertTrue(self.paths.program.is_dir())
        self.assertIn("YouTube", self.library())

    def test_inside_steam_an_update_leaves_only_the_library_to_a_service(self):
        self.install("vlc")
        path = steam.shortcuts_path(self.root, ALPHA)
        shortcuts = steam.ShortcutsFile.load(path)
        shortcuts.find(str(self.paths.app_link("vlc")))[0].set("StartDir", '"/somewhere/else"')
        shortcuts.save()
        with self.steam_in_game_mode():
            self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.handed_over.assert_called_once_with("nonsteamapps-library.service", [str(self.paths.launcher), "steam", "refresh", "--yes"], "")
        self.assertEqual(self.run_cli("steam", "refresh", "--yes"), 0, self.errors)
        self.assertEqual(self.library()["VLC"].get("StartDir"), f'"{self.paths.program}"')

    def test_list_and_a_start_say_that_an_app_has_no_build_for_it(self):
        self.assertEqual(self.run_cli("list"), 0, self.errors)
        self.assertRegex(self.output, r"\nDiscord.* no build for this Steam Frame's ARM64 processor; NonSteamApps installs Recompia only on ")
        self.assertRegex(self.output, r"\n  vlc +Your own videos")
        self.assertNotRegex(self.output, r"\n  discord ")
        self.assertEqual(self.run_cli("launch", "discord", "--verbose"), 1)
        self.assertIn("error: Discord has no build for this Steam Frame's ARM64 processor", self.errors)

    def test_a_layout_is_assigned_by_name_and_by_the_number_steam_cuts_the_id_to(self):
        _fakes.add_controller_templates(self.root)
        _fakes.add_switch_template(self.root)
        self.install("youtube")
        appid = self.library()["YouTube"].get("appid") & 0xFFFFFFFF
        self.assertEqual(appid & 0x80800000, 0x80800000)

        def assigned():
            path = steam_controller_config(self.root, ALPHA) / "configset_controller_steamframe_pair.vdf"
            return {name: entry.get("template") for name, entry in vdf.loads_text(path.read_text()).get("controller_config").items()}

        layout = "controller_steamframe_pair_nonsteamapps_youtube.vdf"
        self.assertEqual(assigned(), {"youtube": layout, str(appid & 0xFFFFFF): layout})
        self.assertTrue((_fakes.controllers.templates_dir(self.root) / layout).is_file())
        self.assertEqual(self.run_cli("remove", "youtube", "--yes"), 0, self.errors)
        self.assertEqual(assigned(), {})

    def test_an_app_starts_with_what_the_headsets_graphics_need(self):
        self.install("jellyfin", "eden", "vlc")
        for name, wanted, missing in (("jellyfin", ["--env=MESA_LOADER_DRIVER_OVERRIDE=zink", "--unset-env=QT_QPA_PLATFORMTHEME"], "VK_LOADER"),
                                      ("eden", ["--env=VK_LOADER_DRIVERS_DISABLE=lvp_icd*", "--unset-env=QT_QPA_PLATFORMTHEME"], "MESA_LOADER"),
                                      ("vlc", ["--unset-env=QT_QPA_PLATFORMTHEME"], "MESA_LOADER")):
            with self.subTest(name):
                options = launch._environment(apps.by_id(name), True)
                self.assertEqual([option for option in wanted if option in options], wanted)
                self.assertNotIn(missing, " ".join(options))
                with _paths.on_device("steam-machine"):
                    self.assertFalse(set(wanted) & set(launch._environment(apps.by_id(name), True)))


class UpdateTests(CliTestCase):
    def test_update_keeps_the_apps_and_what_the_user_changed_and_renews_nonsteamapps_artwork(self):
        self.install("youtube", "localsend")
        hero, settings = self.customise()
        before = settings.read_text()
        (self.paths.artwork("localsend") / "capsule.png").write_bytes(b"newer capsule")
        self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertEqual([call[-1] for call in self.fake.calls("install")], ["rocks.shy.VacuumTube", "org.localsend.localsend_app"])
        self.assertEqual(list(config.Record.load(self.paths.record).apps), ["youtube", "localsend"])
        entries = self.entries(ALPHA)
        self.assertEqual(sorted(entries), ["LocalSend", "My Tube"])
        self.assertEqual(entries["My Tube"].get("LaunchOptions"), f"--steam-account {ALPHA} --debug-gpu")
        self.assertEqual(hero.read_bytes(), b"chosen in Steam")
        self.assertEqual(settings.read_text(), before)
        for account in (ALPHA, BETA):
            appid = steam.to_unsigned32(self.entries(account)["LocalSend"].get("appid"))
            self.assertEqual((steam.config_dir(self.root, account) / "grid" / f"{appid}p.png").read_bytes(), b"newer capsule")
        self.assertNotIn("Put back", self.errors)
        self.assertIn("The Steam library is up to date", self.errors)

    def test_update_closes_steam_only_when_a_shortcut_must_change(self):
        self.install("localsend")
        with mock.patch("nonsteamapps.steamclient.settle", return_value=False) as settle:
            self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
            settle.assert_not_called()
            path = steam.shortcuts_path(self.root, BETA)
            shortcuts = steam.ShortcutsFile.load(path)
            shortcuts.find(str(self.paths.app_link("localsend")))[0].set("StartDir", '"/somewhere/else"')
            shortcuts.save()
            self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
            settle.assert_called_once()
        self.assertEqual(self.entries(BETA)["LocalSend"].get("StartDir"), f'"{self.paths.program}"')
        self.assertIn(f'Steam account P{BETA} ({BETA}): updated LocalSend\n', self.errors)
        self.assertNotIn(f"P{ALPHA}", self.errors)

    def test_update_adds_no_shortcut_to_an_account_without_one(self):
        self.install("localsend", "--steam-user", str(ALPHA))
        self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertFalse(steam.shortcuts_path(self.root, BETA).exists())

    def test_apps_in_no_library_are_named_with_the_command_that_adds_them(self):
        self.install("youtube", "vlc", "--no-steam")
        for added, missing in (("youtube", "YouTube and VLC are installed, but in no Steam library. To add them, run: {} steam add\n"),
                               ("vlc", "VLC is installed, but in no Steam library. To add it, run: {} steam add vlc\n")):
            self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
            self.assertIn(f"warning: {missing.format(self.paths.command)}", self.errors)
            self.assertEqual(self.run_cli("steam", "add", added, "--yes"), 0, self.errors)
        self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertNotIn("in no Steam library", self.errors)

    def test_a_steam_that_cannot_be_closed_leaves_the_library_as_it_was(self):
        self.install("localsend")
        path = steam.shortcuts_path(self.root, ALPHA)
        shortcuts = steam.ShortcutsFile.load(path)
        shortcuts.find(str(self.paths.app_link("localsend")))[0].set("StartDir", '"/somewhere/else"')
        shortcuts.save()
        with self.steam_in_game_mode():
            self.assertEqual(self.run_cli("update", "--yes"), 1, self.errors)
        self.assertRegex(self.errors, r"warning: This terminal runs inside Steam.*, then run: \S+ steam refresh\n$")
        self.assertEqual(self.entries(ALPHA)["LocalSend"].get("StartDir"), '"/somewhere/else"')

    def test_on_a_terminal_a_progress_bar_counts_the_update_beneath_its_messages(self):
        self.install("youtube", "netflix")
        status, text = self.run_on_terminal("update", "--yes")
        self.assertEqual(status, 0, text)
        self.assertEqual(self.steps(text), ["1 of 5 · NonSteamApps", "2 of 5 · Helium", "3 of 5 · Flathub apps",
                                            "4 of 5 · Settings, TV remote and Desktop Mode", "5 of 5 · Steam library"])
        self.assertIn("3 of 5 · Flathub apps · part 2 of 2, 50%, 1.0 MB/s", [line.split("%  ", 1)[1] for line in _fakes.bars(text)])
        self.assertEqual(self.fake.calls("update"), [["update", "--user", "-y", "rocks.shy.VacuumTube"]])
        screen = _fakes.screen(text)
        self.assertIn(" ✓  The Flathub apps are up to date", screen)
        self.assertIn(" ✓  The Steam library is up to date", screen)
        self.assertEqual(screen[-1], "")

    def test_apps_only_on_a_terminal_counts_only_the_apps(self):
        self.install("youtube", "netflix")
        status, text = self.run_on_terminal("update", "--apps-only")
        self.assertEqual(status, 0, text)
        self.assertEqual(self.steps(text), ["1 of 2 · Helium", "2 of 2 · Flathub apps"])
        cli._update_program.assert_not_called()

    def test_apps_only_leaves_nonsteamapps_and_the_steam_library_alone(self):
        self.install("youtube")
        with mock.patch("nonsteamapps.cli.steam_add") as add:
            self.assertEqual(self.run_cli("update", "--quiet", "--apps-only"), 0, self.errors)
        add.assert_not_called()
        cli._update_program.assert_not_called()
        self.assertEqual(self.fake.calls("update"), [["update", "--user", "--noninteractive", "-y", "rocks.shy.VacuumTube"]])


class SelfUpdateTests(CliTestCase):
    self_update = True

    def make_source(self, script):
        source = self.tmp / "source"
        source.mkdir()
        (source / "install.sh").write_text(script)
        selfupdate.remember(self.paths, {selfupdate.SOURCE_VARIABLE: str(source)})
        return source

    def test_update_copies_nonsteamapps_from_its_source_and_hands_over_to_the_new_version(self):
        self.install("localsend")
        marker = self.tmp / "copied"
        self.make_source(f'#!/bin/bash\necho "$NONSTEAMAPPS_COPY_ONLY $NONSTEAMAPPS_HOME" > "{marker}"\n')
        with mock.patch("nonsteamapps.launch.os.execv", side_effect=fake_exec), mock.patch.dict(os.environ):
            with self.assertRaises(Exec) as raised:
                self.run_cli("update", "--yes", "--no-restart-steam")
            handed_over = os.environ.get(selfupdate.UPDATED_FROM_VARIABLE)
        self.assertEqual(raised.exception.args[0], [str(self.paths.launcher), "update", "--yes", "--no-restart-steam"])
        self.assertEqual(handed_over, __version__)
        self.assertEqual(marker.read_text(), f"1 {self.paths.program}\n")
        self.assertEqual(self.fake.calls("update"), [])

    def test_the_progress_bar_is_off_the_terminal_when_the_new_version_takes_over(self):
        self.install("localsend")
        self.make_source("#!/bin/bash\n")
        terminal, seen = _fakes.Terminal(), []

        def hand_over(file, argv):
            seen.append(terminal.getvalue())
            raise Exec(argv)

        with mock.patch("nonsteamapps.launch.os.execv", side_effect=hand_over), mock.patch.dict(os.environ), self.assertRaises(Exec):
            self.run_on_terminal("update", "--yes", terminal=terminal)
        self.assertEqual(self.steps(seen[0]), ["1 of 4 · NonSteamApps"])
        self.assertTrue(seen[0].endswith("\r\033[2K"))
        self.assertEqual(_fakes.screen(seen[0])[-1], "")

    def test_the_new_version_says_what_it_replaced_and_updates_the_apps(self):
        self.install("localsend")
        with mock.patch.dict(os.environ, {selfupdate.UPDATED_FROM_VARIABLE: "2.0.0"}):
            self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
            self.assertNotIn(selfupdate.UPDATED_FROM_VARIABLE, os.environ)
        self.assertIn(f"Updated NonSteamApps from 2.0.0 to {__version__}", self.errors)
        self.assertIn("The Steam library is up to date", self.errors)

    def test_an_update_goes_on_past_what_fails_says_so_and_ends_with_status_1(self):
        self.install("youtube", "netflix")
        failing = mock.patch("nonsteamapps.helium.Runtime.latest", side_effect=BuildError("GitHub names no latest release of Helium"))
        for argv in (("update", "--yes"), ("update", "--quiet", "--apps-only")):
            before = len(self.fake.calls("update"))
            with self.subTest(argv), failing, mock.patch.dict(os.environ, {"FAKE_FLATPAK_FAIL": "update"}):
                self.assertEqual(self.run_cli(*argv), 1, self.errors)
            self.assertEqual(len(self.fake.calls("update")), before + 1)
            self.assertIn("warning: Helium was not updated, so the version installed stays: GitHub names no latest release of Helium\n", self.errors)
            self.assertIn("warning: The Flathub apps were not all updated: 'flatpak update", self.errors)
            self.assertNotIn("up to date", self.errors.replace("The Steam library is up to date", ""))
        self.assertEqual(self.run_cli("update", "--quiet", "--apps-only"), 0, self.errors)

    def test_an_app_uninstalled_behind_nonsteamapps_back_is_named_at_each_update(self):
        self.install("youtube", "localsend")
        self.flatpak.uninstall("rocks.shy.VacuumTube")
        self.assertEqual(self.run_cli("update", "--apps-only"), 0, self.errors)
        self.assertIn(f"warning: YouTube's program, VacuumTube, is no longer installed, so its shortcut opens nothing. To install it again, "
                      f"run: {self.paths.command} install youtube. To take it out of Steam, run: {self.paths.command} remove youtube\n", self.errors)
        self.assertEqual(self.fake.calls("update")[-1][-1], "org.localsend.localsend_app")
        with mock.patch("nonsteamapps.flatpak.subprocess.run", side_effect=OSError("no such file")):
            self.assertEqual(self.run_cli("update", "--apps-only"), 1, self.errors)
        self.assertNotIn("no longer installed", self.errors)

    def test_an_update_with_nothing_new_goes_on_with_the_apps_and_succeeds(self):
        self.install("localsend")
        with mock.patch("nonsteamapps.selfupdate.update", return_value=False), mock.patch("nonsteamapps.cli.os.execv") as start:
            self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        start.assert_not_called()
        self.assertIn(f"NonSteamApps {__version__} is up to date", self.errors)
        self.assertIn("The Steam library is up to date", self.errors)

    def test_when_nonsteamapps_cannot_be_copied_the_apps_are_still_updated(self):
        self.install("localsend")
        self.make_source("#!/bin/bash\necho 'error: run the installer as your normal user' >&2\nexit 1\n")
        self.assertEqual(self.run_cli("update", "--yes"), 1, self.errors)
        self.assertIn(f"NonSteamApps itself was not updated, so version {__version__} updates the apps: run the installer as your normal user", self.errors)
        self.assertIn("The Steam library is up to date", self.errors)



class SignInTests(CliTestCase):
    def sign_in(self, app_id, authorize, callback):
        runtime = self.tmp / "run"
        runtime.mkdir(exist_ok=True)
        variables = {
            "XDG_CURRENT_DESKTOP": "gamescope",
            "XDG_RUNTIME_DIR": str(runtime),
            "FAKE_FLATPAK_OPEN": authorize,
            "FAKE_FLATPAK_DONE": str(self.tmp / "signed-in"),
            "FAKE_HELIUM_OPEN": callback,
            "FAKE_HELIUM_LOG": str(self.tmp / "helium.log"),
            "FAKE_HELIUM_INPUT_LOG": str(self.tmp / "helium-input.log"),
            "GTK_IM_MODULE": "Steam",
        }
        started = []

        class Recorded(subprocess.Popen):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                started.append(self)

        with mock.patch.dict(os.environ, variables), mock.patch("nonsteamapps.launch._redirect"), mock.patch("subprocess.Popen", Recorded), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            status = launch.main([app_id, "--steam-account", str(ALPHA)], self.paths, self.flatpak)
        self.assertEqual([process.args for process in started if process.returncode is None], [], "started and never waited for")
        return status, output.getvalue(), runtime

    def test_in_game_mode_element_signs_in_in_helium_and_the_callback_returns_to_it(self):
        self.install("element", "helium")
        authorize = "https://account.example.org/authorize?redirect_uri=io.element.desktop%3A%2Fvector%2Fwebapp%2F&state=s"
        callback = "io.element.desktop:/vector/webapp/?no_universal_links=true#code=c&state=s"
        status, output, runtime = self.sign_in("element", authorize, callback)
        self.assertEqual(status, 0, output)
        app, relay = self.fake.calls("run")
        scripts = self.paths.program / "share" / "sandbox"
        for option in (f"--filesystem={scripts}:ro", f"--env=PATH={scripts}:/app/bin:/usr/bin", "--env=NONSTEAMAPPS_SCHEMES=io.element.desktop element",
                       f"--profile=steam-{ALPHA}"):
            self.assertIn(option, app)
        self.assertEqual(relay, [*app, callback])
        profile = self.paths.profile("element", ALPHA)
        [helium] = [json.loads(line) for line in (self.tmp / "helium.log").read_text().splitlines()]
        self.assertEqual((helium[0], helium[-1]), (f"--user-data-dir={profile}", authorize))
        self.assertIn("--ozone-platform=x11", helium)
        self.assertEqual((self.tmp / "helium-input.log").read_text(), "simple\n")
        preferences = json.loads((profile / "Default" / "Preferences").read_text())
        self.assertTrue(preferences["protocol_handler"]["allowed_origin_protocol_pairs"]["https://account.example.org"]["io.element.desktop"])
        self.assertIn("opening the sign-in page at account.example.org in Helium", output)
        self.assertIn("handing the sign-in back to Element Desktop", output)
        self.assertNotIn("code=c", output)
        self.assertEqual(list((runtime / "app" / "im.riot.Riot" / "nonsteamapps").iterdir()), [])
        self.assertEqual(self.run_cli("remove", "element", "--purge", "--yes"), 0, self.errors)
        self.assertFalse(profile.exists())

    def test_a_bitwarden_sso_callback_reaches_the_accounts_own_bitwarden(self):
        self.install("bitwarden", "helium")
        sso = "https://vault.bitwarden.com/#/sso?clientId=desktop&redirectUri=bitwarden%3A%2F%2Fsso-callback&state=s"
        status, output, _ = self.sign_in("bitwarden", sso, "bitwarden://sso-callback?code=c&state=s")
        self.assertEqual(status, 0, output)
        app, relay = self.fake.calls("run")
        folder = self.home / f".var/app/com.bitwarden.desktop/config/Bitwarden-steam-{ALPHA}"
        self.assertIn(f"--env=BITWARDEN_APPDATA_DIR={folder}", relay)
        self.assertEqual(relay, [*app, "bitwarden://sso-callback?code=c&state=s"])
        self.assertIn("opening the sign-in page at vault.bitwarden.com in Helium", output)

    def test_a_link_whose_helium_cannot_start_leaves_the_app_running(self):
        self.install("element", "helium")

        def remove_helium(*args):
            (self.paths.helium / "current" / "helium-wrapper").unlink()
            (self.tmp / "signed-in").touch()

        with mock.patch("nonsteamapps.browser.prepare", side_effect=remove_helium):
            status, output, _ = self.sign_in("element", "https://example.org/", "")
        self.assertEqual(status, 0, output + self.errors)
        self.assertIn("opening example.org in Helium\n  could not start Helium: ", output)

    def psn(self, *installed):
        """Sign chiaki-ng in to PSN in Game Mode, with the apps ``installed``; return the status, the output, Helium's arguments, the
        DevTools commands it was sent and what went on the clipboard."""
        self.install(*installed)
        copied = []
        done = self.tmp / "signed-in"

        class Clipboard:
            def __init__(self, text, name=None):
                copied.append(text)
                self.reader, self.writer = os.pipe()
                done.touch()

            def fileno(self):
                return self.reader

            def handle(self):
                return True

            def close(self):
                os.close(self.reader)
                os.close(self.writer)
                copied.append("let go")

        logs = {name: self.tmp / f"{name}.log" for name in ("argv", "commands")}
        for path in (done, *logs.values()):
            path.unlink(missing_ok=True)
        variables = {"FAKE_DEVTOOLS_SIGNED_IN": f"{apps.PSN_SIGN_IN_ENDS}?code=v3.secret&cid=1", "FAKE_DEVTOOLS_ARGV_LOG": str(logs["argv"]),
                     "FAKE_DEVTOOLS_LOG": str(logs["commands"])}
        with mock.patch("nonsteamapps.x11.Selection", Clipboard), mock.patch.dict(os.environ, variables):
            status, output, _ = self.sign_in("chiaki", PSN_LOGIN, "")
        [arguments] = [json.loads(line) for line in logs["argv"].read_text().splitlines()]
        commands = [json.loads(line)["method"] for line in logs["commands"].read_text().splitlines()]
        return status, output, arguments, commands, copied

    def test_in_game_mode_chiaki_signs_in_to_psn_in_heliums_own_profile_and_the_address_waits_on_the_clipboard(self):
        status, output, arguments, commands, copied = self.psn("chiaki", "helium")
        self.assertEqual(status, 0, output)
        [app] = self.fake.calls("run")
        self.assertIn("--no-session-bus", app)
        self.assertIn("--env=QTWEBENGINE_DISABLE_SANDBOX=1", app)
        self.assertIn(f"--env=PATH={self.paths.program / 'share' / 'sandbox'}:/app/bin:/usr/bin", app)
        profile = self.paths.profile("helium", ALPHA)
        self.assertEqual(arguments[:2], ["--remote-debugging-pipe", f"--user-data-dir={profile}"])
        self.assertIn("--class=nonsteamapps-chiaki", arguments)
        self.assertEqual(arguments[-1], PSN_LOGIN)
        self.assertEqual(commands, ["Target.setDiscoverTargets", "Browser.close"])
        self.assertEqual(copied, [f"{apps.PSN_SIGN_IN_ENDS}?code=v3.secret&cid=1", "let go"])
        self.assertTrue((profile / "Default" / "Preferences").is_file())
        self.assertIn("opening the sign-in page at auth.api.sonyentertainmentnetwork.com in Helium", output)
        self.assertIn("the sign-in has ended: its address is on the clipboard for chiaki-ng to paste", output)
        self.assertNotIn("v3.secret", output)

    def test_without_the_helium_app_or_while_it_is_open_psns_sign_in_uses_chiakis_own_profile(self):
        status, output, arguments, _, copied = self.psn("chiaki", "protondb")
        self.assertEqual(status, 0, output)
        self.assertEqual(arguments[1], f"--user-data-dir={self.paths.profile('chiaki', ALPHA)}")
        self.assertEqual(len(copied), 2)
        with mock.patch("nonsteamapps.browser.in_use", return_value=True):
            status, output, arguments, _, _ = self.psn("helium")
        self.assertEqual(arguments[1], f"--user-data-dir={self.paths.profile('chiaki', ALPHA)}")

    def test_outside_game_mode_or_without_helium_element_starts_as_before(self):
        self.install("element", "chiaki")
        for app_id in ("element", "chiaki"):
            argv, _ = self.launch(app_id, "--steam-account", str(ALPHA))
            self.assertFalse(any("NONSTEAMAPPS" in argument for argument in argv))
            self.assertFalse({"--no-session-bus", "--env=QTWEBENGINE_DISABLE_SANDBOX=1"} & set(argv))
            with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "gamescope"}):
                argv, _ = self.launch(app_id, "--steam-account", str(ALPHA))
            self.assertFalse(any("NONSTEAMAPPS" in argument for argument in argv))
            self.assertFalse({"--no-session-bus", "--env=QTWEBENGINE_DISABLE_SANDBOX=1"} & set(argv))


class BuiltLastTests(CliTestCase):
    """What takes an hour to build comes after everything else is in Steam."""

    def test_the_other_apps_are_in_steam_before_the_build_starts(self):
        there = []
        real = nx2.Builder.build

        def build(builder, commit):
            there.append(sorted(self.entries(ALPHA)))
            return real(builder, commit)

        with mock.patch.object(nx2.Builder, "build", build):
            status, text = self.run_on_terminal("install", "youtube", "localsend", "edennx2", "--yes")
        self.assertEqual((status, there), (0, [["LocalSend", "YouTube"]]), text)
        self.assertEqual(sorted(self.entries(ALPHA)), ["Eden-NX2", "LocalSend", "YouTube"])
        said = " ".join(" ".join(_fakes.screen(text)).split())
        self.assertIn("YouTube and LocalSend are ready in Steam; Eden-NX2 is built last, which can take an hour", said)
        self.assertIn(f"To build it later instead, press Ctrl+C, then run: {self.paths.command} install edennx2 --yes", said)
        self.assertEqual(self.steps(text)[-2:], ["6 of 7 · Eden-NX2", "7 of 7 · Steam library"])

    def test_a_build_that_fails_leaves_the_others_in_steam(self):
        with mock.patch.dict(os.environ, {"FAKE_FLATPAK_BUILD_FAIL": "cmake --build"}):
            self.assertEqual(self.run_cli("install", "youtube", "edennx2", "--yes"), 1, self.errors)
        self.assertEqual(sorted(self.entries(ALPHA)), ["YouTube"])
        self.assertIn("==> Installed, with something left to do\n", self.errors)
        self.assertIn(f"Eden-NX2 was left out. To try again, run: {self.paths.command} install edennx2 --yes\n", self.errors)

    def test_stopping_the_build_says_how_to_go_on_with_it_and_with_what_was_left_out(self):
        with mock.patch.object(nx2.Builder, "build", side_effect=KeyboardInterrupt):
            self.assertEqual(self.run_cli("install", "youtube", "edennx2", "--yes"), 130, self.errors)
            self.assertEqual(sorted(self.entries(ALPHA)), ["YouTube"])
            self.assertTrue(self.errors.endswith(f"==> Stopped. To go on, run: {self.paths.command} install edennx2 --yes\n"), self.errors)
            with mock.patch("nonsteamapps.builds.net.fetch_text", side_effect=OSError("offline")):
                self.assertEqual(self.run_cli("install", "youtube", "kytyps5", "edennx2", "--yes"), 130, self.errors)
        self.assertTrue(self.errors.endswith(f"To go on, run: {self.paths.command} install kytyps5 edennx2 --yes\n"), self.errors)

    def test_stopping_the_build_names_the_apps_that_are_not_in_steam_yet(self):
        with mock.patch.multiple("nonsteamapps.steamclient", may_close=lambda when: False, running=lambda: True), \
                mock.patch.object(nx2.Builder, "build", side_effect=KeyboardInterrupt):
            self.assertEqual(self.run_cli("install", "youtube", "edennx2", "--yes"), 130, self.errors)
        self.assertEqual(self.errors.count(f"run: {self.paths.command} install youtube edennx2 --yes\n"), 2, self.errors)

    def test_the_build_goes_on_where_every_other_app_was_left_out(self):
        with mock.patch("nonsteamapps.builds.net.fetch_text", side_effect=OSError("offline")):
            self.assertEqual(self.run_cli("install", "kytyps5", "edennx2", "--yes"), 1, self.errors)
        self.assertEqual(sorted(self.entries(ALPHA)), ["Eden-NX2"])
        self.assertIn("==> Eden-NX2 is built last, which can take an hour\n", self.errors)

    def test_nothing_is_split_where_the_build_is_all_there_is_or_is_there_already(self):
        self.install("edennx2")
        self.assertNotIn("is built last", self.errors)
        self.install("youtube", "edennx2")
        self.assertNotIn("is built last", self.errors)

    def test_steam_that_may_not_close_leaves_one_thing_to_do(self):
        with mock.patch("nonsteamapps.steamclient.may_close", return_value=False), mock.patch("nonsteamapps.steamclient.running", return_value=True):
            self.assertEqual(self.run_cli("install", "youtube", "edennx2", "--yes"), 1, self.errors)
        self.assertEqual(self.errors.count("Steam was left running"), 1)
        self.assertIn(nx2.APP_ID, self.fake.apps())

    def test_a_library_that_cannot_be_changed_is_told_of_once(self):
        with mock.patch("nonsteamapps.cli.steam.select_accounts", return_value=[]):
            self.assertEqual(self.run_cli("install", "youtube", "edennx2", "--yes"), 1, self.errors)
        self.assertEqual(self.errors.count("No Steam account was found"), 1)


class SteamStepTests(CliTestCase):
    """What goes wrong in the Steam library is told at the end, and stops nothing else."""

    def damage(self):
        path = steam.shortcuts_path(self.root, ALPHA)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x00shortcuts\x00\x000")
        return f"{path} is not a valid shortcuts file: unterminated string at offset 12. To see what is wrong, run: {self.paths.command} doctor\n"

    def test_a_list_that_cannot_be_read_leaves_the_apps_and_the_summary(self):
        why = self.damage()
        self.assertEqual(self.run_cli("install", "youtube", "edennx2", "--yes"), 1, self.errors)
        self.assertIn(nx2.APP_ID, self.fake.apps())
        self.assertIn("==> Installed, with something left to do\n    Apps:      YouTube and Eden-NX2\n", self.errors)
        self.assertTrue(self.errors.endswith(f"warning: The apps could not be fully added to Steam: {why}"), self.errors)
        self.assertEqual(self.errors.count(why), 1)

    def test_a_disk_that_is_full_by_then_is_named(self):
        with mock.patch("nonsteamapps.steam.ShortcutsFile.save", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            self.assertEqual(self.run_cli("install", "youtube", "--no-auto-update"), 1, self.errors)
        self.assertTrue(self.errors.endswith("warning: The apps could not be fully added to Steam: the disk is full. "
                                             f"To see what is wrong, run: {self.paths.command} doctor\n"), self.errors)

    def test_an_update_says_so_too(self):
        self.install("youtube")
        why = self.damage()
        self.assertEqual(self.run_cli("update", "--yes"), 1, self.errors)
        self.assertTrue(self.errors.endswith(f"warning: The Steam library was not fully updated: {why}"), self.errors)

    def test_an_account_that_is_not_there_is_told_of_before_the_downloads(self):
        self.assertEqual(self.run_cli("install", "youtube", "--steam-user", "999"), 1)
        self.assertIn("Steam account 999 has no userdata directory in ", self.errors)
        self.assertEqual(self.fake.apps(), {})
        self.assertEqual(self.run_cli("install", "youtube", "--steam-user", "999", "--no-steam", "--no-auto-update"), 0, self.errors)


class StoppedTests(CliTestCase):
    """Ctrl+C in the midst of an install or an update."""

    def test_an_app_that_flatpak_had_installed_already_stays_nonsteamapps_own(self):
        real = cli.Flatpak.install

        def install(flatpak, ref):
            real(flatpak, ref)
            if "discord" in ref:
                raise KeyboardInterrupt

        with mock.patch.object(cli.Flatpak, "install", install):
            self.assertEqual(self.run_cli("install", "youtube", "discord", "--no-auto-update", "--yes"), 130)
        self.assertTrue(self.errors.endswith(f"==> Stopped. To go on, run: {self.paths.command} install youtube discord --no-auto-update --yes\n"), self.errors)
        record = config.Record.load(self.paths.record)
        self.assertEqual((list(record.apps), record.owns_flatpak("discord")), (["youtube"], True))
        self.install("youtube", "discord")
        self.assertIn("Discord 1.0.0 is installed; NonSteamApps installed it from Flathub", self.errors)

    def test_an_app_that_never_arrived_is_not_recorded(self):
        with mock.patch.object(cli.Flatpak, "install", side_effect=KeyboardInterrupt), mock.patch.object(cli.Flatpak, "present", return_value=False):
            self.assertEqual(self.run_cli("install", "youtube", "--yes"), 130)
        self.assertFalse(config.Record.load(self.paths.record).owns_flatpak("youtube"))
        self.assertTrue((self.home / ".local/bin/nonsteamapps").is_symlink())

    def test_an_update_that_was_stopped(self):
        self.install("youtube")
        with mock.patch.object(cli.Flatpak, "update", side_effect=KeyboardInterrupt):
            self.assertEqual(self.run_cli("update", "--yes"), 130)
        self.assertTrue(self.errors.endswith(f"==> Stopped. To go on, run: {self.paths.command} update --yes\n"), self.errors)


class EntryTests(unittest.TestCase):
    def test_ctrl_c_before_the_command_has_begun_ends_it_without_a_traceback(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copy(_paths.LIB / "nonsteamapps-cli", folder)
        (folder / "nonsteamapps").mkdir()
        (folder / "nonsteamapps" / "cli.py").write_text("raise KeyboardInterrupt\n")
        command = [sys.executable, "-I", "-S", str(folder / "nonsteamapps-cli"), "update"]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual((result.returncode, result.stderr), (130, ""))


class UpdateRecordTests(CliTestCase):
    """Doctor says when the apps were last updated, and what failed."""

    def rows(self):
        self.assertEqual(self.run_cli("doctor"), 0, self.errors)
        return next(line for line in self.output.splitlines() if line.startswith("  Updates "))

    def test_when_the_last_update_was_and_what_it_could_not_do(self):
        self.install("youtube", "netflix")
        self.assertIn("by hand only; none noted yet", self.rows())
        timer = self.paths.systemd / "nonsteamapps-update.timer"
        link = self.paths.systemd / "timers.target.wants" / timer.name
        link.parent.mkdir(parents=True)
        link.symlink_to(timer)
        self.assertIn("by hand only; none noted yet", self.rows())
        self.assertEqual(self.run_cli("install", "youtube", "--yes"), 0, self.errors)
        self.assertIn(f"    Updates:   every week by themselves. To update at once, run: {self.paths.command} update\n", self.errors)
        self.assertIn("every week; none noted yet", self.rows())
        timer.unlink()
        self.assertEqual(self.run_cli("update", "--quiet", "--apps-only"), 0, self.errors)
        self.assertRegex(self.rows(), r"; last on \w+ \d+ \w+ at \d\d:\d\d, all up to date$")
        with mock.patch("nonsteamapps.helium.Runtime.update", side_effect=cli.BuildError("offline")):
            self.assertEqual(self.run_cli("update", "--yes"), 1)
        self.assertRegex(self.rows(), r"; last on \w+ \d+ \w+ at \d\d:\d\d, but not all: Helium was not updated: offline$")

    def test_three_weeks_without_a_whole_update_is_a_problem(self):
        self.install("youtube")
        old = int(time.time()) - 30 * 24 * 60 * 60
        (self.paths.state / "updates.json").write_text(json.dumps({"tried": int(time.time()), "since": old, "failed": ["Helium was not updated: offline"]}))
        self.assertEqual(self.run_cli("doctor"), 0)
        self.assertRegex(self.output, r" 1\. The apps have not all been updated since [^:]+:\d\d: Helium was not updated: offline\n    To update now, run: ")
        with mock.patch("nonsteamapps.helium.Runtime.update", side_effect=cli.BuildError("offline")):
            self.assertEqual(self.run_cli("update", "--quiet", "--apps-only"), 0)
        self.assertRegex(self.rows(), r", all up to date$")
        self.assertNotIn("not all been updated", self.output)
        for damaged in ("{", "[]", '{"tried": "x", "failed": 3}', '{"tried": -1}'):
            (self.paths.state / "updates.json").write_text(damaged)
            self.assertIn("none noted yet", self.rows())

    def test_what_changed_is_named_with_its_versions(self):
        self.install("youtube", "vlc")
        real = cli.Flatpak.update

        def update(flatpak, app_ids, quiet=False):
            real(flatpak, app_ids, quiet=quiet)
            state = json.loads(self.fake.state.read_text())
            state["apps"]["rocks.shy.VacuumTube"]["version"] = "1.1.0"
            self.fake.state.write_text(json.dumps(state))

        with mock.patch.object(cli.Flatpak, "update", update):
            self.assertEqual(self.run_cli("update", "--yes"), 0, self.errors)
        self.assertIn("Updated VacuumTube from 1.0.0 to 1.1.0\n", self.errors)
        self.assertNotIn("Updated VLC", self.errors)


class NameTests(CliTestCase):
    """What the command takes for an app's name, and what it says without one."""

    def test_an_apps_name_in_the_library_does_as_well_as_its_id(self):
        for name, app_id in (("Disney+", "disneyplus"), ("prime video", "primevideo"), ("ProtonUp-Qt", "protonup"), ("Eden-NX2", "edennx2"), ("YOUTUBE", "youtube")):
            self.assertEqual([app.id for app in cli._choose([name])], [app_id])

    def test_no_two_apps_share_a_name(self):
        names = [apps._plain(app.name) for app in apps.APPS]
        self.assertEqual(len(set(names)), len(names))
        for app in apps.APPS:
            self.assertEqual(apps.by_id(app.name), app)

    def test_a_typo_gets_the_nearest_id(self):
        self.assertEqual(self.run_cli("install", "youtub"), 1)
        self.assertIn(f"error: unknown app 'youtub'; did you mean youtube? To see every app, run: {self.paths.command} list\n", self.errors)
        self.assertEqual(self.run_cli("install", "qqqq"), 1)
        self.assertIn(f"error: unknown app 'qqqq'. To see every app, run: {self.paths.command} list\n", self.errors)

    def test_the_command_alone_says_what_it_can_do(self):
        self.install("youtube")
        self.assertEqual(self.run_cli(), 0)
        self.assertIn(", with 1 app in use on this Steam Machine\n", self.output)
        for command in ("update", "install", "remove", "list", "doctor", "uninstall"):
            self.assertRegex(self.output, rf"\n  nonsteamapps {command} +[a-z]")

    def test_list_marks_an_app_whose_program_is_gone(self):
        self.install("youtube", "vlc")
        with mock.patch.object(cli.Flatpak, "present", side_effect=lambda app_id, home: "VLC" in app_id):
            self.assertEqual(self.run_cli("list"), 0)
        used, available = self.output.split("Available, each with: ")
        self.assertIn(f". To install it again, run: {self.paths.command} install youtube\n", used)
        self.assertEqual(used.count("run: "), 1)
        self.assertNotIn("\n  vlc ", available)


class TextTests(unittest.TestCase):
    """What every message keeps to."""

    def test_no_message_speaks_of_running_the_installer_again(self):
        for path in (_paths.LIB / "nonsteamapps").glob("*.py"):
            self.assertNotIn("the installer again", path.read_text(), path.name)
