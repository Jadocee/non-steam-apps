# Development

```bash
python3 -m unittest discover -s tests          # apps, Flatpak, Helium (with real signatures), Steam, layouts and command-line flows
tests/containers/lint.sh                       # ShellCheck on every shell script, pyflakes on the Python
tests/sandbox.sh                               # install.sh, launches through the links Steam runs, uninstall.sh
tools/render-artwork.py [APP...]               # draw assets/artwork/<app> around assets/src/<app>/icon.svg, in a headless Chromium
```

CI (`.github/workflows/ci.yml`) runs the unit tests, ShellCheck, pyflakes and the sandbox for each pull request into `main`, and for nothing else: pushes to a branch run no checks until it has a pull request.

| Path | Purpose |
| --- | --- |
| `install.sh`, `uninstall.sh` | Entry points (work from a clone or through `curl … \| bash`) |
| `src/bin/nonsteamapps` | Launcher: runs the command-line interface, or starts an app when called through its link |
| `src/lib/nonsteamapps/` | Python standard-library package. The first line of each module says what it is for: `head -qn1 src/lib/nonsteamapps/*.py` lists them |
| `src/share/` | Default settings, the services of the weekly update and the TV's remote (`systemd/`), Helium's public signing key (fingerprint `BE67 7C19 89D3 5EAB 2C5F 26C9 3516 01AD 01D6 378E`) and Longshot's, Helium's focus extension, ProtonDB's and SteamDB's extensions, KytyPS5's stand-in terminal, Bitwarden's polkit action and its extension's way to the desktop app (`bitwarden/`), the `xdg-open` that hands an app's links to Helium (`sandbox/`), VacuumTube's SteamOS theme (`userstyles/`) and the artwork's template (`artwork/card.html`), with the Inter Display font it is set in, cut down to Basic Latin (`artwork/OFL.txt`) |
| `assets/src/<app>/icon.svg`, `assets/artwork/<app>` | NonSteamApps' own icon for each app, and the artwork drawn around it, used where the app's own icon cannot be had |
| `tests/fakes/` | Stand-ins for `flatpak`, `steam`, `systemctl`, `sudo` and the other programs the tests must not run, and for a device's DMI tables, device tree and machine ID; `tests/_fakes.py` also builds stand-in Helium, KytyPS5, Lichii, Recompia and Longshot releases |
| `compose.yaml`, `tests/containers/` | The test containers: an image like CI's (`ci/`), a SteamOS image (`steamos/`), one of the Steam Frame's ARM64 packages (`frame/`), and the scripts their services run |

[ADR 0001](decisions/0001-multi-app-steam-integration.md) records each decision and what was tried for it, in numbered items. To list them:

```bash
sed -n '/^## Amendment/,/^## Sources/p' docs/decisions/0001-*.md | grep -oE '^[0-9]+\. \*\*[^*]+'
```

To add an app:

1. Add an `App` to `apps.py` with its Flathub ID, arguments and per-account data.
2. Draw its icon in `assets/src/<app>/icon.svg`, give it its colours in `artwork.COLOURS`, and run `tools/render-artwork.py <app>`.
3. Extend the tests.

## In containers

`compose.yaml` runs the checks above in containers, with others that need more than a clone. Run them from the repository's root with Docker Compose; each service mounts the repository read-only:

| Service | What it checks |
| --- | --- |
| `unit` | The unit tests on Ubuntu 26.04's Python, 3.14, as CI runs them, but for those that need Chromium |
| `lint` | ShellCheck and pyflakes |
| `sandbox` | `tests/sandbox.sh` |
| `steamos` | The unit tests and `tests/sandbox.sh` on SteamOS's own packages: its Python, GnuPG, D-Bus, Xvfb and Chromium |
| `flathub` | Flathub still has every Flatpak NonSteamApps installs, under the ID and branch it installs, for just the processors it is offered on |
| `artwork` | Every app's artwork draws, in a copy of the repository |
| `keyring` | SteamOS's KDE Wallet still starts only in Desktop Mode, and its wallet still opens without a password, as [Protecting your data](data-and-privacy.md#protecting-your-data) says |
| `e2e` | A real install of LocalSend from Flathub with SteamOS's flatpak, a start in its sandbox, and its removal |
| `windows` | The windows of Element, Signal, Discord, Bitwarden and VLC, as Flathub has them now, still have the names by which NonSteamApps makes them fill the screen |
| `frame` | The unit tests on the ARM64 packages the Steam Frame's SteamOS is built from, which take about half an hour through QEMU on another processor |

```bash
docker compose run --rm steamos                # one service; the first run builds its image
STEAMOS=3.10 docker compose run --rm steamos   # on another SteamOS release, here 3.10, in Beta
docker compose up --abort-on-container-failure # every service but e2e, windows and frame, at once; a failure stops the rest
```

The SteamOS image is installed only from one SteamOS release's repositories, those Steam Machines and Steam Decks update from: 3.9, the current stable release, unless `STEAMOS` names another. It has no Steam, gamescope or Game Mode. `flathub`, `e2e` and `windows` need the internet; `e2e` downloads about 2 GB afresh each time, for LocalSend and its runtime, and `windows` about 3 GB.
