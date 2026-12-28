# Artwork

Each app's library artwork is drawn in one family, after Steam's own: the app's icon and its name on a dark ground tinted with the app's colours, as a capsule (600 × 900), a wide capsule (920 × 430), a hero banner (3840 × 1240) with a softened echo of the icon, a logo that Steam places on the hero, and the icon. NonSteamApps draws it on your device around each app's own icon, which it takes from the app itself, as a desktop does:

| Apps | Their own icon |
| --- | --- |
| Flathub apps, and Eden-NX2 | The icon the app's Flatpak exports: its scalable one, or its largest of at least 128 pixels |
| Files | The icon SteamOS's icon theme gives Dolphin's applications menu entry |
| Helium | `product_logo_256.png` from Helium's release |
| KytyPS5, Lichii | The icon their project keeps at the release installed, downloaded from GitHub |
| Recompia, Longshot | None is taken: they keep NonSteamApps' own artwork |
| chiaki-ng | The icon its Flatpak exports, as for the other Flathub apps; its capsule, wide capsule, hero and logo are its project's own, from `gui/res` at the version installed, downloaded from GitHub |
| Prime Video, HBO Max, Netflix, Disney+, ProtonDB, SteamDB, IsThereAnyDeal, OpenCritic, Proton Mail, Proton Calendar | The icon the site names in its page or its web app manifest, found by loading the site in a private Helium window with no extensions: a vector icon, or the largest of at least 128 pixels. SteamDB's and Netflix's home pages name no manifest, so NonSteamApps reads theirs, `steamdb.webmanifest` and `site.webmanifest`, as well: Netflix's page names icons of 48 and 64 pixels only, and its manifest one of 512. A site that answers that window with Cloudflare's check that a person is visiting names no icon, and the app keeps NonSteamApps' own, saying so |
| Nexus Mods | Nexus Mods' logo from its own open-source app, `src/NexusMods.App/icon.svg` at release v0.21.1 on GitHub, as its site answers a headless browser with Cloudflare's check |
| GG.deals | Its 180-pixel `apple-touch-icon.png` from its own site, which Cloudflare lets a download through to, as it does not the site's page or its larger icons |
| Steam Ladder | Its logo, `new_logo.png`, from its static files at `s.steamladder.com`, as its site answers a headless browser with Cloudflare's check |

NonSteamApps' own Helium draws it, headless, from the template `share/artwork/card.html`, at every install and update, before Steam's library is written; it draws an app again only once its icon, the artwork its project publishes or the template has changed. The drawings are kept in `~/.local/state/nonsteamapps/artwork`, and `nonsteamapps doctor --all` names each app's icon. An app whose icon cannot be had, or is smaller than 128 pixels, keeps NonSteamApps' own artwork, drawn from the same template around an icon of NonSteamApps' own in the app's colours, so the library stays in one style. So does every app when Helium is not installed, or when `APP_ICONS=0`. Artwork you choose yourself in Steam stays at an update; running the installer again puts NonSteamApps' back.

Where an app's project publishes artwork for Steam's library itself, those slots use it, taken at the release installed. chiaki-ng's project does for all of them, in `gui/res`, and Lichii's for some, in `dist/branding`: its portrait capsule fills the capsule, its square artwork sits on a softened copy of itself in the wide capsule, and its wordmark, trimmed of empty margins, is the logo over the hero; the hero, which it has none of, is drawn around its icon. The other apps' projects publish none, only Android TV banners for Eden and LocalSend, too small for Steam's slots. Where the project's artwork cannot be had, or is smaller than 256 pixels, NonSteamApps' design takes that slot.

No app's own icon or artwork is in this repository: each is taken on the device from the app, the project or the site it belongs to.
