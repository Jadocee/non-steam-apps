# Helium apps

Helium publishes no Flatpak, so NonSteamApps installs its signed release itself. It checks the signature against Helium's public key, keeps the installed version and the one before it in `~/.local/share/nonsteamapps/helium`, and updates it with the other apps. The apps run as follows:

- **Helium** opens as a full browser: maximised in Desktop Mode, and in Game Mode as large as the screen, with its tabs and address bar. While Bitwarden is installed, it has Bitwarden's extension (see [Bitwarden](apps.md#bitwarden)).
  - **In Desktop Mode:** installing Helium also adds it to the applications menu, under Internet, and to the taskbar, after the launchers already there, for everyday browsing. That entry is Helium's own, with Helium's icon, its **New Window** and **New Incognito Window** actions and the links and files it opens, and it starts the Helium that NonSteamApps installed as a regular desktop browser: in Helium's own profile, `~/.config/net.imput.helium`, apart from the Steam accounts' profiles, and without the TV and controller set-up. Its windows group under that launcher, and `nonsteamapps update` writes the entry again from the Helium installed. Removing Helium takes both away again. If Plasma cannot be reached while installing, as over SSH, pin it from the applications menu instead. A launcher you take off the taskbar stays off until you install again.
- **Prime Video**, **HBO Max**, **Netflix**, **Disney+**, **ProtonDB**, **SteamDB**, **Nexus Mods**, **IsThereAnyDeal**, **GG.deals**, **OpenCritic**, **Steam Ladder**, **Proton Mail** and **Proton Calendar** each open their site full screen (kiosk mode), with no address bar or tabs. To leave, hold **Menu**, or press the Steam button and choose **Exit game**.

| Site | What it is |
| --- | --- |
| Prime Video, HBO Max, Netflix, Disney+ | The streaming services of Amazon, Warner Bros. Discovery, Netflix and Disney |
| ProtonDB | Players' reports on how well games run with Proton |
| SteamDB | Steam's prices, sales, player counts and update history |
| Nexus Mods | Mods for thousands of games, with their files, guides and collections |
| IsThereAnyDeal | Game deals and price history from dozens of PC stores, with a waitlist that tells you when a game you want is cheaper |
| GG.deals | Game prices across official stores and key shops, with their history |
| OpenCritic | Critics' game reviews, gathered with their scores |
| Steam Ladder | Steam profiles ranked by level, games, playtime and badges, worldwide and by country |
| Proton Mail, Proton Calendar | Proton's end-to-end encrypted email and calendar; a link in a message opens in front of the app, and **Menu** closes it again |

Each app has its own Helium profile for each Steam account, so signing in to one never signs you in to another. Proton Mail and Proton Calendar share one, because Proton's single sign-on works within one browser profile: signing in to either signs you in to both. With one of them open, opening the other brings it up in front, in the same Helium, while its own Steam shortcut ends at once; **Menu** closes it again. Removing one of them with `--purge` keeps the shared profile while the other is installed. Before every start, NonSteamApps sets up that profile for a console:

