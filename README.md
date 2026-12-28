# NonSteamApps

Living-room apps for SteamOS: on a Steam Machine, a Steam Deck or a Steam Frame, in Game Mode and Desktop Mode. NonSteamApps adds them to the Steam library with artwork in the style of Steam's own, sets each one up for a TV and a controller, gives each Steam account its own sign-ins, and keeps them up to date. [One command installs them](#install).

| In Steam | App | Comes from | What it is |
| --- | --- | --- | --- |
| **YouTube** | [VacuumTube](https://github.com/shy1132/VacuumTube) | `rocks.shy.VacuumTube` | YouTube's TV interface, with ad blocking, SponsorBlock and casting from your phone |
| **Element** | [Element Desktop](https://element.io) | `im.riot.Riot` | Matrix chat |
| **Signal** | [Signal Desktop](https://signal.org/download/) | `org.signal.Signal` | Private messages and calls, linked to Signal on your phone; Flathub's package is an unofficial one |
| **Discord** | [Discord](https://discord.com/download) | `com.discordapp.Discord` | Chat, voice and video with your friends and servers |
| **Bitwarden** | [Bitwarden](https://bitwarden.com/download/) | `com.bitwarden.desktop` | Your password vault |
| **Jellyfin** | [Jellyfin Desktop](https://github.com/jellyfin/jellyfin-desktop) | `org.jellyfin.JellyfinDesktop` | Your Jellyfin server, in its TV layout |
| **VLC** | [VLC media player](https://www.videolan.org/vlc/) | `org.videolan.VLC` | Your own videos and music, from the device, a drive, a disc or your network |
| **LocalSend** | [LocalSend](https://localsend.org) | `org.localsend.localsend_app` | Files to and from nearby phones and computers, with no account or internet needed |
| **Prism Launcher** | [Prism Launcher](https://prismlauncher.org) | `org.prismlauncher.PrismLauncher` | Minecraft: Java Edition, with instances, mods and modpacks |
| **Eden** | [Eden](https://git.eden-emu.dev/eden-emu/eden) | `dev.eden_emu.eden` | Nintendo Switch games you own |
| **Eden-NX2** | [Eden-NX2](https://git.eden-emu.dev/Takoroka/eden-nx2) | Built on your device from its official source | Switch 2 games you own; early work, few start yet |
| **Lichii** | [Lichii](https://github.com/zortos293/Lichii) | Its GitHub releases, checked against GitHub's SHA-256 | Switch and Switch 2 games you own; early work |
| **KytyPS5** | [KytyPS5](https://github.com/KytyPS5/KytyPS5) | Its GitHub releases, checked against GitHub's SHA-256 | PlayStation 5 games you own; early work, many do not run yet |
| **Recompia** (optional) | [Recompia](https://github.com/Dittobyte/Recompia) | Its GitHub release, checked against GitHub's SHA-256 | A native port of one Switch 2 game, made on your device from your own dump of it |
| **Longshot** (optional) | [Longshot](https://git.magicbean.dev/MagicBeanDev/Longshot) | Its project's signed launcher | A native port of one Switch 2 game, made on your device from your own dump of it |
| **chiaki-ng** | [chiaki-ng](https://github.com/chiaki-ng/chiaki-ng) | `io.github.streetpea.Chiaki4deck` | Remote Play from your own PS5 or PS4, at home or away |
| **ProtonUp-Qt** | [ProtonUp-Qt](https://github.com/DavidoTek/ProtonUp-Qt) | `net.davidotek.pupgui2` | GE-Proton and other compatibility tools for your Steam games |
| **Protontricks** | [Protontricks](https://github.com/Matoking/protontricks) | `com.github.Matoking.protontricks` | Windows components and fonts for the games Steam runs with Proton |
| **Winetricks** | [Winetricks](https://github.com/Winetricks/winetricks) | `org.winehq.Wine`, Flathub's Wine | The same, for programs you run with Flathub's Wine |
| **Bottles** | [Bottles](https://usebottles.com) | `com.usebottles.bottles` | Windows programs and games, each in a bottle of its own |
| **Files** | [Dolphin](https://apps.kde.org/dolphin/) | Part of SteamOS | SteamOS's own file manager, for your files, SD card and USB drives |
| **Helium** | [Helium](https://helium.computer) | Signed Helium release | A private web browser with uBlock Origin built in |

A name such as `rocks.shy.VacuumTube` is the app's on Flathub. In Helium, full screen and with no browser interface, there are also:

- **Streaming:** **Prime Video**, **HBO Max**, **Netflix** and **Disney+**.
- **For your games:** **ProtonDB** says how well they run with Proton, **SteamDB** shows Steam's prices, players and updates, **Nexus Mods** has mods, **IsThereAnyDeal** and **GG.deals** compare prices, **OpenCritic** gathers reviews, and **Steam Ladder** ranks Steam profiles.
- **Proton:** **Proton Mail** and **Proton Calendar**, end-to-end encrypted, with one sign-in for both.

A Steam Deck is not offered Eden-NX2, and a Steam Frame leaves out Discord, Eden-NX2, KytyPS5, Recompia, Longshot, Winetricks and Bottles (see [the devices](docs/devices.md)). The optional apps are installed only where you choose them.

## Features

- **No root, nothing lost on updates.** Apps install into your user Flatpak installation, which SteamOS updates leave alone. An app you already installed, for example through Discover, is used as it is and never uninstalled. Only opening LocalSend's port, where SteamOS's firewall is on, and adding Bitwarden's polkit action need your password, and NonSteamApps asks first.
- **Every Steam account.** Each one gets the shortcuts, a collection such as **NonSteamApps (Steam Machine)**, and sign-ins of its own (see [Your data, and each Steam account's](docs/data-and-privacy.md)).
- **Each app's own icon.** NonSteamApps draws the library's artwork on your device around the icon each app ships (see [Artwork](docs/artwork.md)).
- **Native, never Proton.** Every app is a native Linux app, which Proton or the Steam Linux Runtime would keep from starting, so every install and update removes a compatibility tool forced on one.
- **Controller layouts.** Every app gets a layout made for it or for apps of its kind, and in most, holding **Menu** quits (see [The apps](docs/apps.md)).
- **Websites like a console's apps.** Helium's apps open without first-run pages or prompts, dark and scaled for the TV; the arrow keys move between links and buttons, and ads and trackers are blocked (see [Helium apps](docs/helium.md)).
- **Out of friends' sight.** Steam shows friends the name of a non-Steam game while it runs, and its **Mark as Private** does not work for one. So your account is Invisible while an app Steam started runs, and your status comes back when the last one closes. Chat still works (`INVISIBLE_WHILE_RUNNING`).
- **Closed before sleep.** Game Mode sleeps with its apps open, and a video plays on when the device wakes. So NonSteamApps closes the apps first, except those where closing could lose work. On a Steam Deck or a Steam Frame, they stay open (`CLOSE_BEFORE_SLEEP`).
- **Paused when the TV switches away** or turns off, as far as the TV says so over HDMI-CEC (`PAUSE_WHEN_TV_SWITCHES`).
- **The TV remote's keys are never held down.** NonSteamApps types the remote's buttons on a keyboard of its own, each key pressed and let go at once, so that Steam's navigation sound should not go on without end after the remote has woken the screen (`REMOTE_KEYBOARD`).
- **Sign-ins in Game Mode.** Steam's own browser cannot hand a sign-in back to an app. So Element's, Bitwarden's and chiaki-ng's open in Helium, in front of the app, and return to it, chiaki-ng's through the clipboard.
- **Bitwarden in the browser.** While Bitwarden is installed, the Helium browser has its extension, linked to the desktop app.
- **Konsole on the taskbar** in Desktop Mode, pinned once: taken off, it stays off, and uninstalling NonSteamApps takes it off only if NonSteamApps put it there.
- **Updates.** A weekly timer updates Helium and the apps NonSteamApps installed from Flathub; `nonsteamapps update` also updates NonSteamApps itself, KytyPS5, Lichii and Eden-NX2. Recompia's and Longshot's own launchers update them.

The names in brackets are [settings](#configuration).

## Guides

| Page | What it holds |
| --- | --- |
| [The apps](docs/apps.md) | Each app's set-up, controls and first start |
| [Helium apps](docs/helium.md) | The browser, its streaming apps and game sites, privacy and ad blocking |
| [Steam Machine, Steam Deck and Steam Frame](docs/devices.md) | What differs on each device, and how to install on a Steam Frame |
| [Your data, and each Steam account's](docs/data-and-privacy.md) | Where each account's sign-ins are kept, and how to protect them |
| [Troubleshooting](docs/troubleshooting.md) | What to do when something does not work |
| [Artwork](docs/artwork.md) | How the library's artwork is drawn |
| [How it works](docs/how-it-works.md) | What an install, a start and an update do |
| [Development](docs/development.md) | The source's parts, the tests and the test containers |
| [Decision record](docs/decisions/0001-multi-app-steam-integration.md) | Why NonSteamApps is made as it is, with its sources |

## Requirements

- SteamOS 3.9, Valve's Stable release, or 3.10, in Beta; 3.9 stops being supported once 3.10 reaches Stable. On a Steam Frame, SteamOS 0.5 or newer, though nobody has tried NonSteamApps on one yet (see [Steam Frame](docs/devices.md#steam-frame)). Another Linux system with Steam, Flatpak and the programs below may work, but is not tested
- Python 3.14 or newer, `flatpak`, `gpg` to check Helium's signature, and `curl` and `tar` to download the installer; all are included with SteamOS
- An internet connection. The first install of each app also downloads its Flatpak runtime or Helium, which takes a while.
- For Eden-NX2, which is built on the device: about 2 GB free, and 4 GB more the first time, for Flathub's KDE SDK (a 1.2 GB download). A build took 19 minutes on four processor cores in testing, and takes longer on fewer.

## Install

In Desktop Mode (**Steam → Power → Switch to Desktop**), open Konsole from the applications menu and run the command below. On a Steam Frame, read [Steam Frame](docs/devices.md#steam-frame) first.

```bash
curl -fsSL https://raw.githubusercontent.com/Jadocee/non-steam-apps/main/install.sh | bash
```

The installer asks about the apps in turn, those of a kind together: 17 questions on a Steam Machine, 16 on a Steam Deck, 14 on a Steam Frame. **Enter** answers yes, but no for the optional apps, Recompia and Longshot, which `--yes` leaves out too unless you name them: `nonsteamapps install recompia longshot`. An app already installed stays installed whatever the answer: yes sets it up afresh, and no leaves it as it is. Eden-NX2 has a question to itself, as it is built on the device, which can take an hour. To install some apps without the questions, name them, by ID or by the name in the library:

```bash
curl -fsSL https://raw.githubusercontent.com/Jadocee/non-steam-apps/main/install.sh | bash -s -- youtube jellyfin
```

Everything else it has to know, the installer asks next, before it downloads an app: whether to accept Widevine's terms, where you chose a streaming app, to which **Enter** answers no; your password, for LocalSend's port and Bitwarden's unlocking; and whether Steam may close at the end, as it must while its library changes. It then runs to its end by itself, starts Steam again and says where the apps are, which is **Library → Non-Steam** and a collection of their own, and what each needs first. Meanwhile it asks KDE to keep a Steam Deck on battery awake. Eden-NX2 is built last, once the other apps are in Steam. If you stop the installer with Ctrl+C once the apps are chosen, it names the command that goes on from there.

From a clone, run `./install.sh [APP...]`. In Game Mode the installer copies NonSteamApps, then stops before it installs an app or changes Steam's library, as it cannot close Steam there, and names the command to run in Desktop Mode.

| Option | Effect |
| --- | --- |
| `--steam-user all\|auto\|ID` | Steam accounts that get shortcuts: all (default), the most recent sign-in, or one account |
| `--no-steam` | Leave the Steam library alone |
| `--no-restart-steam` | Leave Steam closed afterwards; on a Steam Frame, and over SSH in Game Mode, it starts again all the same |
| `--no-auto-update` | Do not install the weekly update timer |
| `--helium-archive FILE` | Install Helium from a downloaded release archive, with its `.asc` signature beside it |
| `--kytyps5-archive FILE` | Install KytyPS5 from a downloaded Linux build, named as its releases name them; it is checked against GitHub unless `--skip-verify` is given |
| `--lichii-archive FILE` | Install Lichii from a downloaded `lichii-linux-x86_64-pgo.AppImage`, or `lichii-linux-aarch64.AppImage` on a Steam Frame, found among its recent releases by its SHA-256; with `--skip-verify`, it is installed unchecked |
| `--recompia-archive FILE` | Install Recompia from a downloaded `Recompia-VERSION-linux-x86_64.tar.gz`; it is checked against GitHub unless `--skip-verify` is given |
| `--longshot-archive FILE` | Install Longshot from a downloaded `LongshotLauncher-VERSION-linux-x64.AppImage`, with its release's `SHA256SUMS` and `SHA256SUMS.sig` beside it |
| `--eden-nx2-commit COMMIT` | Build Eden-NX2 from this commit of its source, all 40 characters of it, rather than the newest on its branch |
| `--skip-verify` | Install Helium or Longshot without checking its signature, or KytyPS5, Lichii or Recompia without checking them against GitHub (not recommended) |
| `-y`, `--yes` / `-q`, `--quiet` | Answer yes to questions / print only warnings and errors |

### Install again, or update

Run the installer again and it first asks whether to update the apps you have and keep how they are set up, as `nonsteamapps update` does. Answer no, or name apps, to add some or to set them up afresh:

| | Installing (`nonsteamapps install youtube`) | Updating (`nonsteamapps update`) |
| --- | --- | --- |
| Apps | Those you say yes to, or the ones you name; an app you removed can come back, and one you say no to stays as it is | Only the apps you have |
| NonSteamApps itself | The installer's version | The latest, from where you installed it: GitHub, or your clone |
| Steam shortcuts | Name, launch options and icon set back to NonSteamApps' | Kept as you changed them; only shortcuts already there are refreshed |
| Artwork | NonSteamApps', drawn again around each app's own icon | NonSteamApps' own is renewed, and drawn again once an app's icon changes; artwork you chose stays |
| Controller layouts | NonSteamApps' layout, over one you picked | Yours stays; NonSteamApps' is given where none is set |
| Resolution on a TV | The TV's own, where you chose none in Steam (see [On a TV](#on-a-tv-use-its-full-resolution)) | The same |
| Each app's TV settings | Put back, for example VacuumTube's hidden tabs, Prism Launcher's dark theme and Files' profile | Kept as you changed them |
| Steam Play tool, Steam overlay | A forced tool is removed; the overlay is turned off | The same |
| Collection | The apps join it | Left as it is |
| Helium in Desktop Mode | Its menu entry is written again and pinned to the taskbar | Its menu entry, if still there, is written again; the taskbar is left as it is |
| Konsole in Desktop Mode | Pinned to the taskbar the first time; after that, left as you set it | The same |
| The `nonsteamapps` command | Linked in `~/.local/bin`, which `~/.bashrc` puts on `PATH`, the first time; after that, left as you set it | The same |
| Sign-ins, app data and `nonsteamapps.conf` | Kept | Kept |

Steam is closed only while its library changes; `update` leaves it running when no shortcut needs to change. `update` names each app that got a new version, and what it could not update.

The installer puts the `nonsteamapps` command on your `PATH`: it links `~/.local/bin/nonsteamapps` to it and, as SteamOS leaves that folder off `PATH`, adds a short block, marked as NonSteamApps', to `~/.bashrc` that puts it there. In a Konsole window opened afterwards, `nonsteamapps` runs by its name; until then, run it as `~/.local/share/nonsteamapps/bin/nonsteamapps`. A link or block you take away stays away, and one that is not NonSteamApps' is left alone.

## Uninstall

In Konsole, run:

```bash
curl -fsSL https://raw.githubusercontent.com/Jadocee/non-steam-apps/main/uninstall.sh | bash
```

or `nonsteamapps uninstall`, or `./uninstall.sh` from a clone. It asks first whether to remove all of NonSteamApps: its Steam shortcuts and collection, the apps it installed, Helium, its other downloads, its update timer and its command. Answer no to choose the apps to remove instead: it asks about each app you have, and about the apps of a kind together first, then one by one; Enter keeps an app each time. Either way, it then asks whether to delete their sign-ins and data for every Steam account too; Enter keeps them, so that an app installed again finds them.

To remove only some apps, `nonsteamapps remove` asks the same questions, and `nonsteamapps remove youtube vlc` removes those named. An app installed another way, for example through Discover, stays installed; only its Steam shortcut goes. NonSteamApps keeps a record of the Flatpaks it installed itself, which `--keep-app` leaves as it is, so an app it installed and you kept is still uninstalled when you later remove it with NonSteamApps. Each install says which kind an app is, and `nonsteamapps list` and `nonsteamapps doctor APP` say it as `installed by NonSteamApps` or `installed another way`.

| Option | Effect |
| --- | --- |
| `--purge` | Delete the sign-ins and data too, without asking; with `uninstall`, your settings as well |
| `--keep-apps` (`uninstall`), `--keep-app` (`remove`) | Remove only the Steam shortcuts and keep the apps installed. `uninstall` still deletes Helium, KytyPS5, Lichii, Recompia and Longshot, which are in NonSteamApps' own folder, but not their data |
| `--no-restart-steam` | Leave Steam closed afterwards; on a Steam Frame, and over SSH in Game Mode, it starts again all the same |
| `-y`, `--yes` | Answer yes to every question: `uninstall --yes` removes everything, keeping sign-ins unless `--purge` is given; `remove --yes` needs the apps named |

## On a TV: use its full resolution

In Game Mode, Steam runs a game at no more than its **Maximum Game Resolution**, by default 1080p on a Steam Machine, which a 4K TV shows enlarged and soft. So every install and update sets it to **Native**, the TV's own resolution, in each Steam account, for every app but those that run or stream games: Prism Launcher, the emulators, chiaki-ng and Bottles keep Steam's, which is there for the games' speed. `NATIVE_RESOLUTION` changes which apps get it (see [Configuration](#configuration)).

To set another for one app, connect the TV, select the app in your library, then **⚙ → Properties → Shortcut → Maximum Game Resolution**. NonSteamApps leaves what you choose there as it is. An app's own resolution, **Native** too, comes before the one set for every game under **Settings → Display**.

In Game Mode, a window that does not fill the screen gets black bars. So NonSteamApps opens Files, Prism Launcher, Eden, Eden-NX2, Lichii, ProtonUp-Qt and the Helium browser as large as the screen, and asks for the windows of the Helium browser, Element, Signal, Discord, Bitwarden, VLC, KytyPS5, Recompia and Bottles to be full screen; the browser keeps its tabs and address bar. The site apps already run full screen. A resolution that is not 16:9, such as the Steam Deck's own 1280 × 800, still leaves bars on a 16:9 TV, which **Native** avoids.

## Configuration

`~/.config/nonsteamapps/nonsteamapps.conf` holds twelve settings:

| Setting | Default | Effect |
| --- | --- | --- |
| `PROFILE_PER_STEAM_ACCOUNT` | `1` | Separate data for each Steam account (see [Several Steam accounts](docs/data-and-privacy.md#several-steam-accounts)) |
| `STEAM_COLLECTION` | `NonSteamApps` | Name of the Steam collection that holds the apps in each account, followed by the device's, such as `NonSteamApps (Steam Deck)`; leave empty for no collection. Takes effect at the next install or `nonsteamapps steam add` |
| `APP_ICONS` | `1` | Steam artwork drawn around each app's own icon (see [Artwork](docs/artwork.md)); `0` gives every app NonSteamApps' own artwork, from the next install, update or `nonsteamapps steam add` |
| `HELIUM_SERVICES` | `1` | Let Helium use its services, which deliver Widevine for the streaming apps and keep the ad blocker's filter lists current |
| `NATIVE_RESOLUTION` | `default` | Which apps Steam runs at the TV's own resolution in Game Mode (see [On a TV](#on-a-tv-use-its-full-resolution)): `default` every app but those that run or stream games, Prism Launcher, Eden, Eden-NX2, Lichii, KytyPS5, Recompia, Longshot, chiaki-ng and Bottles; `all` every app, `off` none, and app IDs, such as `youtube jellyfin`, only those. On a Steam Frame, which has no TV, `default` is none. Takes effect at the next `nonsteamapps update` |
| `TV_SCALE` | `auto` | Scale of every app but chiaki-ng, Recompia and Longshot; in the emulators, of their game lists and launchers, not of the games: `auto` sizes them for a TV in Game Mode, and on a Steam Deck's own screen only the Helium apps and those laid out for a desktop's screen; a number from 0.5 to 4, such as `1.5`, sets the scale; `1` turns it off |
| `GAME_MODE_SANDBOX` | `0` | `1` keeps Chromium's sandbox on for YouTube in Game Mode. Not yet confirmed on a Steam Deck: if YouTube then does not start, set it back to `0` |
| `EDEN_CONSOLE_MODE` | `auto` | Whether the Switch in Eden, Eden-NX2 and Lichii runs docked or handheld: `auto` chooses in Game Mode, docked when Steam runs it at 1000 pixels tall or more and handheld below that, and leaves the emulator's own choice in Desktop Mode; `docked` or `handheld` sets it for every start from Steam; `off` leaves it to the emulator. A game's own **Console Mode**, in its properties, still takes precedence |
| `INVISIBLE_WHILE_RUNNING` | `all` | Keeps the apps out of the status friends see: `all` makes your Steam account Invisible while any app Steam started runs, and sets back your status, Online or Away, when the last one closes; app IDs, such as `eden edennx2 kytyps5`, do it for those apps only; `off` leaves your status alone. An account already Invisible or Offline stays as it is. A status you choose while an app runs is replaced by the one from before when the apps close |
| `CLOSE_BEFORE_SLEEP` | `default` | Which apps are closed when the device sleeps or shuts down from Game Mode, rather than left as they were until it wakes: `default` closes every app except those where closing could lose work, an emulator's or a game's progress, a Wine install part way through or a copy of files, so Prism Launcher, Eden, Eden-NX2, Lichii, KytyPS5, Recompia, Longshot, Bottles, ProtonUp-Qt, Protontricks, Winetricks and Files stay open; `all` closes every app, `off` none, and app IDs, such as `youtube jellyfin vlc`, only those. chiaki-ng stays open too: it ends its stream itself and connects again on waking. On a Steam Deck and a Steam Frame, `default` closes none. An app is asked to quit as a logout would, and has 4 seconds to save and close |
| `PAUSE_WHEN_TV_SWITCHES` | `default` | Which apps pause when, in Game Mode, the TV switches to another input or to its own apps, another device takes over the TV, or the TV turns off: `default` pauses those that play video or music, YouTube, Jellyfin, VLC, Helium, Prime Video, HBO Max, Netflix and Disney+; `all` pauses any app with media controls, `off` none, and app IDs, such as `youtube jellyfin`, only those. Nothing resumes by itself. It relies on what the TV sends over HDMI-CEC |
| `REMOTE_KEYBOARD` | `on` | Where Valve's `cecd` reads the TV's remote, `on` types the remote's buttons on NonSteamApps' own keyboard, each key pressed and let go at once, and `off` leaves them to `cecd`, which holds a key down for as long as the button is (see [Troubleshooting](docs/troubleshooting.md)). Takes effect at the next `nonsteamapps update` |

Where a value cannot be understood, such as `TV_SCALE=150%`, the default applies; in a list of apps, only a name that is no app's ID is left out. `nonsteamapps doctor` and every install and update name both, and any setting that does not exist.

Anything you add to a shortcut's **Launch Options** in Steam after `--steam-account <ID>` is passed to the app, for example `--debug-gpu` for VacuumTube. `nonsteamapps update` keeps it; running the installer again sets the options back.

## Commands

The installer places the `nonsteamapps` command in `~/.local/share/nonsteamapps/bin/`, and puts it on your `PATH` (see [Install again, or update](#install-again-or-update)):

```text
nonsteamapps                         how many apps are in use, and the main commands
nonsteamapps install [APP...]        ask about each app, or take those named, and install or set them up afresh
nonsteamapps remove [APP...] [--purge] [--keep-app]
                                     remove apps from Steam and uninstall those NonSteamApps installed;
                                     without APP, asks about each app you have; --purge also deletes
                                     their data for every Steam account
nonsteamapps list                    the apps in use, with their versions, and those you can add
nonsteamapps update [--apps-only]    update NonSteamApps and your apps, keeping them as they are;
                                     --apps-only updates only the apps and Helium, as the weekly timer does,
                                     and leaves KytyPS5, Lichii and Eden-NX2 as they are
nonsteamapps rollback [kytyps5|lichii|edennx2]
                                     switch Helium, KytyPS5, Lichii or Eden-NX2 back to the version installed before
nonsteamapps steam add|refresh|remove|status [APP...] [--user all|auto|ID]
                                     add your apps to Steam's library again, refresh their shortcuts as an
                                     update does, take them out of it, or show the shortcuts in it
nonsteamapps doctor [APP...] [--all]
                                     what is wrong, and the command that puts it right; with APP, that
                                     app's data and its last launch log, without the middle of a long one;
                                     with --all, every app's
nonsteamapps remote-log [--since 1h] [-f]
                                     what the TV's remote sent and when, with cecd's log, from a time ago
                                     such as 10min or a time such as 21:30; -f keeps showing new lines
nonsteamapps uninstall [--purge] [--keep-apps]
                                     remove everything, or, answering no, the apps you choose (see Uninstall)
nonsteamapps launch APP [--steam-account ID] [--verbose] [-- ARGS]
                                     what Steam runs
```

## Acknowledgements

- [VacuumTube](https://github.com/shy1132/VacuumTube) by shy1132 and contributors, which brings YouTube's TV interface to the desktop.
- [Element](https://github.com/element-hq/element-web), and the maintainers of its [Flathub package](https://github.com/flathub/im.riot.Riot).
- [Signal Desktop](https://github.com/signalapp/Signal-Desktop) by Signal Messenger, and the maintainers of its unofficial [Flathub package](https://github.com/flathub/org.signal.Signal).
- [Discord](https://discord.com) by Discord Inc., and the maintainers of its [Flathub package](https://github.com/flathub/com.discordapp.Discord).
- [Bitwarden](https://github.com/bitwarden/clients) by Bitwarden and contributors.
- [Jellyfin Desktop](https://github.com/jellyfin/jellyfin-desktop) by the Jellyfin project.
- [VLC media player](https://code.videolan.org/videolan/vlc) by VideoLAN and contributors, and the maintainers of its [Flathub package](https://github.com/flathub/org.videolan.VLC).
- [LocalSend](https://github.com/localsend/localsend) by Tien Do Nam and contributors.
- [Helium](https://github.com/imputnet/helium) by imput, built on ungoogled-chromium.
- [ProtonDB](https://www.protondb.com), where players report how well games run with Proton.
- [SteamDB](https://steamdb.info), which tracks Steam's apps, prices and players.
- [Nexus Mods](https://www.nexusmods.com), which hosts mods for thousands of games.
- [IsThereAnyDeal](https://isthereanydeal.com), which tracks game deals and prices across PC stores.
- [GG.deals](https://gg.deals), which compares game prices across stores and key shops.
- [OpenCritic](https://opencritic.com), which gathers critics' reviews of games.
- [Steam Ladder](https://steamladder.com), which ranks Steam profiles.
- [Eden](https://git.eden-emu.dev/eden-emu/eden) by its contributors, a fork of yuzu, and the maintainers of its [Flathub package](https://github.com/flathub/dev.eden_emu.eden).
- [Eden-NX2](https://git.eden-emu.dev/Takoroka/eden-nx2) by Takoroka, Eden with early Switch 2 support.
- [Lichii](https://github.com/zortos293/Lichii) by zortos293 and contributors, which builds on Eglantine, Eden, yuzu and Sudachi.
- [KytyPS5](https://github.com/KytyPS5/KytyPS5) by its contributors, based on [Kyty](https://github.com/InoriRus/Kyty) by InoriRus.
- [Recompia](https://github.com/Dittobyte/Recompia) by Dittobyte and contributors.
- [Longshot](https://git.magicbean.dev/MagicBeanDev/Longshot) and [its launcher](https://git.magicbean.dev/MagicBeanDev/LongshotLauncher) by Team MagicBean.
- [chiaki-ng](https://github.com/chiaki-ng/chiaki-ng) by StreetPea and contributors, built on [Chiaki](https://git.sr.ht/~thestr4ng3r/chiaki).
- [Prism Launcher](https://github.com/PrismLauncher/PrismLauncher) by its contributors, and the maintainers of its [Flathub package](https://github.com/flathub/org.prismlauncher.PrismLauncher).
- [ProtonUp-Qt](https://github.com/DavidoTek/ProtonUp-Qt) by DavidoTek and contributors.
- [Protontricks](https://github.com/Matoking/protontricks) by Matoking and contributors, built on [Winetricks](https://github.com/Winetricks/winetricks).
- [Winetricks](https://github.com/Winetricks/winetricks) by Austin English and contributors, and [Wine](https://www.winehq.org) by the Wine project, in the maintainers' [Flathub package](https://github.com/flathub/org.winehq.Wine).
- [Bottles](https://github.com/bottlesdevs/Bottles) by Mirko Brombin and contributors, and its [Flathub package](https://github.com/flathub/com.usebottles.bottles).
- [Dolphin](https://apps.kde.org/dolphin/) and [Konsole](https://apps.kde.org/konsole/) by KDE, as SteamOS ships them.
- [Steam ROM Manager](https://github.com/SteamGridDB/steam-rom-manager): reference for Steam's shortcut, artwork and controller conventions.
- [Inter](https://github.com/rsms/inter) by The Inter Project Authors, under the SIL Open Font License, which the artwork's names are set in.

NonSteamApps is not affiliated with Valve, Google, Element, the Matrix.org Foundation, Signal Messenger, Discord Inc., Bitwarden, the Jellyfin project, VideoLAN, LocalSend, imput, ProtonDB, SteamDB, Nexus Mods, IsThereAnyDeal, GG.deals, OpenCritic, Steam Ladder, Proton AG, KDE, the Prism Launcher project, the Eden project, Eden-NX2's author, the Lichii project, Nintendo, the KytyPS5 project, the Recompia project, Team MagicBean, the chiaki-ng project, Sony Interactive Entertainment, the ProtonUp-Qt project, the Protontricks project, the Winetricks project, the Wine project, the Bottles project, Mojang Studios, Microsoft, Amazon, Warner Bros. Discovery, Netflix or The Walt Disney Company. YouTube is a trademark of Google LLC; Steam and SteamOS are trademarks of Valve Corporation; Minecraft is a trademark of Mojang Synergies AB; Nintendo Switch and Nintendo Switch 2 are trademarks of Nintendo; PlayStation and PS5 are trademarks of Sony Interactive Entertainment Inc.; other names belong to their owners. The artwork and icons in this repository are NonSteamApps' own; each app's own icon is taken on the device, from the app or site it belongs to, and is not in this repository.
