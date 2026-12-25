#!/usr/bin/env bash
# Remove NonSteamApps, its Steam shortcuts and the apps it installed. Add --purge
# to also delete every app's sign-in data and your settings.
set -Eeuo pipefail

app_home="${NONSTEAMAPPS_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/nonsteamapps}"
launcher="$app_home/bin/nonsteamapps"
if [[ -x $launcher ]]; then
    exec "$launcher" uninstall "$@"
fi

left=()
for folder in "${XDG_CONFIG_HOME:-$HOME/.config}/nonsteamapps" "$app_home/profiles"; do
    [[ ! -d $folder ]] || left+=("$folder")
done
purge=0 assume_yes=0
for argument in "$@"; do
    case $argument in
        --purge) purge=1 ;;
        -y | --yes) assume_yes=1 ;;
    esac
done

if ((${#left[@]} == 0)); then
    printf 'NonSteamApps is not installed.\n' >&2
    exit 0
fi
if ((purge == 0)); then
    printf 'NonSteamApps is already uninstalled. Run with --purge to delete its settings and sign-ins, in %s\n' "${left[*]}" >&2
    exit 0
fi
if ((assume_yes == 0)); then
    read -r -p "Delete ${left[*]}? [y/N] " reply </dev/tty || reply=""
    [[ ${reply,,} == y || ${reply,,} == yes ]] || exit 1
fi
rm -rf "${left[@]}"
rmdir "$app_home" 2>/dev/null || true
printf 'Deleted %s. The sign-ins of apps from Flathub stay in ~/.var/app\n' "${left[*]}" >&2
