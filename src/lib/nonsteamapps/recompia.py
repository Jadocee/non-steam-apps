"""NonSteamApps' own copy of Recompia, a native port of one Switch 2 game, which it makes from the owner's dump (see :mod:`kept`).

Recompia publishes no Flatpak and signs nothing, so its release is checked as :mod:`builds` checks one. Its folder also
holds the game it builds, its shaders, settings and saves.
"""

from __future__ import annotations

import re
import tarfile
from pathlib import Path

from .builds import Build, BuildError
from .kept import Kept

PROGRAM = "Recompia.AppImage"
VERSION = Path("tools", "build", "version.txt")
CHANGELOG = "CHANGELOG.txt"
UNKNOWN = "of an unknown version"
SHIPPED_KINDS = (".AppImage", ".AppImage.old", ".so")
_TAG = re.compile(r"v\d+\.\d+\.\d+\Z")
_VERSION = re.compile(r"(?:## )?v?(\d+\.\d+\.\d+\S*)")


class Runtime(Kept):
    label = "Recompia"
    repo = "Dittobyte/Recompia"
    programs = (PROGRAM,)
    archive = re.compile(r"Recompia-(\d+\.\d+\.\d+)-linux-x86_64\.tar\.gz\Z")
    made = ("build", "shader_cache", ".update", "assets", "licenses", "tools", CHANGELOG, "LICENSE.txt", "README.txt", "recomplauncher.json")

    def valid(self, tag: str) -> bool:
        return bool(_TAG.match(tag))

    def asset(self, tag: str) -> str:
        self.supported()
        return f"Recompia-{self.describe(tag)}-linux-x86_64.tar.gz"

    def archive_build(self, archive: Path, verify: bool) -> Build:
        match = self.archive.match(archive.name)
        if not match:
            raise BuildError(f"{archive.name} is not named like a Recompia Linux build")
        return self.build(f"v{match[1]}") if verify else Build(f"v{match[1]}")

    def place(self, archive: Path, folder: Path) -> None:
        with tarfile.open(archive) as bundle:
            bundle.extractall(folder, filter="data")

    def replaceable(self, name: str) -> bool:
        return super().replaceable(name) or name.endswith(SHIPPED_KINDS)

    def version(self) -> str:
        """As Recompia itself tells it: by its version file, or else by its changelog's first entry."""
        for path, start in ((self.root / VERSION, ""), (self.root / CHANGELOG, "## ")):
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            found = next((match for line in lines if line.startswith(start) and (match := _VERSION.match(line.strip()))), None)
            if found:
                return f"v{found[1]}"
        return UNKNOWN
