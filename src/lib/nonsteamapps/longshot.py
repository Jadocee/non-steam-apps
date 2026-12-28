"""NonSteamApps' own copy of the Longshot Launcher, which makes a native port of one Switch 2 game from the owner's dump (see :mod:`kept`).

The project publishes the launcher as an AppImage on its own forge, whose API records no checksum. Each release instead
has a ``SHA256SUMS`` and its signature by the project's key, which is among NonSteamApps' own files, as Helium's is, so a
download is installed only where that key signed its checksum.

The launcher runs in its portable mode: a ``Longshot`` folder beside it, marked with an empty ``.portable``, then holds
its settings, the versions of the game it builds and the saves in ``data``, and what it can make again in ``cache``.
"""

from __future__ import annotations

import base64
import binascii
import functools
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from . import builds, net, ui
from .builds import Build, BuildError
from .kept import Kept
from .lichii import is_appimage

PROGRAM = "LongshotLauncher.AppImage"
DATA = "Longshot"
SUMS, SIGNATURE = "SHA256SUMS", "SHA256SUMS.sig"
UPDATED = "updated by itself"
_TAG = re.compile(r"v[1-9]\d*\.\d+\.\d+\Z")


@functools.lru_cache(maxsize=4)
def _digest(path: Path, changed: int, size: int) -> str:
    return builds.sha256(path)


class Runtime(Kept):
    label = "Longshot"
    repo = "MagicBeanDev/LongshotLauncher"
    site = "https://git.magicbean.dev"
    api = "https://git.magicbean.dev/api/v1"
    host = "git.magicbean.dev"
    origin = "its releases on git.magicbean.dev"
    programs = (PROGRAM,)
    archive = re.compile(r"LongshotLauncher-(v[1-9]\d*\.\d+\.\d+)-linux-x64\.AppImage\Z")
    made = (f"{DATA}/cache", f"{PROGRAM}.old", f"{PROGRAM}.new", ".update-lock")
    checked = "against its project's signature"

    def __init__(self, root: Path, key: Path) -> None:
        super().__init__(root)
        self.key = Path(key)

    def valid(self, tag: str) -> bool:
        return bool(_TAG.match(tag))

    def asset(self, tag: str) -> str:
        self.supported()
        return f"LongshotLauncher-{tag}-linux-x64.AppImage"

    def digest(self, asset: dict) -> Optional[str]:
        """None is recorded: the release's signed checksums, fetched with it, take its place (see :meth:`flaw`)."""
        return ""

    def archive_build(self, archive: Path, verify: bool) -> Build:
        match = self.archive.match(archive.name)
        if not match:
            raise BuildError(f"{archive.name} is not named like a Longshot Launcher for Linux")
        return Build(match[1])

    def download(self, build: Build) -> Path:
        archive = super().download(build)
        for name in (SUMS, SIGNATURE):
            try:
                net.download(f"{build.url.rsplit('/', 1)[0]}/{name}", archive.with_name(name))
            except OSError as exc:
                raise BuildError(f"could not download {name} of {self.label} {self.describe(build.tag)}: {ui.reason(exc)}") from exc
        return archive

    def flaw(self, archive: Path, build: Build) -> str:
        sums = archive.with_name(SUMS)
        try:
            signature = base64.b64decode(archive.with_name(SIGNATURE).read_text(encoding="ascii").strip(), validate=True)
            listed = sums.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, binascii.Error):
            return f"its signed checksums, {SUMS} and {SIGNATURE}, are not beside it, or cannot be read"
        if not shutil.which("openssl"):
            return "openssl, which checks its signature, is not installed"
        with tempfile.NamedTemporaryFile() as file:
            file.write(signature)
            file.flush()
            signed = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(self.key), "-signature", file.name, str(sums)],
                                    stdin=subprocess.DEVNULL, capture_output=True, check=False).returncode == 0
        if not signed:
            return "its checksums are not signed with the project's key, so it may not be the project's own"
        if f"{builds.sha256(archive)}  {self.asset(build.tag)}" not in listed.splitlines():
            return f"it does not have the SHA-256 that {SUMS} records for it"
        return ""

    def place(self, archive: Path, folder: Path) -> None:
        if not is_appimage(archive):
            raise BuildError(f"{archive.name} is not an AppImage")
        os.chmod(shutil.copyfile(archive, folder / PROGRAM), 0o755)
        (folder / builds.BUILD_RECORD).touch()

    def install(self, archive: Optional[Path] = None, verify: bool = True, build: Optional[Build] = None) -> str:
        tag = super().install(archive, verify, build)
        record = self.root / builds.BUILD_RECORD
        record.write_text(json.dumps({"tag": tag, "sha256": builds.sha256(self.program)}), encoding="utf-8")
        self.make_portable()
        return tag

    def make_portable(self) -> None:
        """Mark the folder beside the launcher as its portable data, as its first start does where someone chooses that."""
        for name in ("data", "cache"):
            (self.root / DATA / name).mkdir(parents=True, exist_ok=True)
        (self.root / DATA / ".portable").touch()

    def version(self) -> str:
        """The tag installed, while the launcher is still that file; it records none of its own in its portable mode."""
        try:
            record = json.loads((self.root / builds.BUILD_RECORD).read_text(encoding="utf-8"))
            found = self.program.stat()
            if record["sha256"] == _digest(self.program, found.st_mtime_ns, found.st_size):
                return str(record["tag"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return UPDATED

    def remove(self) -> None:
        """An unused portable folder goes too, whose marker alone would keep it."""
        super().remove()
        folder = self.root / DATA
        if folder.is_dir() and not any(path.is_file() for path in folder.rglob("*") if path != folder / ".portable"):
            shutil.rmtree(folder)
            if not any(self.root.iterdir()):
                self.root.rmdir()
