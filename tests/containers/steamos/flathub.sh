#!/usr/bin/env bash
# Checks with SteamOS's own flatpak that Flathub publishes every Flatpak NonSteamApps installs, under the ID and branch it
# installs, for just the processors NonSteamApps offers the app for, and the SDK and runtime Eden-NX2 builds with. It
# needs the internet, and installs nothing.
set -Eeuo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.."

flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
mapfile -t refs < <(python3 -I - src/lib <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from nonsteamapps import apps, device, nx2
for app in apps.APPS:
    if app.flatpak and not app.from_source:
        for processor in device.PROCESSORS:
            print(app.ref, processor, int(processor in app.processors))
for ref in (nx2.SDK, nx2.RUNTIME):
    print(f"{ref}//{nx2.RUNTIME_VERSION}", device.X86_64, 1)
PY
)
failed=0
for line in "${refs[@]}"; do
    read -r ref processor offered <<<"$line"
    found=0
    if flatpak remote-info --user --arch="$processor" flathub "$ref" >/dev/null 2>&1; then
        found=1
    fi
    if ((found != offered)); then
        echo "    FAIL $ref: $processor, offered $offered, on Flathub $found"
        failed=1
    elif ((found)); then
        echo "    ok: $ref for $processor"
    else
        echo "    ok: $ref, neither offered nor published for $processor"
    fi
done
exit "$failed"
