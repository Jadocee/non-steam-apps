# Steam Machine, Steam Deck and Steam Frame

## Steam Machine or Steam Deck

NonSteamApps tells the device it runs on by what its firmware calls it, as SteamOS Manager does: a Steam Machine (board `Fremont`), a Steam Deck (`Jupiter`, the LCD model) or a Steam Deck OLED (`Galileo`). Valve's headset has [a section of its own](#steam-frame), and any other PC is set up as a Steam Machine is, except that chiaki-ng streams in SDR. The installer names the device it sets the apps up for. On a Steam Deck:

- **Sleep:** the apps stay open while it sleeps, as a handheld's apps do, and carry on where they were when it wakes; `CLOSE_BEFORE_SLEEP` can still name apps to close.
- **Eden-NX2:** the installer does not offer it. Its author asks for a graphics chip with 8 GB of memory of its own and 16 GB of RAM, more than a Steam Deck has, and it is built on the device, which takes longer on the Deck's low-power processor. `nonsteamapps install edennx2` still installs it, saying why it is not offered.
- **KytyPS5:** games keep its own 1280 × 720, which runs faster there than the 1080p it gets on a TV.
- **Longshot:** its game sets itself up for the Deck, and its first build there takes longer than on a PC (see [Recompia and Longshot](apps.md#recompia-and-longshot)).
- **chiaki-ng:** it streams in HDR on a Steam Deck OLED, whose screen shows it, and in SDR on the LCD model, at 1080p even on the Deck's 800-line screen, as chiaki-ng's guide recommends, and puts the console to sleep when the Deck sleeps. It reads the Deck's gyro, and can play haptics on its trackpads.
- **Helium**, and the apps that run in it, on the Deck's 7-inch touchscreen:
  - **Scale:** in Game Mode, pages are shown 1.25 times larger, as a 1024 × 640 screen, as Steam's own shortcut for Chrome on a Steam Deck does. `TV_SCALE` sets another scale.
  - **Spacious controls:** each profile starts with Helium's **Interface density** set to **Spacious**, whose taller tabs, toolbar buttons and address bar are easier to touch. Helium turns off Chromium's own touch interface, so this is its nearest. Change it under **Settings → Appearance**; running the installer again puts Spacious back.
  - **Overlay scrollbars:** scrollbars take no room from the page and show while it scrolls.
  - **Touch:** the Browser controller layout keeps Valve's **Touchscreen Native Support**, from Steam's Web Browser layout, so Helium gets touches as touches: tap to click, drag to scroll, hold for a menu and, in the Helium browser, pinch to zoom. The full-screen apps keep pinch zoom off, so that a video is not zoomed by accident.
- **The other apps:**
  - **Scale:** in Game Mode, the apps laid out for a desktop's screen are shown 1.25 times larger too: Element, Signal, Discord, Bitwarden, VLC, Prism Launcher, Files, ProtonUp-Qt, and the windows of Eden, Eden-NX2, Lichii and KytyPS5's launcher. Protontricks and Winetricks get larger text, as GTK scales only by whole numbers. YouTube and Jellyfin keep their TV layouts, made to be read from across a room, which already suit the Deck's screen, and LocalSend, Bottles and chiaki-ng are made for small screens and touch already. `TV_SCALE` sets another scale.
  - **Touch:** the apps whose controller layouts are made from Steam's Web Browser layout get touches as touches, as Helium does: Element, Signal, Discord, Bitwarden, VLC, Jellyfin, LocalSend, Files and the Proton and Wine tools. So does chiaki-ng, whose touchscreen is the console's touchpad. The games' layouts, for YouTube, the emulators, Bottles and Prism Launcher, keep Steam's touchscreen as a mouse, which taps reliably in a game.

The rest adapts to the screen rather than the device, so a Steam Deck docked to a TV gets the TV's set-up: the TV scale, the TV's full resolution (see [On a TV](../README.md#on-a-tv-use-its-full-resolution)) and, by the resolution Steam then runs Eden at, its console mode.

## Steam Frame

NonSteamApps knows the Steam Frame, but nobody has tried it on one yet. What follows comes from Valve's documents and from what owners report. If something behaves differently, please open an issue with the output of `nonsteamapps doctor`.

- **Before you start:** update the headset to SteamOS 0.5 or newer, as older versions lack the Python that NonSteamApps needs. Keep it awake while the apps download: it sleeps after 15 minutes on battery and 60 on its charger.
- **Install:** open **+ → Desktop**, then Konsole from the applications menu, and run the command from [Install](../README.md#install). At the end Steam closes, and this desktop with it, as it runs inside Steam. A service then adds the apps to the library, and Steam comes back by itself. To see what the service did, run `journalctl --user --unit nonsteamapps-library.service`.
- **Over SSH**, typing is easier, and the installer stays open while Steam restarts: turn on **Settings → System → Enable Developer Mode**, set a password under **Developer → Set User Password**, and connect with `ssh steamos@frame`. NonSteamApps does not need **Default to Desktop Mode on startup**; leave it off, as the way back is hard to find.
- **Using the apps:** start them from **Library → Non-Steam** rather than from **+**, where the controllers get no layout. A grip switches between the laser and the gamepad. The panel's keyboard button opens the on-screen keyboard, which has no Esc, Ctrl or function keys; **B** or **View** sends Esc in most apps. The apps are drawn at 1280 × 720, so make the panel larger if their text is small. They stay open while the headset sleeps.
- **Not there:** Discord, Winetricks and Bottles come in no build for the headset's ARM64 processor, KytyPS5 needs an x86-64 one, as does Longshot, Recompia's ARM64 build is not one NonSteamApps installs, and Eden-NX2 has never been built for ARM64. The installer leaves them out and says so. Discord's website opens in Helium.

If something goes wrong:

- **Steam does not come back after an install:** restart the headset, then run `nonsteamapps steam add`.
- **The apps are gone from the library:** run `nonsteamapps steam add`. When SteamVR fails to start three times in a row, the headset sets Steam up afresh, which removes the shortcuts, but also the installed games and your sign-in. To keep NonSteamApps from adding to those failures, it closes Steam only while it writes the library, and never in the weekly update.
- **The controllers do nothing in an app:** press a grip. If that does not help, close the app and open it again. Steam may also use another layout than the one it shows ([steam-for-linux #13851](https://github.com/ValveSoftware/steam-for-linux/issues/13851)).
- **The picture goes black after an hour or two while the sound goes on:** owners report this without NonSteamApps too. Restart the headset.
