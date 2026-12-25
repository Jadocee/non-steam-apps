"""NonSteamApps' own copy of Lichii, an emulator for Nintendo Switch and Switch 2 games that builds on Eden.

Lichii publishes no Flatpak and signs nothing: its changes publish GitHub releases tagged ``build-N``, whose Linux
builds include self-contained AppImages, and it marks the newest Latest. NonSteamApps installs that release, or else
the newest that has an AppImage, after checking the download's size and SHA-256 against what GitHub's API records for the file (see
:mod:`builds`), keeps the build before it for :meth:`Runtime.rollback`, and runs the AppImage as it is. Of the two
x86-64 AppImages it takes the one built with profile-guided optimisation, as Lichii's release notes recommend; there is
one for ARM64.
Lichii's project also publishes its icon and artwork for Steam's library (``dist/branding``), which NonSteamApps
takes, at the release installed, for the app's Steam artwork (see :mod:`artwork`).

Lichii keeps Eden's data layout and settings: started in a folder that holds a ``user`` folder, it keeps everything
there, as Eden does. Each Steam account runs it from a folder of its own, laid out as Eden's (see
:class:`apps.PortableProfile`), and so does the shared one, so that Lichii never reads or writes the data of an Eden
installed outside Flatpak, which it would otherwise share.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
from pathlib import Path
from typing import Tuple

from . import builds, device
from .builds import Build, BuildError

ASSETS = {device.X86_64: "lichii-linux-x86_64-pgo.AppImage", device.ARM64: "lichii-linux-aarch64.AppImage"}
PROGRAM = "lichii.AppImage"
_TAG = re.compile(r"(?:build-([1-9][0-9]*)|local-([0-9a-f]{12}))\Z")
_APPIMAGE = (b"\x7fELF", b"AI\x02")


def build_number(tag: str) -> int:
    """The build number in a ``build-<n>`` tag, or 0 for another tag."""
    match = _TAG.match(tag or "")
    return int(match.group(1)) if match and match.group(1) else 0


def is_appimage(path: Path) -> bool:
    """Whether ``path`` starts as a type 2 AppImage does: an ELF program carrying the AppImage mark."""
    try:
        with open(path, "rb") as stream:
            head = stream.read(11)
    except OSError:
        return False
    return head[:4] == _APPIMAGE[0] and head[8:11] == _APPIMAGE[1]


class Runtime(builds.Builds):
    """Lichii builds installed under ``root``, each an AppImage in a folder named after its release's tag."""

    label = "Lichii"
    repo = "zortos293/Lichii"
    programs = running = (PROGRAM,)
    prereleases = True
    icon = "dist/branding/lichii_icon.png"
    library = (
        ("capsule", "dist/branding/lichii_vertical_grid.png"),
        ("wide", "dist/branding/lichii_square_grid.png"),
        ("logo", "dist/branding/lichii_logo.png"),
    )

    @property
    def program(self) -> Path:
        """The active build's AppImage, through ``current``."""
        return self.root / "current" / PROGRAM

    def valid(self, tag: str) -> bool:
        return bool(_TAG.match(tag))

    def released(self, tag: str) -> bool:
        return build_number(tag) > 0

    def describe(self, tag: str) -> str:
        """A build's tag as people read it: its build number, or the start of the SHA-256 of a build installed from a file unchecked."""
        match = _TAG.match(tag)
        if not match:
            return tag
        return f"build {match[1]}" if match[1] else f"local build {match[2]}"

    def order(self, tag: str) -> Tuple:
        return (build_number(tag), tag)

    def asset(self, tag: str) -> str:
        here = device.current()
        if here.processor not in ASSETS:
            raise BuildError(f"Lichii has no build for this {here.name}'s {here.processor_name} processor")
        return ASSETS[here.processor]

    def archive_build(self, archive: Path, verify: bool) -> Build:
        """The release whose AppImage ``archive`` is, found by its SHA-256 among the recent ones; unchecked, a build named after it."""
        digest = builds.sha256(archive)
        if not verify:
            return Build(f"local-{digest[:12]}")
        for release in self.releases():
            with contextlib.suppress(BuildError):
                build = self.newest([release])
                if build.sha256 == digest:
                    return build
        raise BuildError(f"{archive.name} is not the {self.asset('')} of any of Lichii's recent releases, so it was not installed")

    def place(self, archive: Path, folder: Path) -> None:
        if not is_appimage(archive):
            raise BuildError(f"{archive.name} is not an AppImage")
        os.chmod(shutil.copyfile(archive, folder / PROGRAM), 0o755)
