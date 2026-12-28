# Your data, and each Steam account's

## Several Steam accounts

Each Steam account's shortcut starts the app with `--steam-account <ID>`. NonSteamApps then points the app at that account's own data:

| App | Data for a Steam account |
| --- | --- |
| YouTube | `~/.var/app/rocks.shy.VacuumTube/config/VacuumTube-steam-<ID>` |
| Element | `~/.var/app/im.riot.Riot/config/Element-steam-<ID>` |
| Signal | `~/.var/app/org.signal.Signal/config/Signal-steam-<ID>` |
| Discord | `~/.var/app/com.discordapp.Discord/config/Discord-steam-<ID>` |
| Bitwarden | `~/.var/app/com.bitwarden.desktop/config/Bitwarden-steam-<ID>`, through `BITWARDEN_APPDATA_DIR` |
| Jellyfin | A Jellyfin Desktop profile named `steam-<ID>`, created on first launch |
| VLC | `~/.var/app/org.videolan.VLC/config/VLC-steam-<ID>`, with its settings, recent media and places to carry on from |
| LocalSend | Shared by every account: it has no sign-in, and received files go to `~/Downloads` |
| Prism Launcher | `~/.var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher-steam-<ID>`, with Minecraft's assets, libraries and Java linked from Prism Launcher's own `data/PrismLauncher` |
| Eden | `~/.var/app/dev.eden_emu.eden/data/eden-steam-<ID>`, whose `user` folder holds its settings, saves and Switch users; the keys, firmware, installed games, updates and DLC, mods and shader caches are linked from Eden's own `data/eden` |
| Eden-NX2 | `~/.var/app/io.github.jadocee.nonsteamapps.EdenNX2/data/eden-steam-<ID>`, as Eden's, with its keys, firmware, installed games, mods and shader caches linked from its own `data/eden` |
| Lichii | `~/.local/share/nonsteamapps/profiles/lichii/<ID>`, whose `user` folder holds its settings, saves and Switch users; the keys, firmware, installed games, mods and shader caches are linked from `profiles/lichii/shared/user` |
| chiaki-ng | `~/.var/app/io.github.streetpea.Chiaki4deck/config/Chiaki/Chiaki-steam-<ID>.conf`, chiaki-ng's profile `steam-<ID>`, which holds its paired consoles, PSN sign-in and settings |
| KytyPS5 | `~/.local/share/nonsteamapps/profiles/kytyps5/<ID>`, which holds its settings, saves and trophies, with hard links to the current build's programs; games' downloaded content and shader caches are shared, in `profiles/kytyps5/games` |
| Recompia, Longshot | Shared by every account: `~/.local/share/nonsteamapps/profiles/recompia/shared` and `profiles/longshot/shared` hold the app, the game it made, its settings, its saves and its own player profiles |
| ProtonUp-Qt | Shared by every account: it installs compatibility tools for the whole Steam installation |
| Protontricks | Shared by every account: it changes each game's own Proton prefix |
| Winetricks | Shared by every account: Flathub's Wine keeps its prefixes in `~/.var/app/org.winehq.Wine/data` |
| Bottles | Shared by every account: its bottles are in `~/.var/app/com.usebottles.bottles/data/bottles` |
| Files | Shared by every account: a TV profile in `~/.local/share/nonsteamapps/profiles/files/shared`, over Desktop Mode's Dolphin settings |
| Helium, Prime Video, HBO Max, Netflix, Disney+, ProtonDB, SteamDB, Nexus Mods, IsThereAnyDeal, GG.deals, OpenCritic, Steam Ladder | A Helium profile in `~/.local/share/nonsteamapps/profiles/<app>/<ID>` |
| Proton Mail, Proton Calendar | One Helium profile they share, in `~/.local/share/nonsteamapps/profiles/proton/<ID>`, so one sign-in serves both |

Started from the applications menu, an app uses its usual data instead: Jellyfin and chiaki-ng their default profiles, and Helium the one in `~/.config/net.imput.helium`. To give every account the same data, set `PROFILE_PER_STEAM_ACCOUNT=0` in `~/.config/nonsteamapps/nonsteamapps.conf`.