- **No interruptions:** onboarding and welcome pages are marked as seen, and the last session is recorded as closed cleanly. Steam ends apps by signalling them, which would otherwise bring up "Restore pages?".
- **Fewer prompts:** sites cannot ask to send notifications, so Proton Mail's new messages and Proton Calendar's reminders do not pop up; see them on your phone or computer instead. The full-screen apps also turn off translation, password and address saving, and permission prompts.
- **Navigation:** the arrow keys move between links and buttons, as on a TV (Chromium's spatial navigation), and a blue outline marks the one they reach, even on sites that hide it. The outline is for the D-pad and keyboard only: a click with the trackpad shows none, and a video player never gets one. It comes from a small style-only extension of NonSteamApps' own (`share/extensions/focus`), listed in Helium's extensions.
- **Full-screen video:** no "Press Esc to exit full screen" bubble covers the picture; **View** (Escape) leaves full screen.
- **Dark:** Helium's interface is dark, and so are sites that offer a dark theme. In the Helium app, **Settings → Appearance → Mode** switches back to light.
- **Scale:** in Game Mode, pages are scaled so a TV shows a 720p-sized layout (1.5× at 1080p, 3× at 4K), and a Steam Deck's own screen a 1024 × 640 one (1.25×). Set `TV_SCALE` to choose a fixed scale.
- **Video:** decoding uses the graphics chip (VA-API), and video plays without waiting for a click.
- **Controllers:** the apps get NonSteamApps' Browser controller layout, which is Steam's Web Browser layout with long presses added. Holding **Menu** quits the app, whatever tabs are open, even when a full-screen site keeps keys to itself: it sends Ctrl+Shift+W and Helium's Exit shortcut, Ctrl+Shift+Q, which NonSteamApps adds to each profile. Holding **L1** or **R1** goes to the previous or next tab. The trackpads work as a mouse and scroll wheel, and **X** opens the on-screen keyboard. A short press of **L1** or **R1** goes back or forward, and a short press of **Menu** closes a tab. In ProtonDB, links to the Steam store and other sites open in a new tab, so **Menu** brings you back to ProtonDB; Proton Calendar's links to Proton's other apps work the same way. Change the layout under the controller icon on the app's library page.
- **Checks that you are a person:** Nexus Mods, GG.deals and Steam Ladder sit behind Cloudflare, which asks for one now and then. Its checkbox takes a click: point with the right stick or right trackpad and press **R2**.

## Streaming apps: what to expect

- **Widevine:** all four services need Widevine copy protection, which Helium downloads and uses only once you accept its terms, as Google sets them. So the installer asks you once, when you install a streaming app, and `nonsteamapps update` asks if nobody has been asked yet; answered at a terminal, your answer is kept, and with `--yes` the terms are accepted. Once accepted, each start of a streaming app records Helium's consent in its profile and allows Widevine on the service's own sites only (Prime Video's on `primevideo.com` and `amazon.com`, HBO Max's on `hbomax.com` and `max.com`, Netflix's and Disney+'s on their own), replacing a block Helium may have stored. Helium then downloads Widevine through its services the first time a profile asks for it, and every profile shares that download. If the first video does not play, close the app after a minute and open it again. Answered no, the services play no protected video; `nonsteamapps install <app>` asks again, and `nonsteamapps doctor` shows the answer on its **Widevine** line.
- **Picture quality:** on Linux, Widevine runs without hardware protection (level L3), and the services limit browsers like this: Prime Video to standard definition, Netflix to 720p. Disney+ plays, but may limit quality too. HBO Max does not officially support Linux, so it may limit quality, or stop playing altogether. NonSteamApps cannot lift these limits.
- **Helium's services:** they are on by default, because they deliver Widevine and keep the ad blocker's filter lists current. NonSteamApps accepts them up to their newest version, 3, which adds a check of the internet connection and web push, so Helium shows no notice about them. Set `HELIUM_SERVICES=0` to keep Helium from contacting them; the streaming apps then cannot play.

## ProtonDB: your library and report filters

- **Your library:** ProtonDB opens on the list of the games in the Steam library of the account that started it, with each game's rating: its Explore page with **Restrict to library** on. ProtonDB lists every game you own, as it cannot tell which are installed. The first time, the account's dashboard shows for a moment while ProtonDB looks the account up and remembers it; after that, the list opens straight away. No sign-in is needed, but your Steam profile and its **Game details** must be public (Steam → Profile → Edit Profile → Privacy Settings); if they are not, the dashboard stays, saying so. With `PROFILE_PER_STEAM_ACCOUNT=0`, it opens on ProtonDB's home page.
- **Report filters:** open the cog above a game's reports (**Filtering Settings**), set **GPU**, **CPU** and **Distro** (for example AMD, AMD and SteamOS) and tick **Persist Across Site?**. ProtonDB keeps the filters in the browser's own storage, not in cookies, so they stay in that Steam account's ProtonDB profile, and installing again leaves them alone. Matching reports are listed first, with the rest below. ProtonDB also remembers the **Steam Deck** or **PC** tab you last chose on a game page. Reports from a Steam Deck give their distro as SteamOS Holo.

## SteamDB: signing in

- **The first time:** choose **Sign in** on SteamDB, and Steam's sign-in page opens. Sign in there by scanning its QR code with the Steam Mobile app, or with your account name and password. Steam then asks you to confirm signing in to SteamDB, and NonSteamApps confirms it for you when the Steam account signed in is the one that started SteamDB.
- **After that:** whenever SteamDB has signed you out, it starts its sign-in by itself, once each time it starts, and NonSteamApps confirms Steam's page again, so SteamDB opens signed in. If Steam has signed you out too, its sign-in page waits for you.
- **Only SteamDB, only your account:** NonSteamApps confirms Steam's page only when it is asked for steamdb.info, and only for the Steam account that started SteamDB; anything else waits for you. SteamDB receives your public SteamID, never your password.
- **Staying signed out:** sign out on SteamDB's sign-out page, `steamdb.info/signout/`, and it stays signed out until you sign in yourself. With `PROFILE_PER_STEAM_ACCOUNT=0`, the one shared profile belongs to no single account, so SteamDB never signs itself in.

## Nexus Mods: what to expect

- **Signing in:** sign in to your Nexus Mods account from the site's header, in the same window, once for each Steam account; the site then keeps you signed in.
- **Downloads:** **Manual download** saves a mod's file in `~/Downloads`. **Mod manager download** hands it to a mod manager through an `nxm://` link, which needs one installed in Desktop Mode that takes such links; without one it does nothing.

## IsThereAnyDeal, GG.deals, OpenCritic and Steam Ladder: what to expect

- **Signing in:** none of them needs an account to browse. Steam Ladder signs in through Steam, in the same window, where the Steam Mobile app's QR code saves typing; the others offer sign-ins of their own on their pages. Each Steam account keeps its own sign-ins.
- **Prices:** IsThereAnyDeal and GG.deals show prices for a region and currency, which you choose on the site.

## Privacy, security and ad blocking

Helium does most of the work, and NonSteamApps keeps its defaults:

- **Ads and trackers:** uBlock Origin is built in. Helium's services keep its filter lists current.
- **Tracking:** third-party cookies are blocked, and WebRTC does not reveal local network addresses. Fingerprinting scripts get slightly randomised answers. Link-auditing pings, page preloading and running in the background are off.
- **Connections:** Helium tries HTTPS first, and warns before it opens a public site over an insecure connection.
- **Updates:** NonSteamApps installs Helium only with a valid signature from Helium's key, updates it every week, and keeps the version before for `nonsteamapps rollback`.

Each new profile also:

- sends [Global Privacy Control](https://globalprivacycontrol.org), which asks sites not to sell or share your data; some laws, such as California's, require sites to honour it;
- keeps crash reports off, so no upload question appears after a crash.

A change you make to these in Helium's settings stays through starts and `nonsteamapps update`; running the installer again puts them back.

Left out on purpose:

| Not added | Why |
| --- | --- |
| Extra extensions, such as ones claiming 1080p on Netflix | Each is more code from another source with access to your sign-ins, to vet and keep updated. The 1080p ones also rely on tricks that the services break without notice. |
| Strict HTTPS-only mode | Helium already prefers HTTPS. Strict mode adds full-page warnings that are awkward to get past with a controller. |
| A fixed secure-DNS provider | Helium already uses DNS over HTTPS when your network's DNS provider supports it. A fixed provider would see every site you visit, and can break home networks that name local devices or filter content. |
| JavaScript without its optimiser | It removes a common route for exploits, but makes the streaming sites' heavy interfaces noticeably slower. |
| Locking the streaming apps to their own sites | Sign-in, payment and playback span many domains that change without notice, so a lock would break them. |
| Changing uBlock Origin's filter lists | Doing it for you would need a system-wide browser policy, which needs root. You can add lists, such as cookie-notice filters, in uBlock Origin's own settings in the Helium app. |

**Ads in ad-supported plans.** uBlock Origin removes ads and trackers from web pages. The ads in the streaming services' ad-supported plans, however, come from the services themselves, alongside the video, so a blocker either cannot remove them or breaks playback; only an ad-free plan does.
