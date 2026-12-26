#!/usr/bin/env bash
# The windows of the apps that Game Mode only fills the screen with once NonSteamApps has asked for that, by the windows'
# names: each app is installed from Flathub with SteamOS's flatpak and started as Steam starts it for an account, on a bare
# Xvfb, until a window of one of its App.window_names shows. A new Electron, or a change of Flathub's, can rename them, as
# Electron 42 did. It needs the internet, and about 3 GB for the apps and their runtimes, which go with the container.
# Discord shows its window only once it reaches discord.com. Apps to check can be named: windows.sh vlc.
set -Eeuo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd -P)
WORK=$(mktemp -d)
APPS=("$@")
[ $# -gt 0 ] || APPS=(element signal discord bitwarden vlc)
export HOME="$WORK/home" XDG_RUNTIME_DIR="$WORK/runtime" DISPLAY=:99 LANG=C.UTF-8 NO_COLOR=1
export DBUS_SESSION_BUS_ADDRESS="unix:path=$WORK/bus" DBUS_SYSTEM_BUS_ADDRESS="unix:path=$WORK/bus"
mkdir -p "$HOME" "$WORK/bin" "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"
ln -s "$ROOT"/tests/fakes/{passwd,sudo,systemctl} "$WORK/bin"
export PATH="$WORK/bin:$PATH" NONSTEAMAPPS_POLKIT_ROOT="$WORK/polkit"

bus=$(dbus-daemon --session --fork --address="$DBUS_SESSION_BUS_ADDRESS" --print-pid)
Xvfb "$DISPLAY" -screen 0 1920x1080x24 >"$WORK/xvfb.log" 2>&1 &
screen=$!
trap 'kill "$bus" "$screen"; rm -rf "$WORK"' EXIT

"$ROOT/install.sh" --yes --no-steam --no-auto-update "${APPS[@]}"
nonsteamapps="$HOME/.local/share/nonsteamapps/bin/nonsteamapps"
failed=0
for app in "${APPS[@]}"; do
    options=(--no-sandbox --disable-gpu)
    [ "$app" != vlc ] || options=()
    XDG_CURRENT_DESKTOP=gamescope setsid "$nonsteamapps" launch "$app" --steam-account 1 --verbose -- "${options[@]}" >"$WORK/$app.log" 2>&1 &
    started=$!
    if python3 -I - "$ROOT/src/lib" "$app" <<'PY'
import sys
import time

sys.path.insert(0, sys.argv[1])
from nonsteamapps import apps, x11

names = apps.by_id(sys.argv[2]).window_names
seen = {}
end = time.monotonic() + 90
with x11.Display(x11.library()) as display:
    while time.monotonic() < end:
        found = display.windows()
        seen.update({(name, kind): None for _, name, kind, shown, _ in found if shown})
        if x11.matching(found, names, set()):
            print(f"    ok: {sys.argv[2]} shows a window called one of {', '.join(names)}")
            sys.exit()
        time.sleep(0.5)
print(f"    FAIL {sys.argv[2]}: no window is called any of {', '.join(names)}; shown: {', '.join(map(str, seen)) or 'none'}")
sys.exit(1)
PY
    then :; else
        failed=1
        tail -n 20 "$WORK/$app.log"
    fi
    kill -- "-$started" 2>/dev/null || true
    wait "$started" 2>/dev/null || true
done
exit "$failed"
