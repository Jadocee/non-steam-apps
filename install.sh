#!/usr/bin/env bash
# Install NonSteamApps: apps from Flathub and from their projects' own releases, and
# websites, each added to the Steam library with artwork, a controller layout and
# separate sign-ins for each Steam account.
#
#   ./install.sh [APP...] [options]
#   curl -fsSL https://raw.githubusercontent.com/Jadocee/non-steam-apps/main/install.sh | bash -s -- [APP...]
#
# When piped, the rest of the project is fetched from GitHub (NONSTEAMAPPS_REPO,
# NONSTEAMAPPS_REF) or from the archive URL in NONSTEAMAPPS_SOURCE_URL. The install
# remembers that source, which 'nonsteamapps update' fetches again; it runs the new
# install.sh with NONSTEAMAPPS_COPY_ONLY=1, which copies the program and stops there.
#
# Run './install.sh --help' for the available options.
set -Eeuo pipefail

REF="${NONSTEAMAPPS_REF:-main}"
REPO="${NONSTEAMAPPS_REPO:-Jadocee/non-steam-apps}"
APP_HOME="${NONSTEAMAPPS_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/nonsteamapps}"
PAYLOAD=(src/bin:bin src/lib:lib src/share:share assets/artwork:artwork)
download=""
trap 'rm -rf "$download"' EXIT

die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

check_system() {
    if [[ $(id -u) == 0 && ${NONSTEAMAPPS_ALLOW_ROOT:-0} != 1 ]]; then
        die "run the installer as your normal user, not as root"
    fi
    command -v python3 >/dev/null || die "python3 is required"
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 14))' ||
        die "Python 3.14 or newer is required: SteamOS has it from 3.9 on, and from 0.5 on a Steam Frame, so update SteamOS first"
}

local_source() {
    local script=${BASH_SOURCE[0]:-} directory
    [[ -n $script && -f $script ]] || return 1
    directory=$(cd -- "$(dirname -- "$script")" && pwd -P)
    [[ -f $directory/src/lib/nonsteamapps/__init__.py ]] || return 1
    printf '%s\n' "$directory"
}

download_source() {
    if ! command -v curl >/dev/null || ! command -v tar >/dev/null; then
        die "curl and tar are needed to download NonSteamApps"
    fi
    download=$(mktemp -d)
    printf '==> Downloading NonSteamApps from %s\n' "$1" >&2
    curl -fsSL --retry 3 --connect-timeout 20 "$1" | tar -xz -C "$download" --strip-components=1 ||
        die "could not download NonSteamApps from $1"
}

install_payload() {
    local source_dir=$1 entry name problem
    mkdir -p "$APP_HOME"
    for entry in "${PAYLOAD[@]}"; do
        name=${entry##*:}
        [[ -d $source_dir/${entry%%:*} ]] || die "incomplete source tree: missing ${entry%%:*}"
        rm -rf "$APP_HOME/.$name.new" "$APP_HOME/.$name.old"
        if ! problem=$(cp -R "$source_dir/${entry%%:*}" "$APP_HOME/.$name.new" 2>&1); then
            rm -rf "$APP_HOME"/.{bin,lib,share,artwork}.new
            die "could not copy NonSteamApps to $APP_HOME, so it stays as it was: ${problem%%$'\n'*}"
        fi
    done
    find "$APP_HOME/.lib.new" -name '__pycache__' -type d -prune -exec rm -rf {} +
    chmod 0755 "$APP_HOME/.bin.new/nonsteamapps"
    trap '' INT TERM HUP
    for entry in "${PAYLOAD[@]}"; do
        name=${entry##*:}
        if [[ ! -e $APP_HOME/$name ]] || ! mv -T --exchange "$APP_HOME/.$name.new" "$APP_HOME/$name" 2>/dev/null; then
            rm -rf "${APP_HOME:?}/$name"
            mv -T "$APP_HOME/.$name.new" "$APP_HOME/$name"
        fi
    done
    rm -rf "$APP_HOME"/.{bin,lib,share,artwork}.new
    trap - INT TERM HUP
}

main() {
    local source_dir argument version source
    check_system
    if source_dir=$(local_source); then
        source=$source_dir
    else
        source=${NONSTEAMAPPS_SOURCE_URL:-https://github.com/$REPO/archive/$REF.tar.gz}
        download_source "$source"
        source_dir=$download
    fi
    for argument in "$@"; do
        if [[ $argument == -h || $argument == --help ]]; then
            "$source_dir/src/bin/nonsteamapps" install --help
            return 0
        fi
    done
    version=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$source_dir/src/lib/nonsteamapps/__init__.py")
    printf '==> Copying NonSteamApps %s to %s\n' "$version" "$APP_HOME" >&2
    install_payload "$source_dir"
    if [[ ${NONSTEAMAPPS_COPY_ONLY:-0} == 1 ]]; then
        return 0
    fi
    rm -rf "$download"
    NONSTEAMAPPS_SOURCE=$source exec "$APP_HOME/bin/nonsteamapps" install "$@"
}

main "$@"