## How Element keeps your sign-in

Element normally protects its stored session secrets with the system keyring. Game Mode has no keyring, and a profile protected by KWallet in Desktop Mode cannot be opened in Game Mode. Steam therefore starts Element with `--password-store=basic --storage-mode=allow-plaintext`.

The session secrets stay in the profile folder, encrypted with a fixed key rather than a password: hidden from casual view, but not protected from software running as your user. In exchange, the same profile works in both modes and Element never stops at a prompt a controller cannot answer. SteamOS's own keyring would be no stronger, as its wallet has no password.

To limit the risk:

- encrypt your home folder (see [Protecting your data](#protecting-your-data));
- set up Element's **Secure Backup** with a recovery key;
- if the device is lost, sign it out from another device under **Settings → Sessions**.

Element started from the applications menu keeps using the keyring.

## How Signal keeps its data

Flathub's Signal keeps the key to its message database in plain text by default (`SIGNAL_PASSWORD_STORE=basic`), because of database-corruption bugs with the encrypted keyrings. Game Mode has no keyring anyway, so each Steam account's Signal always uses this store, and the same profile opens in both modes.

On a first start with this store, Flathub's Signal asks for confirmation, with **No**, which quits, preselected. That is easy to answer wrongly with a controller. NonSteamApps skips the question by creating the account's settings file before the first start, and shows the same note after installing instead.

The key can therefore be read by anyone who can read your files, as can anything in SteamOS's own keyring. Encrypting your home folder protects it (see [Protecting your data](#protecting-your-data)). If the device is lost, unlink it from your phone under **Settings → Linked devices**.

Signal started from the applications menu keeps Flathub's own defaults, including the question.

## Protecting your data

Element, Signal, Discord and Bitwarden keep their data in each Steam account's folders, in your home folder. On SteamOS, a keyring would not protect that data better:

- Game Mode starts no keyring, so apps that look for one find none.
- Desktop Mode's KDE Wallet opens a wallet that SteamOS copies onto every device, and, unless you have given it a password, it opens without one. Anyone with a copy of its files can then read what it holds.

NonSteamApps therefore keeps each app's own store. What does protect the data:

- **Encrypt your home folder.** SteamOS includes `dirlock`, an experimental tool that encrypts your home folder. After it, each start-up stops at a login screen that asks for a PIN or password, with an on-screen keyboard, before Game Mode starts. If the device has a usable TPM, the PIN can be kept there, which limits repeated guesses. Follow [its instructions](https://gitlab.steamos.cloud/holo/dirlock/-/wikis/Enabling-disk-encryption-on-the-Steam-Deck) and back up first:
  - it is set up as root over SSH, with `/usr/lib/steamos/steamos-enable-dirlock` and then `/usr/lib/steamos/steamos-encrypt-home`, and needs free space as large as your home folder plus 2 GB;
  - your files are locked only when the device shuts down, not while it sleeps;
  - `/usr/lib/steamos/steamos-decrypt-home` undoes it.
- **Turn on Steam's lock screen** under **Settings → Security**. A PIN on waking, starting up and switching to Desktop Mode keeps others out of Desktop Mode, where all files can be opened.
- **Bitwarden:** keep its default PIN set-up, and avoid the **Never** lock timeout (see [Bitwarden](apps.md#bitwarden)).
- **Discord:** its sign-in is a token that lets whoever copies it use your account, with no password or two-factor code, and Flathub's Discord keeps it unencrypted, as its sandbox reaches no keyring. Encrypt your home folder, and sign the device out of Discord if its files may have been copied.
- **A lost device:** sign it out of Element from another session, unlink it from Signal on your phone, and sign it out of Discord under **Settings → Devices**, or change your Discord password, which signs out every device.

None of these keeps one Steam account's data from another person who can sign in to the device. Bitwarden asks for its own master password; Element, Signal and Discord have no lock of their own.
