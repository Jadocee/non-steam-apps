"""Apps that keep themselves: each is unpacked once into one folder, where its own launcher then updates it and keeps its data.

Recompia and Longshot are such apps. Each makes a native port of one Switch 2 game on the device, from the owner's own
dump of it, and keeps what it makes, its settings and the saves beside its program. A folder for each release, as
:mod:`builds` keeps, would leave all that behind at every update and undo the launcher's own. So NonSteamApps neither
updates such an app nor keeps an older build of it, and only puts the program back where it is gone.

A removal deletes the program and what its launcher can make again, and keeps the rest, such as the saves.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import builds, device
from .builds import Build, BuildError


def delete(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


class Kept(builds.Builds):
    """An app in the folder ``root``, whose one program is ``programs[0]``.

    ``made`` are the paths in the folder that the app can make again, which a removal deletes with the program.
    """

    updates_itself = True
    made: Tuple[str, ...] = ()

    @property
    def program(self) -> Path:
        return self.root / self.programs[0]

    def replaceable(self, name: str) -> bool:
        """Whether ``name``, at the top of the folder, came with a release or can be made again, rather than being the owner's."""
        return name in (*self.programs, *self.made, ".downloads", ".lock", builds.BUILD_RECORD) or name.startswith(".unpack.")

    def version(self) -> str:
        """The tag of the version in the folder, which the app may have changed itself since the install."""
        raise NotImplementedError

    def describe(self, tag: str) -> str:
        return tag.removeprefix("v")

    def supported(self) -> None:
        here = device.current()
        if here.processor != device.X86_64:
            raise BuildError(f"NonSteamApps installs {self.label} only on x86-64 devices, not on this {here.name}")

    def folder(self, tag: str) -> Path:
        return self.root

    def current(self) -> Optional[str]:
        return self.version() if os.access(self.program, os.X_OK) else None

    def _complete(self, tag: str) -> bool:
        return self.current() == tag

    def present(self) -> bool:
        return self.program.exists()

    def versions(self) -> List[str]:
        current = self.current()
        return [current] if current else []

    def urls(self) -> Dict[str, str]:
        return {}

    def adopt(self, tree: Path, build: Build) -> None:
        """Move each part of the unpacked ``tree`` into the folder, the program last, leaving what is the owner's as it is."""
        for part in sorted(tree.iterdir(), key=lambda path: path.name in self.programs):
            target = self.root / part.name
            if os.path.lexists(target):
                if not self.replaceable(part.name):
                    continue
                delete(target)
            os.replace(part, target)

    def activate(self, tag: str) -> None:
        """Nothing to switch: the folder holds one version."""

    def prune(self, before: Optional[str] = None) -> None:
        """Nothing to delete: the folder holds one version."""

    def rollback(self) -> str:
        raise BuildError(f"NonSteamApps keeps no older version of {self.label}, which its own launcher updates")

    def remove(self) -> None:
        if not self.root.is_dir():
            return
        for path in [self.root / name for name in self.made] + [path for path in self.root.iterdir() if self.replaceable(path.name)]:
            delete(path)
        if not any(self.root.iterdir()):
            self.root.rmdir()
